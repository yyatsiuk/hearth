"""Synthetic CLI evidence for measured failures, invalid causes and incomplete live traces."""

import errno
import json
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from evals.capability import invalid, inventory, runtime
from evals.capability.commands import Pins
from evals.capability.inventory import MANIFEST, Data
from evals.capability.isolation import SONNET, Session
from evals.capability.steps import REQUEST_CAP
from evals.capability.tasks import read_jsonl

PINS = Pins("test-model", "low", "sha256:" + "f" * 64)


@pytest.fixture
def measured(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "auth.json").write_text(
        '{"tokens":{"access_token":"invented-marker"}}', encoding="utf-8"
    )
    isolated = Session(tmp_path, work, home, {})
    monkeypatch.setattr(runtime, "session", lambda _: nullcontext(isolated))

    def run(arm, events, *, code=1, stderr="", capped=False):
        raw = "\n".join(json.dumps(event) for event in events)
        monkeypatch.setattr(runtime, "invoke", lambda *_, **__: (raw, stderr, 1.25, capped, code))
        return runtime.measure(
            arm, tmp_path, tmp_path / arm, PINS, "Which?", tmp_path / "transcripts/run.jsonl"
        )

    return run


def claude_init(arm: str, cwd: Path) -> Data:
    inventory = json.loads(MANIFEST.read_text(encoding="utf-8"))[arm]
    return {
        **inventory,
        "type": "system",
        "subtype": "init",
        "model": SONNET,
        "cwd": str(cwd),
        "plugins": [{"name": name, "path": "builtin"} for name in inventory["plugins"]],
        "mcp_servers": [{"name": name, "status": "connected"} for name in inventory["servers"]],
    }


def test_disconnected_and_missing_hearth_keep_usage_and_fail_once(measured, tmp_path):
    for tag in ("hearth_mcp_disconnected", "hearth_tools_missing"):
        init = claude_init("cc_hearth", tmp_path / "work")
        if tag == "hearth_mcp_disconnected":
            init["mcp_servers"][0]["status"] = "failed"
        else:
            init["tools"].pop()
        result = {
            "type": "result",
            "is_error": False,
            "modelUsage": {"model": {"inputTokens": 3, "outputTokens": 2}},
            "total_cost_usd": 0.25,
            "result": "an unsupported answer",
        }
        run = measured("cc_hearth", [init, result], code=0)
        assert run["failure_tag"] == tag
        assert run["valid"] and run["call_failed"] and not run["budget_hit"]
        assert run["failure_cause"] == "arm" and run["answer"] == ""
        assert run["seconds"] == 1.25 and run["cost_usd"] == 0.25 and run["total_tokens"] == 5
        assert Path(run["transcript_path"]).is_file()


def test_codex_hearth_precheck_is_scored_without_invoking_client(measured, monkeypatch):
    async def broken(*args):
        raise TimeoutError("private preflight diagnostic")

    monkeypatch.setattr(runtime, "mcp_inventory", broken)
    run = measured("cx_hearth", [])
    assert run["failure_tag"] == "hearth_mcp_start"
    assert run["valid"] and run["call_failed"] and not run["budget_hit"]
    assert run["failure_cause"] == "arm" and run["answer"] == ""
    assert "private" not in json.dumps(run) and run["total_tokens"] is None


@pytest.mark.parametrize(
    ("message", "tag"),
    [
        ("Prompt is too long", "prompt_too_long"),
        ("Prompt is too long: 504 tokens beyond the limit", "prompt_too_long"),
        ("content policy violation", "content_policy"),
        ("invalid prompt: invalid field", "invalid_prompt"),
    ],
)
def test_known_client_failure_is_scored(measured, tmp_path, message, tag):
    init = claude_init("cc_builtin", tmp_path / "work")
    run = measured("cc_builtin", [init, {"type": "result", "is_error": True, "result": message}])
    assert run["failure_tag"] == tag
    assert run["valid"] and run["call_failed"] and not run["budget_hit"]
    assert run["failure_cause"] == "arm" and run["answer"] == ""
    assert "private diagnostic" not in json.dumps(run)


@pytest.mark.parametrize("missing_result", [False, True])
def test_unknown_client_failure_needs_review(measured, tmp_path, missing_result):
    events = [claude_init("cc_builtin", tmp_path / "work")]
    if not missing_result:
        events.append({"type": "result", "is_error": True, "result": "private diagnostic"})
    with pytest.raises(invalid.InvalidRun) as error:
        measured("cc_builtin", events, code=0 if missing_result else 1)
    assert error.value.cause == "unclassified"
    assert "private" not in error.value.reason


@pytest.mark.parametrize(
    ("vendor", "event"),
    [
        ("docker", {"type": "result", "api_error_status": 429, "result": "invalid prompt"}),
        ("gpt", {"type": "turn.failed", "error": {"status_code": 429, "message": "ENOSPC"}}),
        ("grok", {"type": "result", "http_status": "429", "result": "unauthorized"}),
    ],
)
def test_vendor_429_precedes_error_text_even_without_an_error_flag(vendor, event):
    with pytest.raises(invalid.InvalidRun, match="rate limit") as caught:
        invalid.client_failure(vendor, [event], 0, False)
    assert caught.value.cause == "vendor"


@pytest.mark.parametrize(
    "message",
    [
        "You've hit your weekly limit",
        "hit your plan limit",
        "WEEKLY LIMIT",
        "session limit",
        "plan limit reached",
        "5-hour limit reached",
        "spend limit reached",
        "resets at 10",
        "resets in 2 hours",
    ],
)
def test_limit_wording_in_failed_results_pauses_the_vendor(measured, tmp_path, message):
    init = claude_init("cc_builtin", tmp_path / "work")
    with pytest.raises(invalid.InvalidRun, match="rate limit") as caught:
        measured("cc_builtin", [init, {"type": "result", "is_error": True, "result": message}])
    assert caught.value.cause == "vendor"


@pytest.mark.parametrize(
    "message", ["limit reached", "context limit reached", "tool limit reached"]
)
def test_non_quota_limits_need_review(message: str) -> None:
    event = {"type": "error", "message": message}
    assert invalid.client_failure("gpt", [event], 1, False) == "unclassified"


def test_only_vendor_errors_count_as_limits() -> None:
    events = [
        {"type": "tool_call", "http_status": 429, "result": {"status": 429}},
        {"type": "item.completed", "item": {"status_code": 429}},
        {"type": "result", "is_error": False, "result": "weekly limit"},
    ]
    assert invalid.client_failure("grok", events, 0, False) is None


def test_grok_local_disk_quota_remains_a_harness_fault() -> None:
    with pytest.raises(invalid.InvalidRun) as caught:
        invalid.client_failure("grok", [], 1, False, stderr="EDQUOT: disk quota exceeded")
    assert caught.value.cause == "harness"


@pytest.mark.parametrize(
    ("events", "code", "cause"),
    [
        ([], 125, "harness"),
        ([{"type": "error", "message": "Access token has expired"}], 1, "vendor"),
        ([{"type": "error", "message": "429 Too Many Requests"}], 1, "vendor"),
        ([{"type": "error", "message": "503 service unavailable"}], 1, "vendor"),
        ([{"type": "error", "message": "401 invalid authentication"}], 1, "vendor"),
    ],
)
def test_preinit_and_vendor_failures_stay_invalid(measured, tmp_path, events, code, cause):
    with pytest.raises(invalid.InvalidRun) as error:
        measured("cc_builtin", events, code=code)
    assert error.value.cause == cause
    assert not (tmp_path / "transcripts/run.jsonl").exists()


@pytest.mark.parametrize("bad_init", ["model", "cwd", "extra_tool"])
def test_isolation_violations_outrank_product_failure(measured, tmp_path, bad_init):
    init = claude_init("cc_hearth", tmp_path / "work")
    init["tools"].pop()
    if bad_init == "extra_tool":
        init["tools"].append("unapproved")
    else:
        init[bad_init] = "incorrect"
    with pytest.raises(invalid.InvalidRun) as error:
        measured("cc_hearth", [init, {"type": "error", "message": "Prompt is too long"}])
    assert error.value.cause == "harness"
    assert not (tmp_path / "transcripts/run.jsonl").exists()


def test_watchdog_rechecks_missing_or_partial_payload(tmp_path):
    folder = tmp_path / "turn"
    (folder / "payloads").mkdir(parents=True)
    events = [{"payload": {"type": "inference_started"}}] * (REQUEST_CAP + 1)
    events.append(
        {
            "payload": {
                "type": "inference_completed",
                "response_payload": {"path": "payloads/1.json"},
            }
        }
    )
    (folder / "trace.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8"
    )
    assert not runtime.limit_reached(tmp_path)
    payload = folder / "payloads/1.json"
    payload.write_text('{"output_items":', encoding="utf-8")
    assert not runtime.limit_reached(tmp_path)
    payload.write_text('{"output_items":[]}', encoding="utf-8")
    with (folder / "trace.jsonl").open("a", encoding="utf-8") as log:
        log.write('{"payload":')
    assert not runtime.limit_reached(tmp_path)
    with (folder / "trace.jsonl").open("a", encoding="utf-8") as log:
        log.write('{"type":"done"}}\n')
    assert runtime.limit_reached(tmp_path)


def test_role_journal_keeps_origin_and_sanitized_vendor_cause(tmp_path, monkeypatch):
    def failed(*_):
        invalid.check_vendor("gpt", [{"type": "error", "message": "429 private details"}], 1, False)
        raise AssertionError("rate limit must be invalid")

    monkeypatch.setattr(invalid.time, "sleep", lambda _: None)
    with pytest.raises(invalid.InvalidRun):
        invalid.Checked(failed, "invented", "cc_builtin", "grader")("gpt", "", tmp_path)
    rows = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert [(r["origin"], r["cause"]) for r in rows] == [("role", "vendor")] * 2
    assert "private details" not in json.dumps(rows)


@pytest.mark.parametrize(
    ("event", "tag"),
    [
        ({"type": "error", "message": "content policy violation"}, "content_policy"),
        ({"type": "turn.failed", "error": {"message": "invalid prompt"}}, "invalid_prompt"),
    ],
)
def test_codex_can_fail_after_init_before_first_inference(measured, tmp_path, event, tag):
    run = measured("cx_builtin", [{"type": "thread.started"}, event])
    assert run["failure_tag"] == tag and run["failure_cause"] == "arm"
    assert run["valid"] and run["call_failed"] and not run["budget_hit"]
    assert run["total_tokens"] is None and run["answer"] == ""
    assert read_jsonl(Path(run["transcript_path"])) == [{"type": "thread.started"}, event]


def test_credential_in_failed_codex_output_discards_arm_record(measured, tmp_path):
    events = [{"type": "thread.started"}, {"type": "error", "message": "invented-marker"}]
    with pytest.raises(invalid.InvalidRun) as error:
        measured("cx_builtin", events)
    assert error.value.step == "credential" and error.value.cause == "harness"
    assert not (tmp_path / "transcripts/run.jsonl").exists()


@pytest.mark.parametrize("error_number", [errno.ENOENT, errno.EACCES, errno.ENOSPC])
def test_local_mcp_spawn_and_disk_faults_are_harness(measured, monkeypatch, error_number):
    async def unavailable(*args):
        raise ExceptionGroup("launch", [OSError(error_number, "invented local failure")])

    monkeypatch.setattr(runtime, "mcp_inventory", unavailable)
    with pytest.raises(invalid.InvalidRun) as error:
        measured("cx_hearth", [])
    assert error.value.cause == "harness"


def test_known_disk_failure_after_client_init_is_harness(measured, tmp_path):
    events = [
        claude_init("cc_builtin", tmp_path / "work"),
        {"type": "error", "message": "ENOSPC: no space left on device"},
    ]
    with pytest.raises(invalid.InvalidRun) as error:
        measured("cc_builtin", events)
    assert error.value.cause == "harness"
    assert not (tmp_path / "transcripts/run.jsonl").exists()


@pytest.mark.parametrize("wrong_model", [False, True])
def test_codex_crash_keeps_verified_evidence_from_partial_trace(measured, tmp_path, wrong_model):
    folder = tmp_path / "trace/one"
    payloads = folder / "payloads"
    payloads.mkdir(parents=True)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))["cx_builtin"]
    skills = "<skills_instructions>\n" + "\n".join(
        f"- {s}: a (file: x)" for s in manifest["skills"]
    )
    request = {
        "model": "wrong" if wrong_model else PINS.model,
        "reasoning": {"effort": PINS.effort},
        "input": [{"role": "developer", "content": [{"text": skills}]}],
        "tools": [{"type": "function", "name": t} for t in manifest["tools"]],
    }
    (payloads / "0.json").write_text(json.dumps({"cwd": str(tmp_path / "work")}), encoding="utf-8")
    (payloads / "1.json").write_text(json.dumps(request), encoding="utf-8")
    (payloads / "2.json").write_text('{"tool_name":"web__run"}', encoding="utf-8")
    (payloads / "3.json").write_text('{"value":', encoding="utf-8")
    rows = [
        {
            "type": "protocol_event_observed",
            "event_type": "session_configured",
            "event_payload": {"path": "payloads/0.json"},
        },
        {"type": "inference_started", "request_payload": {"path": "payloads/1.json"}},
        {
            "type": "tool_call_started",
            "tool_call_id": "call",
            "invocation_payload": {"path": "payloads/2.json"},
        },
        {
            "type": "tool_call_ended",
            "tool_call_id": "call",
            "status": "failed",
            "result_payload": {"path": "payloads/3.json"},
        },
        {"type": "inference_completed", "response_payload": {"path": "payloads/4.json"}},
    ]
    (folder / "trace.jsonl").write_text(
        "".join(json.dumps({"payload": p, "wall_time_unix_ms": 123}) + "\n" for p in rows)
        + '{"payload":',
        encoding="utf-8",
    )
    events = [
        {"type": "thread.started"},
        {"type": "turn.failed", "error": {"message": "invalid prompt"}},
    ]
    if wrong_model:
        with pytest.raises(invalid.InvalidRun) as error:
            measured("cx_builtin", events)
        assert error.value.step == "model" and error.value.cause == "harness"
        assert not (tmp_path / "transcripts/run.jsonl").exists()
    else:
        run = measured("cx_builtin", events)
        assert run["failure_tag"] == "invalid_prompt" and run["turns"] == 1
        assert [c["tool"] for c in run["calls"]] == ["web__run"]
        assert run["model"] == PINS.model and run["answer"] == ""


@pytest.mark.parametrize(
    "stderr", ["HTTP 429: retry later", "503 Service Unavailable", "authentication failed"]
)
def test_stderr_only_vendor_error_remains_invalid(measured, tmp_path, stderr):
    with pytest.raises(invalid.InvalidRun) as error:
        measured("cc_builtin", [claude_init("cc_builtin", tmp_path / "work")], stderr=stderr)
    assert error.value.cause == "vendor" and not (tmp_path / "transcripts/run.jsonl").exists()


def test_completed_mcp_inventory_missing_core_tool_has_its_own_tag(measured, monkeypatch):
    @asynccontextmanager
    async def transport(*args):
        yield (None, None)

    class Peer:
        async def initialize(self):
            pass

        async def list_tools(self):
            return SimpleNamespace(tools=[SimpleNamespace(name="search")])

    monkeypatch.setattr(inventory, "stdio_client", transport)
    monkeypatch.setattr(inventory, "ClientSession", lambda *_: nullcontext(Peer()))
    run = measured("cx_hearth", [])
    assert run["failure_tag"] == "hearth_tools_missing" and run["failure_cause"] == "arm"


def test_codex_required_hearth_startup_error_before_init_is_scored(measured, monkeypatch):
    async def ready(*args):
        return list(inventory.CORE)

    monkeypatch.setattr(runtime, "mcp_inventory", ready)
    run = measured(
        "cx_hearth",
        [],
        stderr="MCP startup failed: required MCP servers failed to initialize: hearth",
    )
    assert run["failure_tag"] == "hearth_mcp_start" and run["failure_cause"] == "arm"


def test_codex_timeout_before_first_request_has_a_gradable_answer(measured):
    run = measured("cx_builtin", [{"type": "thread.started"}], code=1, capped=True)
    assert run["budget_hit"] and run["valid"]
    assert run["answer"] == "" and run["turns"] is None
