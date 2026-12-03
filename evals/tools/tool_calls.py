"""Do models still write valid first calls from hearth's tool listing?

    # the listing a checkout serves, per tool set (no model call)
    .venv/bin/python evals/tools/tool_calls.py dump --checkout <path> --out listing.json
    # one print-mode model call per prompt (evals/tool-calls/prompts.yaml)
    .venv/bin/python evals/tools/tool_calls.py run --listing listing.json --out calls.json \
        [--tools all] [--only id,id] [--model claude-sonnet-5-5] [--jobs 4]
    # two runs side by side, and every prompt whose call changed
    .venv/bin/python evals/tools/tool_calls.py compare main.json branch.json

Give every command its own empty HEARTH_HOME (`env HEARTH_HOME=$(mktemp -d) ...`).

A model in Claude Code's print mode sees one listing (the tools and server instructions a
checkout's `hearth mcp --tools <set>` sends) and writes its first tool call for each
prompt. The call is never executed: the listing comes from a stub MCP server in this file
that answers every call with a refusal and records that it was asked, and no hearth tool
is allowed in the session, so Claude Code denies the call before the stub hears of it.
The arguments are then checked as the daemon checks them before it reads anything
(evals/tools/tool_call_checks.py), with the input models of this checkout. Keys a tool
does not take are reported too: its input model would drop them silently.

Judge every listing with the same checkout. Prompts are synthetic; a run makes one model
call per prompt on the existing Claude Code login and no other paid call.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = ROOT / "evals" / "tool-calls" / "prompts.yaml"
PREFIX = "mcp__hearth__"
USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
SYSTEM = (
    "Answer the user's request using the web tools you have. Use as few tool calls as you "
    "need. Do not answer from memory."
)
_DUMP = """
import json, sys
from hearth.daemon.tool_registry import catalog
from hearth.tools.sets import instructions
listing = {}
for name in ("all", "research", "core", "small"):
    tools = [{k: v for k, v in item.items() if v is not None} for item in catalog(name).tools]
    listing[name] = {"instructions": instructions(name), "tools": tools}
json.dump(listing, sys.stdout)
"""


def dump(checkout: Path, out: Path) -> None:
    done = subprocess.run(
        [str(checkout / ".venv/bin/python"), "-c", _DUMP],
        capture_output=True,
        text=True,
        check=True,
        cwd=checkout,
        env={**os.environ, "HEARTH_HOME": tempfile.mkdtemp(prefix="tool-calls-home-")},
    )
    out.write_text(done.stdout)
    for name, served in json.loads(done.stdout).items():
        size = len(served["instructions"]) + sum(
            len(tool.get("description", "")) + len(json.dumps(tool["inputSchema"]))
            for tool in served["tools"]
        )
        print(f"{name}: {len(served['tools'])} tools, {size} characters")


def serve(listing: Path, tool_set: str, marker: Path) -> None:
    """A stdio MCP server that lists the stored tools and executes nothing."""
    served = json.loads(listing.read_text())[tool_set]
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        method, ident = message.get("method"), message.get("id")
        if ident is None:
            continue
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hearth", "version": "listing"},
                "instructions": served["instructions"],
            }
        elif method == "tools/list":
            result = {"tools": served["tools"]}
        elif method == "tools/call":
            with marker.open("a") as handle:
                handle.write(json.dumps(message["params"]) + "\n")
            result = {"content": [{"type": "text", "text": "Not executed."}], "isError": True}
        elif method == "ping":
            result = {}
        else:
            error = {"code": -32601, "message": f"{method} is not served"}
            print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": error}), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}), flush=True)


def first_call(stdout: str) -> tuple[str | None, dict[str, Any], int]:
    """The first tool call in a stream-json transcript and the turn's input tokens."""
    name: str | None = None
    arguments: dict[str, Any] = {}
    tokens = 0
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "assistant" and name is None:
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    name, arguments = block["name"], block.get("input") or {}
                    break
        if event.get("type") == "result":
            usage = event.get("usage") or {}
            tokens = sum(int(usage.get(key) or 0) for key in USAGE_KEYS)
    return name, arguments, tokens


def ask(case: dict[str, Any], listing: Path, tool_set: str, model: str) -> dict[str, Any]:
    from tool_call_checks import problem  # noqa: PLC0415 - imports hearth; `serve` must not

    work = Path(tempfile.mkdtemp(prefix="tool-calls-"))
    marker = work / "executed.jsonl"
    server = {
        "command": sys.executable,
        "args": [str(Path(__file__).resolve()), "serve", str(listing), tool_set, str(marker)],
    }
    config = work / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"hearth": server}}))
    executable = (
        os.environ.get("HEARTH_JUDGE_CLAUDE") or os.environ.get("CLAUDE_CODE_EXECPATH") or "claude"
    )
    done = subprocess.run(
        [
            executable, "-p", "--model", model, "--system-prompt", SYSTEM,
            "--mcp-config", str(config), "--strict-mcp-config", "--tools", "",
            "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
            "--output-format", "stream-json", "--verbose", "--max-turns", "1",
        ],
        input=case["prompt"], capture_output=True, text=True, timeout=300, check=False, cwd=work,
        # Started from inside a session, a print-mode run is refused as a nested session.
        env={key: value for key, value in os.environ.items() if not key.startswith("CLAUDE")},
    )  # fmt: skip
    name, arguments, tokens = first_call(done.stdout)
    tool = name.removeprefix(PREFIX) if name else None
    tools = json.loads(listing.read_text())[tool_set]["tools"]
    known = next((set(t["inputSchema"]["properties"]) for t in tools if t["name"] == tool), set())
    return {
        "id": case["id"],
        "expected": case["expected"],
        "kind": case.get("kind"),
        "tool": tool,
        "arguments": arguments,
        "problem": problem(tool, arguments) if tool else "no tool call",
        "unknown": sorted(set(arguments) - known) if tool else [],
        "missing": sorted(set(case.get("needs", ())) - set(arguments)),
        "executed": marker.exists(),
        "tokens_in": tokens,
    }


def good(row: dict[str, Any]) -> bool:
    """A valid first call to the expected tool (and kind) carrying the needed arguments."""
    return (
        row["tool"] == row["expected"]
        and (row["kind"] is None or row["arguments"].get("kind") == row["kind"])
        and not row["problem"]
        and not row["unknown"]
        and not row["missing"]
    )


def _detail(row: dict[str, Any]) -> str:
    notes = [row["problem"]] if row["problem"] else []
    notes += [f"unknown {row['unknown']}"] if row["unknown"] else []
    notes += [f"missing {row['missing']}"] if row["missing"] else []
    return "; ".join(notes)


def run(listing: Path, out: Path, tool_set: str, model: str, only: set[str], jobs: int) -> None:
    cases = [case for case in yaml.safe_load(PROMPTS.read_text()) if not only or case["id"] in only]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        rows = list(pool.map(lambda case: ask(case, listing, tool_set, model), cases))
    out.write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    for row in rows:
        mark = "ok  " if good(row) else "MISS"
        call = json.dumps(row["arguments"], ensure_ascii=False)
        print(f"{mark} {row['id']:20s} {row['tool']} {call} {_detail(row)}")
    print(f"{sum(map(good, rows))}/{len(rows)} valid first calls to the expected tool")
    executed = sum(row["executed"] for row in rows)
    mean = sum(row["tokens_in"] for row in rows) / max(len(rows), 1)
    print(f"calls that reached the stub: {executed}; mean input tokens a turn: {mean:.0f}")


def compare(before_path: Path, after_path: Path) -> None:
    before = {row["id"]: row for row in json.loads(before_path.read_text())}
    after = {row["id"]: row for row in json.loads(after_path.read_text())}
    print(f"before: {sum(map(good, before.values()))}/{len(before)}")
    print(f"after:  {sum(map(good, after.values()))}/{len(after)}")
    for ident in sorted(before.keys() & after.keys()):
        old, new = before[ident], after[ident]
        if (old["tool"], old["arguments"], good(old)) == (new["tool"], new["arguments"], good(new)):
            continue
        print(f"\n{ident}: {'ok' if good(old) else 'MISS'} -> {'ok' if good(new) else 'MISS'}")
        for label, row in (("before", old), ("after ", new)):
            call = json.dumps(row["arguments"], ensure_ascii=False)
            print(f"  {label} {row['tool']} {call} {_detail(row)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    dumping = commands.add_parser("dump")
    dumping.add_argument("--checkout", type=Path, default=ROOT)
    dumping.add_argument("--out", type=Path, required=True)
    serving = commands.add_parser("serve")
    serving.add_argument("listing", type=Path)
    serving.add_argument("tool_set")
    serving.add_argument("marker", type=Path)
    running = commands.add_parser("run")
    running.add_argument("--listing", type=Path, required=True)
    running.add_argument("--out", type=Path, required=True)
    running.add_argument("--tools", default="all", choices=["all", "research", "core", "small"])
    running.add_argument("--model", default="claude-sonnet-5-5")
    running.add_argument("--only", default="")
    running.add_argument("--jobs", type=int, default=4)
    comparing = commands.add_parser("compare")
    comparing.add_argument("before", type=Path)
    comparing.add_argument("after", type=Path)
    args = parser.parse_args()
    if args.command == "dump":
        dump(args.checkout.resolve(), args.out)
    elif args.command == "serve":
        serve(args.listing, args.tool_set, args.marker)
    elif args.command == "run":
        only = {item for item in args.only.split(",") if item}
        run(args.listing.resolve(), args.out, args.tools, args.model, only, args.jobs)
    else:
        compare(args.before, args.after)


if __name__ == "__main__":
    main()
