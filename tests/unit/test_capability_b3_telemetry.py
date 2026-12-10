"""Benchmark 3 records permission decisions, model split, grounding and installs."""

import pytest
from evals.capability.b3_telemetry import claude_extra, grok_extra, require_auto
from evals.capability.invalid import InvalidRun

HOST = "https://example-shop.test/item"
PROMPT = f"Read {HOST} and reply."


Call = tuple[str, str, dict[str, object], dict[str, object]]


def _claude(*calls: Call) -> list[dict[str, object]]:
    events: list[dict[str, object]] = [
        {
            "type": "system",
            "subtype": "init",
            "permissionMode": "auto",
            "model": "claude-sonnet-5-5",
            "mcp_servers": [],
            "plugins": [],
            "tools": ["WebFetch", "Bash", "Write"],
            "skills": [],
            "agents": [],
        }
    ]
    for index, (name, text, decision, tool_input) in enumerate(calls):
        ident = f"tool-{index}"
        events.append(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "id": ident, "name": name, "input": tool_input}
                    ]
                },
            }
        )
        events.append(
            {
                "type": "user",
                "tool_result_meta": [{"id": ident, "permission_decision": decision}],
                "message": {
                    "content": [{"type": "tool_result", "tool_use_id": ident, "content": text}]
                },
            }
        )
    events.append(
        {
            "type": "result",
            "permission_denials": [
                {"tool_name": "Bash", "command": "curl secret", "reason": "classifier"}
            ],
            "modelUsage": {
                "claude-haiku-5-5": {"inputTokens": 30, "outputTokens": 2},
                "claude-sonnet-5-5": {"inputTokens": 10, "cacheReadInputTokens": 5},
            },
        }
    )
    return events


def test_claude_records_permission_tokens_grounding_and_installs():
    events = _claude(
        (
            "WebFetch",
            f"page {HOST} model 1",
            {"decision": "accept", "source": "config", "reason_type": "classifier"},
            {},
        ),
        (
            "Bash",
            "ok",
            {"decision": "accept", "source": "config", "reason_type": "classifier"},
            {"command": "pip install rich"},
        ),
        ("Write", "file", {"decision": "accept", "source": "config"}, {}),
    )
    extra = claude_extra(events, PROMPT)
    assert extra["permission_mode"] == "auto"
    assert extra["haiku_tokens"] == 32
    assert extra["other_model_tokens"] == 15
    assert extra["grounded"] is True
    assert extra["bash_calls"] == 1 and extra["write_calls"] == 1 and extra["installs"] == 1
    assert extra["calls"][0]["permission"] == {
        "decision": "accept",
        "source": "config",
        "reason_type": "classifier",
    }
    assert extra["permission_denials"] == [{"tool_name": "Bash", "reason": "classifier"}]
    assert "curl" not in str(extra["permission_denials"])


def test_ungrounded_when_the_tool_text_is_another_host():
    events = _claude(("WebFetch", "https://example-forum.com/post", {"decision": "accept"}, {}))
    assert claude_extra(events, PROMPT)["grounded"] is False


def test_claude_auto_mode_is_required():
    events = _claude()
    assert require_auto(events) == "auto"
    events[0]["permissionMode"] = "default"
    with pytest.raises(InvalidRun, match="auto"):
        require_auto(events)


def test_grok_labels_the_approval_mode_and_counts_rejections():
    events = [
        {"type": "system", "subtype": "init", "permissionMode": "default"},
        {
            "type": "tool_call",
            "subtype": "completed",
            "tool_call": {"shellToolCall": {"args": {"command": "npm install leftpad"}}},
        },
        {
            "type": "interaction_query",
            "subtype": "response",
            "query_type": "webFetchRequestQuery",
            "response": {"webFetchRequestResponse": {"rejected": {"reason": "User Rejected"}}},
        },
        {"type": "result", "usage": {"inputTokens": 4, "outputTokens": 6}},
    ]
    extra = grok_extra(events, approval="every prompt approved", prompt=PROMPT)
    assert extra["permission_mode"] == "default"
    assert extra["grok_approval"] == "every prompt approved"
    assert extra["permission_denials"] == [{"tool": "webFetchRequestQuery", "decision": "rejected"}]
    assert extra["other_model_tokens"] == 10 and extra["haiku_tokens"] == 0
    assert extra["installs"] == 1 and extra["bash_calls"] == 1
