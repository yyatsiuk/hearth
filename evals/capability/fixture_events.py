"""Invented vendor events for the offline fixture; no agent process is started."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from evals.capability import telemetry
from evals.capability.tasks import Record, write_jsonl


def claude(url: str, tool: str, answer: str, reply: str, hit_cap: bool) -> Record:
    use = {"type": "tool_use", "id": "synthetic", "name": tool, "input": {"url": url}}
    result = {"type": "tool_result", "tool_use_id": "synthetic", "content": reply}
    usage = {"invented-model": {"inputTokens": 80, "outputTokens": 20}}
    if tool == "WebFetch":
        usage["invented-fetch-model"] = {"inputTokens": 60, "outputTokens": 10}
    return telemetry.claude(
        [
            {
                "type": "system",
                "subtype": "init",
                "model": "invented-model",
                "tools": [tool],
                "skills": [],
                "plugins": [],
                "agents": [],
                "mcp_servers": [],
            },
            {
                "type": "assistant",
                "timestamp": "2001-04-05T12:00:01Z",
                "message": {"content": [use]},
            },
            {"type": "user", "timestamp": "2001-04-05T12:00:02Z", "message": {"content": [result]}},
            {
                "type": "result",
                "subtype": "error_max_turns" if hit_cap else "success",
                "is_error": hit_cap,
                "result": answer,
                "num_turns": 25 if hit_cap else 2,
                "modelUsage": usage,
            },
        ]
    )


def codex(out: Path, url: str, tool: str, answer: str, reply: str) -> Record:
    # Build the on-disk trace shape consumed by the Codex parser, including a missing
    # hosted-search character count. The synthetic source text never leaves this folder.
    with TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        payloads = root / "invented-session" / "payloads"
        payloads.mkdir(parents=True)
        request = {
            "model": "invented-model",
            "reasoning": {"effort": "medium"},
            "tools": [{"type": "function", "name": tool}],
        }
        invocation = {"tool_name": tool, "payload": {"url": url}}
        result = {} if tool == "web_search" else {"value": reply}
        for i, payload in enumerate((request, invocation, result), 1):
            (payloads / f"{i}.json").write_text(json.dumps(payload), encoding="utf-8")
        events = [
            {"type": "inference_started", "request_payload": {"path": "payloads/1.json"}},
            {
                "type": "tool_call_started",
                "tool_call_id": "synthetic",
                "invocation_payload": {"path": "payloads/2.json"},
            },
            {
                "type": "tool_call_ended",
                "tool_call_id": "synthetic",
                "status": "completed",
                "result_payload": {"path": "payloads/3.json"},
            },
        ]
        write_jsonl(
            payloads.parent / "trace.jsonl",
            [{"wall_time_unix_ms": i * 1000, "payload": event} for i, event in enumerate(events)],
        )
        return telemetry.codex(
            [
                {"type": "item.completed", "item": {"type": "agent_message", "text": answer}},
                {"type": "turn.completed", "usage": {"input_tokens": 80, "output_tokens": 20}},
            ],
            root,
        )
