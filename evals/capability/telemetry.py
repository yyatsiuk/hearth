"""Measure tool messages from the CLI streams and Codex's opt-in local rollout trace."""

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from evals.capability.invalid import InvalidRun
from evals.capability.inventory import Data, claude_catalog, codex_catalog
from evals.capability.steps import available_payload, request_steps, trace_rows


def unavailable_usage() -> Data:
    return {
        "calls": [],
        "turns": None,
        "total_tokens": None,
        "model_usage": {},
        "cost_usd": None,
        "retry_browser": None,
        "archived_copy": None,
    }


def measured_events(raw: str) -> tuple[list[Data], bool]:
    events: list[Data] = []
    malformed = False
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            malformed = True
        else:
            if isinstance(event, dict) and isinstance(event.get("type"), str):
                events.append(event)
            else:
                malformed = True
    return events, malformed


def host(obj: object) -> str | None:
    # Omit queries, paths, local files and search keywords from public call metadata.
    if match := re.search(r'https?://[^\s"\'\\<>]+', str(obj)):
        try:
            return urlsplit(match[0]).hostname
        except ValueError:
            return None
    return None


def visible(value: Any) -> str | None:
    if isinstance(value, dict) and "content" in value:
        return visible(value["content"])
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(b, dict) and "text" in b for b in value):
        return "".join(str(b["text"]) for b in value)
    return None


def call(name: str, args: Any) -> Data:
    return {
        "tool": name,
        "host": host(args),
        "status": "unfinished",
        "characters": None,
        "seconds": None,
    }


def stamps(event: Data) -> float | None:
    stamp = event.get("timestamp")
    return datetime.fromisoformat(stamp).timestamp() if stamp else None


def recovery(values: list[tuple[str, str | None]]) -> Data:
    text = "\n".join(t for _, t in values if t)
    # Evidence/search projections can omit a source's route. Treat that route as unknown.
    unknown = any(not t or n.endswith(("evidence", "search")) for n, t in values)
    return {
        "retry_browser": True
        if "The recovery browser supplied this response." in text
        else None
        if unknown
        else False,
        "archived_copy": True
        if re.search(
            r"Archived copy, not the live page:|archived copy of "
            r"\d{4}|archived copy \(capture date unknown\)",
            text,
        )
        else None
        if unknown
        else False,
    }


def claude(events: list[Data], *, hearth_arm: bool = False) -> Data:
    starts = {}
    calls: dict[str, Data] = {}
    values: list[tuple[str, str | None]] = []
    init: Data = {}
    result: Data = {}
    for e in events:
        if e.get("subtype") == "init":
            init = e
        if e.get("type") == "result":
            result = e
        if e.get("type") not in ("user", "assistant"):
            continue
        for b in e["message"]["content"]:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                calls[b["id"]] = call(b["name"], b.get("input"))
                starts[b["id"]] = stamps(e)
            if b.get("type") == "tool_result" and b["tool_use_id"] in calls:
                c = calls[b["tool_use_id"]]
                t = visible(b.get("content"))
                start, end = starts[b["tool_use_id"]], stamps(e)
                c.update(
                    status="error" if b.get("is_error") else "ok",
                    characters=len(t) if t is not None else None,
                    seconds=round(end - start, 3)
                    if start is not None and end is not None
                    else None,
                )
                if c["tool"].startswith("mcp__hearth__"):
                    values.append((c["tool"], t))
    usage = result.get("modelUsage") or {}
    tokens = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
    return {
        "catalog": claude_catalog(init, hearth_arm=hearth_arm) if init else {},
        "model": init.get("model"),
        "cwd": init.get("cwd"),
        "init_context": json.dumps(init),
        "model_usage": usage,
        "total_tokens": sum(u.get(k, 0) for u in usage.values() for k in tokens) if usage else None,
        "cost_usd": result.get("total_cost_usd"),
        "answer": result.get("result", ""),
        "calls": list(calls.values()),
        "turns": result.get("num_turns"),
        "budget_hit": result.get("subtype") == "error_max_turns",
        "call_failed": result.get("is_error", True),
        **recovery(values),
    }


def first_request(meta: Data, request: Data) -> Data:
    return {
        **meta,
        "catalog": codex_catalog(request),
        "init_context": json.dumps(
            [
                item
                for item in request.get("input", [])
                if item.get("role") in {"system", "developer"}
            ]
        ),
        "model": request["model"],
        "effort": request.get("reasoning", {}).get("effort"),
    }


def codex_trace(folder: Path) -> Path:
    traces = list(folder.glob("*/trace.jsonl"))
    if len(traces) != 1:
        raise ValueError("expected one isolated Codex trace")
    return traces[0]


def codex(events: list[Data], folder: Path, *, partial: bool = False) -> Data:
    trace = codex_trace(folder)
    meta: Data = {}
    starts: dict[str, tuple[Data, int]] = {}
    values: list[tuple[str, str | None]] = []
    private_tool_results = []
    cells: dict[str, str] = {}
    envelopes: set[str] = set()
    for row in trace_rows(trace, complete_lines=partial):
        p = row["payload"]
        if p["type"] == "protocol_event_observed" and p.get("event_type") == "session_configured":
            config = available_payload(trace.parent, p["event_payload"], partial=partial)
            if config is not None:
                meta["cwd"] = config.get("cwd")
        if p["type"] == "inference_started":
            request = available_payload(trace.parent, p["request_payload"], partial=partial)
            if request is not None and "catalog" not in meta:
                meta = first_request(meta, request)
        if p["type"] == "code_cell_started":
            cells[p["runtime_cell_id"]] = p["model_visible_call_id"]
        if p["type"] == "tool_call_started":
            parent = cells.get(p.get("requester", {}).get("runtime_cell_id", ""))
            if parent:
                envelopes.add(parent)
            inv = available_payload(trace.parent, p["invocation_payload"], partial=partial)
            if inv is None:
                continue
            name = str(inv.get("tool_namespace") or "") + "." + inv["tool_name"]
            # exec is the orchestration envelope around the actual nested calls.
            starts[p["tool_call_id"]] = (
                call(name.strip("."), inv.get("payload")),
                row["wall_time_unix_ms"],
            )
        if p["type"] == "tool_call_ended":
            if partial and p["tool_call_id"] not in starts:
                continue
            c, start = starts[p["tool_call_id"]]
            result = (
                available_payload(trace.parent, p["result_payload"], partial=partial)
                if p.get("result_payload")
                else {}
            )
            if result is None:
                c["status"] = p["status"]
                continue
            t = visible(result.get("value"))
            if t is None:
                t = visible(result.get("response_item", {}).get("output"))
            c.update(
                status=p["status"],
                characters=len(t) if t is not None else None,
                seconds=(row["wall_time_unix_ms"] - start) / 1000,
            )
            private_tool_results.append(
                {
                    "type": "capability.tool_result",
                    "tool": c["tool"],
                    "status": c["status"],
                    "result": result,
                }
            )
            if "hearth" in c["tool"]:
                values.append((c["tool"], t))
    usage: Data = next((e["usage"] for e in reversed(events) if e["type"] == "turn.completed"), {})
    answers = [
        e["item"]["text"]
        for e in events
        if e.get("type") == "item.completed" and e["item"]["type"] == "agent_message"
    ]
    raw_turns, exempt = request_steps(trace, partial=partial)
    meta.update(
        answer=answers[-1] if answers else "",
        calls=[c for k, (c, _) in starts.items() if k not in envelopes],
        orchestration=[c for k, (c, _) in starts.items() if k in envelopes],
        turns=raw_turns - exempt,
        raw_turns=raw_turns,
        discovery_steps=exempt,
        code_cells=len(cells),
        model_usage={meta.get("model", "unknown"): usage} if usage else {},
        total_tokens=usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        if usage
        else None,
        cost_usd=None,
        call_failed=not usage,
        budget_hit=False,
        private_tool_results=private_tool_results,
        **recovery(values),
    )
    return meta


def scored_codex(events: list[Data], folder: Path, *, failed: bool) -> Data:
    completed = any(e["type"] == "turn.completed" for e in events)
    if not completed and not any(folder.glob("*/trace.jsonl")):
        return {**unavailable_usage(), "call_failed": True, "answer": ""}
    data = codex(events, folder, partial=failed or not completed)
    if not data["call_failed"] and "catalog" not in data:
        raise InvalidRun("inventory", "successful client result lacks its catalog")
    return data
