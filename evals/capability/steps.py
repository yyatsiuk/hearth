"""Count Codex requests, exempting at most one trace-proven catalog lookup."""

import json
import re
from pathlib import Path
from typing import Any

REQUEST_CAP = 25
# The neutral probe used this exact pure name filter. A mixed JS cell always costs a step.
CATALOG = re.compile(
    r"""\s*(?:text|notify)\(\s*ALL_TOOLS\.filter\(\s*(\w+)\s*=>\s*\1\.name\."""
    r"""(?:includes|startsWith)\(\s*["'](?:scrape|hearth|mcp__hearth__\w*|web__run)["']\s*\)"""
    r"""\s*\)\s*\)\s*;?\s*"""
)


def trace_payload(folder: Path, ref: dict[str, Any]) -> dict[str, Any]:
    rel = ref["path"]
    if not re.fullmatch(r"payloads/[0-9]+\.json", rel):
        raise ValueError("invalid Codex trace reference")
    data: dict[str, Any] = json.loads((folder / rel).read_bytes())
    return data


def request_steps(trace: Path) -> tuple[int, int]:
    total = exempt = 0
    for line in trace.read_bytes().splitlines(keepends=True):
        if not line.endswith(b"\n"):
            continue  # The watchdog reads the same file as the running client appends.
        event = json.loads(line)["payload"]
        total += event["type"] == "inference_started"
        if exempt or event["type"] != "inference_completed" or "response_payload" not in event:
            continue
        response = trace_payload(trace.parent, event["response_payload"])
        calls = [
            item
            for item in response.get("output_items", [])
            if item.get("type") not in {"reasoning", "message"}
        ]
        if (
            len(calls) == 1
            and calls[0].get("type") == "custom_tool_call"
            and calls[0].get("name") == "exec"
            and CATALOG.fullmatch(calls[0].get("input", ""))
        ):
            exempt = 1
    return total, exempt
