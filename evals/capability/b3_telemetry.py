"""Per-run telemetry for benchmark 3. Benchmark 1's claude() result is left unchanged."""

import re
from typing import Any

from evals.capability.invalid import InvalidRun
from evals.capability.telemetry import claude, host, visible

# A shell line that installs a package. The report counts these beside Bash and Write.
_INSTALL = re.compile(
    r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:npm|pip3?|uv|apt-get|apt|brew|cargo)\s+install\b"
)
_URL = re.compile(r"https?://[^\s\"'\\<>]+")
_TOKEN_FIELDS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
_DENIAL_FIELDS = ("tool_name", "decision", "reason", "reason_type")
_DECISION_FIELDS = ("decision", "source", "reason_type")


def permission_mode(events: list[dict[str, Any]]) -> str | None:
    for event in events:
        if event.get("type") == "system" and event.get("subtype") == "init":
            mode = event.get("permissionMode")
            return mode if isinstance(mode, str) else None
    return None


def require_auto(events: list[dict[str, Any]]) -> str:
    mode = permission_mode(events)
    if mode != "auto":
        raise InvalidRun("permission", "Claude arm did not report permission mode auto")
    return mode


def _blocks(event: dict[str, Any]) -> list[dict[str, Any]]:
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict)]


def _use_ids(events: list[dict[str, Any]]) -> list[str]:
    ids = []
    for event in events:
        for block in _blocks(event):
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                ids.append(block["id"])
    return ids


def _decisions(events: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for event in events:
        meta = event.get("tool_result_meta")
        if not isinstance(meta, list):
            continue
        for item in meta:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            decision = item.get("permission_decision")
            if not isinstance(decision, dict):
                continue
            found[item["id"]] = {
                key: decision[key] for key in _DECISION_FIELDS if isinstance(decision.get(key), str)
            }
    return found


def _result(events: list[dict[str, Any]]) -> dict[str, Any]:
    for event in reversed(events):
        if event.get("type") == "result":
            found: dict[str, Any] = event
            return found
    return {}


def _denials(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    raw = _result(events).get("permission_denials") or []
    cleaned: list[dict[str, str]] = []
    if not isinstance(raw, list):
        return cleaned
    for item in raw:
        if not isinstance(item, dict):
            continue
        # Drop command text and other tool inputs. Keep the decision only.
        cleaned.append(
            {
                key: item[key]
                for key in _DENIAL_FIELDS
                if isinstance(item.get(key), str) and len(item[key]) <= 200
            }
        )
    return cleaned


def _model_tokens(usage: object) -> tuple[int, int]:
    haiku = other = 0
    if not isinstance(usage, dict):
        return haiku, other
    for name, block in usage.items():
        if not isinstance(block, dict):
            continue
        count = sum(int(block.get(key) or 0) for key in _TOKEN_FIELDS)
        if "haiku" in str(name).lower():
            haiku += count
        else:
            other += count
    return haiku, other


def _task_host(prompt: str) -> str | None:
    found = host(prompt)
    return found.lower() if found else None


def _result_hosts(events: list[dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    for event in events:
        for block in _blocks(event):
            if block.get("type") != "tool_result":
                continue
            text = visible(block.get("content")) or ""
            for match in _URL.findall(text):
                name = host(match)
                if name:
                    found.add(name.lower())
    return found


def _installs(events: list[dict[str, Any]]) -> int:
    count = 0
    for event in events:
        for block in _blocks(event):
            if block.get("name") != "Bash" or block.get("type") != "tool_use":
                continue
            tool_input = block.get("input")
            command = tool_input.get("command") if isinstance(tool_input, dict) else None
            if isinstance(command, str) and _INSTALL.search(command):
                count += 1
    return count


def claude_extra(events: list[dict[str, Any]], prompt: str) -> dict[str, Any]:
    base = claude(events)
    choices = _decisions(events)
    calls: list[dict[str, Any]] = []
    for ident, call in zip(_use_ids(events), base["calls"], strict=False):
        if isinstance(call, dict):
            calls.append({**call, "permission": choices.get(ident)})
    haiku, other = _model_tokens(_result(events).get("modelUsage"))
    page = _task_host(prompt)
    return {
        "permission_mode": permission_mode(events),
        "permission_denials": _denials(events),
        "haiku_tokens": haiku,
        "other_model_tokens": other,
        "grounded": bool(page and page in _result_hosts(events)),
        "bash_calls": sum(call["tool"] == "Bash" for call in calls),
        "write_calls": sum(call["tool"] in {"Write", "Edit"} for call in calls),
        "installs": _installs(events),
        "calls": calls,
    }


def _grok_command(value: object) -> str:
    if not isinstance(value, dict):
        return ""
    args = value.get("args")
    command = args.get("command") if isinstance(args, dict) else None
    return command if isinstance(command, str) else ""


def grok_extra(events: list[dict[str, Any]], *, approval: str, prompt: str) -> dict[str, Any]:
    names: list[str] = []
    installs = 0
    denials: list[dict[str, str]] = []
    for event in events:
        if event.get("type") == "interaction_query" and event.get("subtype") == "response":
            response = event.get("response")
            if isinstance(response, dict) and any(
                isinstance(value, dict) and "rejected" in value for value in response.values()
            ):
                tool = event.get("query_type")
                denials.append(
                    {"tool": tool if isinstance(tool, str) else "", "decision": "rejected"}
                )
        body = event.get("tool_call")
        if (
            event.get("type") == "tool_call"
            and event.get("subtype") == "completed"
            and isinstance(body, dict)
        ):
            for key, value in body.items():
                if not str(key).endswith("ToolCall"):
                    continue
                names.append(str(key).removesuffix("ToolCall"))
                if _INSTALL.search(_grok_command(value)):
                    installs += 1
    result = _result(events)
    raw_usage = result.get("usage")
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    tokens = sum(int(usage.get(key) or 0) for key in ("inputTokens", "outputTokens"))
    page = _task_host(prompt)
    return {
        "permission_mode": permission_mode(events),
        "grok_approval": approval,
        "permission_denials": denials,
        "haiku_tokens": 0,
        "other_model_tokens": tokens,
        "grounded": bool(page and page in _result_hosts(events)),
        "bash_calls": sum(name.lower() in {"bash", "shell"} for name in names),
        "write_calls": sum(name.lower() in {"write", "edit"} for name in names),
        "installs": installs,
        "calls": [{"tool": name} for name in names],
    }
