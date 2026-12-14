"""Per-run telemetry for benchmark 3. Benchmark 1's claude() result is left unchanged."""

import json
import re
from typing import Any
from urllib.parse import urlsplit

from evals.capability.b3_grounding import read_host
from evals.capability.grok_stream import tool_input, tool_name
from evals.capability.invalid import InvalidRun
from evals.capability.telemetry import claude, host

# A shell line that installs a package. The report counts these beside Bash and Write.
_INSTALL = re.compile(
    r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:npm|pip3?|uv|apt-get|apt|brew|cargo)\s+install\b"
)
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


# Python http.server's stock error page. Crawl4AI's own API is FastAPI, so a bridge
# error carrying this page came from the harness egress proxy, not from a crawled site.
_STOCK_ERROR = ("<title>Error response</title>", "Error code: ")
# Crawl4AI's lookup refusal. With the harness DNS patch loaded it refuses only the
# sidecar's own names, so a refusal of any other web URL means the patch is not loaded.
_REFUSED = "URL blocked (SSRF protection): URL blocked"
_SELF = ("localhost", "127.0.0.1", "::1", "capbench-crawl4ai")


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(item.get("text") or "") for item in content if isinstance(item, dict))
    return ""


def _urls(value: object) -> list[str]:
    if isinstance(value, str):
        return [value] if "://" in value else []
    if isinstance(value, dict):
        return [url for item in value.values() for url in _urls(item)]
    if isinstance(value, list):
        return [url for item in value for url in _urls(item)]
    return []


def _public_web(url: str) -> bool:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or not host:
        return False
    return not any(host == name or host.startswith(name + "-") for name in _SELF)


def harness_error(content: object, tool_input: object = None) -> bool:
    """True for a bridge reply {"error": N, "detail": ...} that the harness caused."""
    try:
        body = json.loads(_text(content))
    except ValueError:
        return False
    if not isinstance(body, dict) or not isinstance(body.get("error"), int):
        return False
    detail = body.get("detail")
    if not isinstance(detail, str):
        return False
    if all(mark in detail for mark in _STOCK_ERROR):
        return True
    urls = _urls(tool_input)
    return _REFUSED in detail and bool(urls) and all(_public_web(url) for url in urls)


def require_crawl4ai_reads(events: list[dict[str, Any]]) -> None:
    """A Crawl4AI tool reply that the harness caused voids the run instead of scoring it."""
    uses = _uses(events)
    for event in events:
        for block in _blocks(event):
            if block.get("type") != "tool_result":
                continue
            use = uses.get(str(block.get("tool_use_id") or "")) or {}
            if not str(use.get("name") or "").startswith("mcp__crawl4ai__"):
                continue
            if harness_error(block.get("content"), use.get("input")):
                raise InvalidRun("crawl4ai", "crawl4ai harness error", cause="harness")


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


def _uses(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for event in events:
        for block in _blocks(event):
            if block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                found[block["id"]] = block
    return found


def _claude_reader(events: list[dict[str, Any]], page: str | None, arm: str) -> str | None:
    if not page:
        return None
    uses = _uses(events)
    for event in events:
        for block in _blocks(event):
            if block.get("type") != "tool_result":
                continue
            use = uses.get(str(block.get("tool_use_id") or ""))
            if use is None:
                continue
            name = str(use.get("name") or "")
            if read_host(name, use.get("input"), block, page, shell=arm == "cc_default"):
                return name
    return None


def _flagged_value(value: object) -> bool:
    if isinstance(value, str):
        return value.lower() not in {"", "off", "disabled", "false"}
    return value not in (False, None)


def _sets_stealth(value: object) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"enable_stealth", "user_agent_mode"} and _flagged_value(item):
                return True
            if _sets_stealth(item):
                return True
    elif isinstance(value, list):
        return any(_sets_stealth(item) for item in value)
    return False


def crawl4ai_stealth(events: list[dict[str, Any]]) -> bool:
    """True when a tool argument sets enable_stealth or user_agent_mode."""
    uses = _uses(events)
    if any(_sets_stealth(block.get("input")) for block in uses.values()):
        return True
    for event in events:
        body = event.get("tool_call")
        if isinstance(body, dict) and _sets_stealth(body):
            return True
    return False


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


def claude_extra(
    events: list[dict[str, Any]], prompt: str, *, arm: str = "cc_default"
) -> dict[str, Any]:
    base = claude(events)
    choices = _decisions(events)
    calls: list[dict[str, Any]] = []
    for ident, call in zip(_use_ids(events), base["calls"], strict=False):
        if isinstance(call, dict):
            calls.append({**call, "permission": choices.get(ident)})
    haiku, other = _model_tokens(_result(events).get("modelUsage"))
    page = _task_host(prompt)
    reader = _claude_reader(events, page, arm)
    return {
        "permission_mode": permission_mode(events),
        "permission_denials": _denials(events),
        "haiku_tokens": haiku,
        "other_model_tokens": other,
        "grounded": reader is not None if page else None,
        "grounded_tool": reader,
        "crawl4ai_stealth": crawl4ai_stealth(events),
        "bash_calls": sum(call["tool"] == "Bash" for call in calls),
        "write_calls": sum(call["tool"] in {"Write", "Edit"} for call in calls),
        "installs": _installs(events),
        "calls": calls,
    }


def _grok_reader(events: list[dict[str, Any]], page: str | None) -> str | None:
    if not page:
        return None
    for event in events:
        body = event.get("tool_call")
        if (
            event.get("type") != "tool_call"
            or event.get("subtype") != "completed"
            or not isinstance(body, dict)
        ):
            continue
        for key, value in body.items():
            if not str(key).endswith("ToolCall") or not isinstance(value, dict):
                continue
            name = tool_name(str(key), value)
            if read_host(name, tool_input(str(key), value), value.get("result"), page):
                return name
    return None


def _grok_servers(events: list[dict[str, Any]]) -> list[str]:
    for event in events:
        if event.get("type") != "system" or event.get("subtype") != "init":
            continue
        raw = event.get("mcp_servers", event.get("mcpServers", []))
        if not isinstance(raw, list):
            return []
        names = []
        for item in raw:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            if item.get("status") in {"connected", "ready"}:
                names.append(item["name"])
        return names
    return []


def grok_run(events: list[dict[str, Any]]) -> dict[str, Any]:
    """cursor-agent stream-json, not a Claude transcript."""
    init: dict[str, Any] = {}
    for event in events:
        if event.get("type") == "system" and event.get("subtype") == "init":
            init = event
            break
    result = _result(events)
    cwd = init.get("cwd")
    return {
        "catalog": {
            "servers": _grok_servers(events),
            "tools": sorted(init.get("tools", [])) if isinstance(init.get("tools"), list) else [],
            "skills": [],
            "plugins": [],
            "agents": [],
        },
        "model": init.get("model"),
        "cwd": cwd if isinstance(cwd, str) else None,
        "answer": result.get("result") or "",
        "calls": grok_extra(events, approval="", prompt="")["calls"],
        "turns": None,
        "call_failed": bool(result.get("is_error", not result)),
        "budget_hit": False,
        "private_tool_results": [],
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
                if not str(key).endswith("ToolCall") or not isinstance(value, dict):
                    continue
                names.append(tool_name(str(key), value))
                if _INSTALL.search(_grok_command(value)):
                    installs += 1
    result = _result(events)
    raw_usage = result.get("usage")
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    tokens = sum(int(usage.get(key) or 0) for key in ("inputTokens", "outputTokens"))
    page = _task_host(prompt)
    reader = _grok_reader(events, page)
    return {
        "permission_mode": permission_mode(events),
        "grok_approval": approval,
        "permission_denials": denials,
        "haiku_tokens": 0,
        "other_model_tokens": tokens,
        "grounded": reader is not None if page else None,
        "grounded_tool": reader,
        "crawl4ai_stealth": crawl4ai_stealth(events),
        "bash_calls": sum(name.lower() in {"bash", "shell"} for name in names),
        "write_calls": sum(name.lower() in {"write", "edit"} for name in names),
        "installs": installs,
        "calls": [{"tool": name} for name in names],
    }
