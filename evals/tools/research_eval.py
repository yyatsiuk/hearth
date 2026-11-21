"""Capture actual MCP tool replies and their daemon inputs. No model or API credits."""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from research_cases import fingerprint, tasks

from hearth.daemon.client import ServiceClient
from hearth.mcp_server import server
from hearth.models import Frozen


def steps(case: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    question = case["question"]
    calls = [("evidence", {"question": question}), ("search", {"query": question, "deep": True})]
    if case.get("url"):
        calls.append(("scrape", {"url": case["url"], "query": question, "fallback": False}))
    return calls


async def capture(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    # Observe the real response before the normal client renderer removes unread candidates.
    # The observer neither issues another search nor changes the response.
    wire: dict[str, Any] = {}
    original = ServiceClient.request

    async def observe(
        client: ServiceClient,
        method: str,
        endpoint: str,
        body: Frozen | None = None,
        headers: dict[str, str] | None = None,
    ) -> object:
        data = await original(client, method, endpoint, body, headers)
        wire[endpoint] = data
        return data

    started = time.perf_counter()
    with patch.object(ServiceClient, "request", observe):
        try:
            async with asyncio.timeout(145):
                result = await server.call_tool(tool, arguments)
            text = "\n".join(x.text for x in result.content if x.type == "text")
            error = text if result.is_error or not wire else None
        except Exception as exc:
            text = ""
            error = f"{type(exc).__name__}: {exc}"
    return {
        "tool": tool,
        "arguments": arguments,
        "reply": text,
        "error": error,
        "wire": wire,
        "seconds": round(time.perf_counter() - started, 3),
        "characters": len(text),
    }


async def run(args: argparse.Namespace) -> None:
    args.out.mkdir(parents=True, exist_ok=True)
    for case in tasks(args.cases):
        if args.panel and case.get("panel", "original") != args.panel:
            continue
        if args.only and case["id"] not in args.only.split(","):
            continue
        task_hash = fingerprint(case)
        queries: set[str] = set()
        for name, arguments in steps(case):
            file = args.out / f"{case['id']}.{name}.json.gz"
            if file.exists():
                with gzip.open(file, "rt") as existing:
                    previous = json.load(existing)
                    queries.update(previous.get("engine_queries", []))
                    if previous["task_hash"] != task_hash:
                        raise ValueError(f"Changed task: {file}")
                continue
            await asyncio.sleep(2)
            offset = (
                args.engine_calls.stat().st_size
                if args.engine_calls and args.engine_calls.exists()
                else 0
            )
            record = await capture(name, arguments)
            if args.engine_calls and args.engine_calls.exists():
                with args.engine_calls.open("rb") as log:
                    log.seek(offset)
                    queries.update(json.loads(line) for line in log)
                record["engine_queries"] = sorted(queries)
            record.update(id=case["id"], task_hash=task_hash)
            tmp = file.with_suffix(".tmp")
            with gzip.open(tmp, "wt", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False)
            tmp.replace(file)
            print(
                case["id"],
                name,
                record["characters"],
                record["seconds"],
                record["error"] or "",
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("evals/research/cases.yaml"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--engine-calls", type=Path, help="Query log of the private engine recorder"
    )
    parser.add_argument("--only", help="Comma-separated task IDs")
    parser.add_argument("--panel", choices=("original", "follow-up"), help="Run one declared panel")
    asyncio.run(run(parser.parse_args()))
