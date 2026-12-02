"""Record one engine at a time on an isolated SearXNG. Reuse one journal per experiment."""

from __future__ import annotations

import fcntl
import json
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any, TextIO

import httpx

from hearth.models import SearchOptions
from hearth.search.parsing import engine_language


def append(file: TextIO, record: dict[str, Any]) -> None:
    file.write(json.dumps(record, ensure_ascii=False) + "\n")
    file.flush()
    os.fsync(file.fileno())


def ask(client: httpx.Client, query: str, engine: str) -> dict[str, Any]:
    params = {"q": query, "engines": engine, "format": "json"}
    if language := engine_language(query, SearchOptions()):
        params["language"] = language
    started = time.monotonic()
    rows = []
    try:
        data = client.get("/search", params=params).raise_for_status().json()
        error = dict(data.get("unresponsive_engines", ())).get(engine)
        ordered = sorted(
            enumerate(data["results"]),
            key=lambda pair: min(pair[1].get("positions", ()), default=pair[0] + 1),
        )
        rows = [
            {k: row.get(k) or "" for k in ("title", "url", "content")}
            for _, row in ordered
            if engine in row.get("engines", ())
        ]
    except httpx.HTTPStatusError as exc:
        error = f"HTTP error {exc.response.status_code}"
    except httpx.RequestError as exc:
        error = f"backend transport error: {type(exc).__name__}"
    except (ValueError, KeyError, TypeError) as exc:
        error = f"invalid backend response: {type(exc).__name__}"
    return {"rows": rows, "time": time.monotonic() - started, "error": error}


def observe(url: str, cases: list[dict[str, Any]], engines: list[str], journal: Path) -> None:
    """Reserve before sending. Interrupted searches still consume the engine's budget."""
    with (
        journal.open("a+", encoding="utf-8") as file,
        httpx.Client(
            base_url=url, headers={"X-Forwarded-For": "127.0.0.1"}, timeout=30, trust_env=False
        ) as client,
    ):
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inventory = {e["name"] for e in client.get("/config").raise_for_status().json()["engines"]}
        if missing := set(engines) - inventory:
            raise ValueError(f"Engines absent from SearXNG inventory: {sorted(missing)}")
        file.seek(0)
        records = [json.loads(line) for line in file]
        seen = {(r["id"], e) for r in records for e in r.get("requested", [])}
        counts = Counter(e for r in records for e in r.get("requested", []))
        stopped = {e for r in records for e in r.get("stop", [])}
        # A crash could hide a block. Do not send this engine another request until reviewed.
        answered = {(r["id"], e) for r in records for e in r.get("answers", {})}
        stopped.update(e for _, e in seen - answered)
        last = max((r.get("at", 0) for r in records), default=0)
        for case in cases:
            for engine in engines:
                key = (case["id"], engine)
                if key in seen or counts[engine] >= 80 or engine in stopped:
                    continue
                time.sleep(max(0.0, last + 5.1 - time.time()))
                last = time.time()
                append(file, {"id": case["id"], "requested": [engine], "at": last})
                seen.add(key)
                counts[engine] += 1
                answer = ask(client, case["query"], engine)
                error = answer["error"] or ""
                # Generic HTTP errors can conceal the upstream status code.
                stop = any(
                    s in (error or "").lower()
                    for s in (
                        "captcha",
                        "429",
                        "too many requests",
                        "rate limit",
                        "suspended",
                        "access denied",
                        "http error",
                        "backend transport error",
                        "invalid backend response",
                    )
                )
                if stop:
                    stopped.add(engine)
                append(
                    file,
                    {
                        "id": case["id"],
                        "answers": {engine: answer},
                        "stop": [engine] if stop else [],
                    },
                )
                print(
                    f"{case['id']} {engine}: {len(answer['rows'])} results, {answer['time']:.2f}s, {error or 'ok'}",
                    flush=True,
                )
