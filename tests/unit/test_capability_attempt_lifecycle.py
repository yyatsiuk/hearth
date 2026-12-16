import json
import subprocess
from argparse import Namespace
from contextlib import nullcontext
from datetime import date

import pytest
from evals.capability import invalid, isolation, runner
from evals.capability.runner import stop_own
from evals.capability.tasks import Task, read_jsonl, write_jsonl


def vendor_limit():
    invalid.check_vendor(
        "claude", [{"type": "error", "message": "429 Too Many Requests"}], 1, False
    )
    pytest.fail("vendor limit accepted")


@pytest.fixture
def batch_run(tmp_path, monkeypatch):
    runtime, batch = tmp_path / "runtime", tmp_path / "batch"
    runtime.mkdir()
    (runtime / "pin.json").write_text(
        json.dumps({"codex_model": "invented", "codex_effort": "low", "image": "test"}),
        encoding="utf-8",
    )
    task = Task(
        id="A1-01",
        row="A1",
        question="Which year?",
        gold="1996",
        locator="tile",
        valid_as_of=date(2000, 1, 1),
        url="https://invented.example/year",
    )
    tasks = tmp_path / "tasks.jsonl"
    write_jsonl(tasks, [task.model_dump(mode="json")])
    args = Namespace(
        runtime=runtime,
        batch=batch,
        tasks=tasks,
        mode=None,
        pass_number=1,
        cut="none",
        pilot=False,
        dry_run=False,
        task_limit=None,
        resume=False,
        hold_arms=[],
    )
    monkeypatch.setattr(isolation, "BENCH", tmp_path)
    monkeypatch.setattr(runner, "BENCH", tmp_path)
    monkeypatch.setattr(runner, "recover_services", lambda _: None)
    monkeypatch.setattr(runner, "pass_services", lambda *_: nullcontext("invented"))
    monkeypatch.setattr(runner, "check_tasks", lambda *_: None)
    monkeypatch.setattr(runner, "versions", lambda _: None)
    monkeypatch.setattr(runner, "pause_between_runs", lambda: None)
    monkeypatch.setattr(runner, "stop_own", lambda *_: None)

    def run(arms, resume=False):
        monkeypatch.setattr(runner, "plan", lambda *_: [(task, arm) for arm in arms])
        runner.run(Namespace(**{**vars(args), "resume": resume}))

    return run, batch


def test_shutdown_timeout_commits_first_answer_and_resume_only_retries_shutdown(
    batch_run, monkeypatch
):
    run, batch = batch_run
    measured = []
    observed = []

    def measure(arm, runtime, home, pins, prompt, trace):
        trace.parent.mkdir(exist_ok=True)
        trace.write_text('{"invented":true}\n', encoding="utf-8")
        (home / "cache").write_text("first read", encoding="utf-8")
        measured.append(arm)
        return {"valid": True, "answer": "1996", "total_tokens": 21, "transcript_path": str(trace)}

    def stop(_runtime, home):
        observed.append(read_jsonl(batch / "runs.jsonl"))
        raise subprocess.TimeoutExpired("inert stop", 60)

    monkeypatch.setattr(runner, "measure", measure)
    monkeypatch.setattr(runner, "stop_own", stop)
    arms = ["cc_hearth"]
    with pytest.raises(invalid.StopPass, match="operator"):
        run(arms)
    (row,) = read_jsonl(batch / "runs.jsonl")
    assert observed == [[row]]
    assert (row["answer"], row["total_tokens"]) == ("1996", 21)
    assert (batch / "transcripts/A1-01-cc_hearth.jsonl").read_text(
        encoding="utf-8"
    ) == '{"invented":true}\n'
    assert read_jsonl(batch / "invalid-runs.jsonl") == []
    assert json.loads((batch / "operator-attention.json").read_bytes())["arm"] == "cc_hearth"
    with pytest.raises(invalid.StopPass, match="operator"):
        run(arms, resume=True)
    monkeypatch.setattr(runner, "stop_own", lambda *_: observed.append("stopped"))
    run(arms, resume=True)
    assert measured == arms
    assert observed == [[row], [row], "stopped"]
    assert (batch / "cc_hearth/cache").read_text(encoding="utf-8") == "first read"
    assert not (batch / "operator-attention.json").exists()


def test_invalid_cleanup_failure_keeps_one_journal_entry_and_restores_before_retry(
    batch_run, monkeypatch
):
    run, batch = batch_run
    home = batch / "cc_hearth"

    def measure(*_):
        (home / "partial").touch()
        vendor_limit()

    def stop(*_):
        raise OSError("invented stop failure")

    monkeypatch.setattr(runner, "measure", measure)
    monkeypatch.setattr(runner, "stop_own", stop)
    with pytest.raises(invalid.StopPass, match="operator"):
        run(["cc_hearth"])
    assert len(read_jsonl(batch / "invalid-runs.jsonl")) == 1
    assert read_jsonl(batch / "runs.jsonl") == []
    assert (batch / "in-flight.json").is_file()
    monkeypatch.setattr(runner, "stop_own", lambda *_: None)

    def recovered(*_):
        assert not (home / "partial").exists()
        return {"valid": True, "answer": "1996"}

    monkeypatch.setattr(runner, "measure", recovered)
    run(["cc_hearth"], resume=True)
    assert len(read_jsonl(batch / "invalid-runs.jsonl")) == 1
    assert len(read_jsonl(batch / "runs.jsonl")) == 1


@pytest.mark.parametrize("interrupt", [False, True])
def test_three_lifetime_invalid_attempts_make_one_final_answer(batch_run, monkeypatch, interrupt):
    run, batch = batch_run
    attempts = []

    def fail(arm, *_):
        attempts.append(arm)
        vendor_limit()

    monkeypatch.setattr(runner, "measure", fail)
    arms = ["cc_hearth"]
    with pytest.raises(invalid.StopPass, match="retry"):
        run(arms)
    assert len(attempts) == 2
    if interrupt:
        append = invalid.record

        def interrupted(*args, **kwargs):
            append(*args, **kwargs)
            raise KeyboardInterrupt

        with monkeypatch.context() as m:
            m.setattr(invalid, "record", interrupted)
            with pytest.raises(KeyboardInterrupt):
                run(arms, resume=True)
    run(arms, resume=True)
    run(arms, resume=True)
    (row,) = read_jsonl(batch / "runs.jsonl")
    journal = read_jsonl(batch / "invalid-runs.jsonl")
    assert (row["arm"], row["valid"], row["call_failed"], row["failure_cause"]) == (
        "cc_hearth",
        True,
        True,
        "invalid_exhausted",
    )
    assert row["failure_tag"] == "claude rate limit"
    assert all(r["origin"] == "runner" and r["cause"] == "vendor" for r in journal)
    assert [e["attempt"] for e in journal] == [1, 2, 3]
    assert attempts == arms * 3


def test_vendor_and_arm_start_failures_stop_on_third_consecutive(batch_run, monkeypatch):
    run, batch = batch_run
    arms = ["cc_hearth", "cc_builtin", "cx_hearth"]
    measured = []

    def fail(arm, *_):
        measured.append(arm)
        if arm == "cc_builtin":
            vendor_limit()
        return {
            "valid": True,
            "answer": "",
            "budget_hit": False,
            "call_failed": True,
            "failure_cause": "arm",
            "failure_tag": "hearth_mcp_start",
        }

    monkeypatch.setattr(runner, "measure", fail)
    with pytest.raises(invalid.StopPass, match="three consecutive"):
        run(arms)
    assert measured == ["cc_hearth", "cc_builtin", "cc_builtin"]
    assert [row["arm"] for row in read_jsonl(batch / "runs.jsonl")] == ["cc_hearth"]


def test_shutdown_deadline_allows_browser_to_exit(batch_run, monkeypatch):
    _, batch = batch_run
    calls = []
    monkeypatch.setattr(runner, "server", lambda *_: {"command": "inert", "env": {}})
    monkeypatch.setattr(runner, "session", lambda _: nullcontext(Namespace(env={}, cwd=batch)))
    monkeypatch.setattr(runner.subprocess, "run", lambda *args, **kw: calls.append(kw))
    stop_own(batch.parent, batch / "cc_hearth")
    assert calls[0]["timeout"] >= 60


def test_failed_snapshot_consumes_a_harness_attempt_before_client_starts(batch_run, monkeypatch):
    run, batch = batch_run

    def denied(*args, **kwargs):
        raise PermissionError("unreadable invented file")

    monkeypatch.setattr(runner.checkpoint.shutil, "copytree", denied)
    monkeypatch.setattr(
        runner, "measure", lambda *_: pytest.fail("client started without snapshot")
    )
    with pytest.raises(invalid.StopPass, match="retry"):
        run(["cc_hearth"])
    run(["cc_hearth"], resume=True)
    assert [r["cause"] for r in read_jsonl(batch / "invalid-runs.jsonl")] == ["harness"] * 3
    [final] = read_jsonl(batch / "runs.jsonl")
    assert final["failure_cause"] == "invalid_exhausted"
