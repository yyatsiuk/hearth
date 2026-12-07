"""Classify observed tool results. Unobserved causes remain unknown."""

import re

from evals.capability.tasks import Record

# Vendor preflight failure and a publisher's HTTP refusal have different meanings.
SIGNALS = (
    (
        "host refused by the tool",
        r"unable to verify if domain|unable to fetch from|host_refused|domain safety check",
    ),
    ("bot check", r"bot[_ ]check|captcha|challenge[_ ]page|verify (?:that )?you are human"),
    (
        "HTTP error from the site",
        r"(?:HTTP[/\d. ]*|status[ _:=]+)[45]\d\d\b|^4\d\d$|^5\d\d$|not_found",
    ),
    ("no JavaScript", r"requires? javascript|enable javascript|javascript (?:is )?disabled"),
    (
        "file not decoded",
        r"raw (?:zip|compressed bytes)|flatedecode|could not decode|file_not_decoded",
    ),
    ("window or budget ran out", r"content truncated|window exhausted|max.turns|out of budget"),
    ("search did not find it", r"no search results|empty.search|no results found"),
)


def validate_client_failure(
    call_failed: bool, budget_hit: bool, cause: object, tag: object
) -> None:
    if call_failed and not budget_hit:
        if cause not in ("arm", "invalid_exhausted") or not isinstance(tag, str) or not tag.strip():
            raise ValueError("invalid failed client invocation: missing final cause or reason tag")
    elif cause is not None:
        raise ValueError("invalid failed client invocation: inconsistent call or budget flags")


def failure_tag(run: Record, outcome: str, tool_results: str = "") -> str | None:
    if outcome == "CORRECT":
        return None
    if run.get("budget_hit"):
        return "window or budget ran out"
    if run.get("call_failed"):
        return str(run["failure_tag"])
    calls = run.get("calls", [])
    signals = [str(call.get("status", "")) for call in calls] + [tool_results]
    for name, pattern in SIGNALS:
        if any(re.search(pattern, value, re.I) for value in signals):
            return name
    if outcome == "WRONG" and any(
        str(call.get("status", "")).lower() in {"ok", "success", "200", "completed"}
        and call.get("characters")
        and any(
            word in str(call.get("tool", "")).lower()
            for word in ("read", "fetch", "scrape", "open_page")
        )
        for call in calls
    ):
        return "page read but answer wrong"
    return "unclassified"


def result_text(event: Record) -> str:
    """Read explicit error envelopes only. Ordinary page bodies are untrusted content."""
    if event.get("type") == "user":
        content = event.get("message", {}).get("content", [])
        if isinstance(content, list):
            return "\n".join(
                str(block.get("content", ""))
                for block in content
                if isinstance(block, dict)
                and block.get("type") == "tool_result"
                and block.get("is_error")
            )
    if event.get("type") == "capability.tool_result":
        result = event.get("result", {})
        if isinstance(result, dict):
            return str(result.get("error") or result.get("status") or "")
    item = event.get("item", {})
    if isinstance(item, dict) and item.get("type") in {
        "mcp_tool_call",
        "web_search",
        "command_execution",
        "web_search_call",
    }:
        return str(item.get("error") or item.get("status") or "")
    return ""
