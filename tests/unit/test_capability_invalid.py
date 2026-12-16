import json
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import nullcontext, suppress
from datetime import date

import psutil
import pytest
from evals.capability import checkpoint, invalid, isolation, runner, telemetry
from evals.capability.client_lifetime import await_client_exit
from evals.capability.commands import Pins
from evals.capability.inventory import MANIFEST, assert_catalog
from evals.capability.isolation import SONNET
from evals.capability.login import codex_login, login_state
from evals.capability.runner import plan
from evals.capability.runtime import validate_no_tools
from evals.capability.steps import request_steps
from evals.capability.tasks import Task, read_jsonl, write_jsonl

from tests.support.platform import posix_modes, posix_processes


@pytest.mark.parametrize("cut,n", [("none", 50), ("codex-50", 50), ("a-80", 40)])
def test_each_member_of_every_arm_pair_goes_first_equally(cut, n):
    rows = ["A1", "A2", *(f"B{i}" for i in range(1, 8)), "C1", "C2"]
    tasks = [
        Task.model_construct(id=f"{row}-{i:02}", row=row)
        for row in rows
        for i in range(1, (n if row.startswith("A") else 10) + 1)
    ]
    for number in (1, 2, 3):
        grouped = defaultdict(list)
        for t, arm in plan(tasks, number, cut):
            grouped[t.id].append(arm)
        for left, right in (
            ("cc_builtin", "cc_hearth"),
            ("cc_hearth", "cc_shell"),
            ("cx_builtin", "cx_hearth"),
        ):
            first = Counter(
                arms.index(left) < arms.index(right)
                for arms in grouped.values()
                if left in arms and right in arms
            )
            assert first[True] == first[False]
        if number == 1 and cut != "none":
            for row in ["A1", "A2"]:
                assert [
                    k for k, v in grouped.items() if k.startswith(row) and "cx_builtin" in v
                ] == [f"{row}-{i:02}" for i in range(1, 26)]


def test_pure_catalog_lookup_exempt_once_mixed_call_charged(tmp_path):
    trace = tmp_path / "trace.jsonl"
    (tmp_path / "payloads").mkdir()
    pure = 'text(ALL_TOOLS.filter(x=>x.name.includes("scrape")))'

    def count(cells):
        events = []
        for i, cell in enumerate(cells):
            path = f"payloads/{i}.json"
            (tmp_path / path).write_text(
                json.dumps(
                    {"output_items": [{"type": "custom_tool_call", "name": "exec", "input": cell}]}
                ),
                encoding="utf-8",
            )
            events += [
                {"payload": {"type": "inference_started"}},
                {"payload": {"type": "inference_completed", "response_payload": {"path": path}}},
            ]
        trace.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        return request_steps(trace)

    assert count([pure, pure]) == (2, 1)
    assert count([pure + "; text(await tools.other())"]) == (1, 0)
    assert count(["text('ALL_TOOLS')"]) == (1, 0)


@pytest.mark.parametrize(
    "vendor,events,reason",
    [
        (
            "claude",
            [{"type": "result", "is_error": True, "result": "401 invalid authentication"}],
            "login",
        ),
        (
            "claude",
            [{"type": "result", "is_error": True, "result": "429 Too Many Requests"}],
            "rate",
        ),
        (
            "gpt",
            [{"type": "turn.failed", "error": {"message": "503 Service Unavailable"}}],
            "server",
        ),
        ("gpt", [{"type": "error", "message": "refresh token expired"}], "login"),
    ],
)
def test_vendor_errors_are_invalid(vendor, events, reason):
    with pytest.raises(invalid.InvalidRun, match=reason):
        invalid.check_vendor(vendor, events, 1, False)
    invalid.check_vendor(
        vendor, [{"type": "item.completed", "item": {"text": "HTTP 503"}}], 0, False
    )


def test_no_tool_exec_with_or_without_nested_tool_is_invalid():
    base = json.loads(MANIFEST.read_bytes())["cx_builtin"]
    catalog = {**base, "tools": [t for t in base["tools"] if t != "web__run"]}
    data = {"catalog": catalog, "model": "test", "effort": "low", "calls": []}
    pin = Pins("test", "low", "image")
    validate_no_tools(data, "gpt", pin)
    for calls in ([{"tool": "functions.exec"}], [{"tool": "functions.view_image"}]):
        with pytest.raises(invalid.InvalidRun, match="no-tool"):
            validate_no_tools({**data, "calls": calls}, "gpt", pin)


def test_no_tool_retries_logs_each_invalid_and_stops_on_three(tmp_path, monkeypatch):
    monkeypatch.setattr(invalid.time, "sleep", lambda _: None)

    def fail(vendor, prompt, runtime):
        raise invalid.InvalidRun("isolation", "failed check")

    ask = invalid.Checked(fail, "A1-01", "cc_builtin", "grade")
    with pytest.raises(invalid.InvalidRun):
        ask("gpt", "", tmp_path)
    with pytest.raises(invalid.StopPass):
        ask("gpt", "", tmp_path)
    rows = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert len(rows) == 3
    assert all(
        (r["task"], r["arm"], r["step"], r["vendor"]) == ("A1-01", "cc_builtin", "grade", "gpt")
        for r in rows
    )


@posix_modes
def test_refreshed_login_survives_retry_and_new_owner_login_wins(tmp_path):

    owner = tmp_path / ".codex/auth.json"
    owner.parent.mkdir()

    def token(n):
        return json.dumps(
            {"auth_mode": "chatgpt", "tokens": {"refresh_token": f"invented-{n}"}}
        ).encode()

    owner.write_bytes(token(1))
    with pytest.raises(RuntimeError), codex_login(tmp_path, tmp_path / "first"):
        (tmp_path / "first" / "auth.json").write_bytes(token(2))
        raise RuntimeError("interrupted")
    with codex_login(tmp_path, tmp_path / "second"):
        assert (tmp_path / "second" / "auth.json").read_bytes() == token(2)
    assert owner.read_bytes() == token(1)
    assert (login_state(tmp_path) / "auth.json").stat().st_mode & 0o077 == 0
    # An abruptly terminated driver leaves the active directory, possibly with a newer token.
    interrupted = login_state(tmp_path) / "active"
    interrupted.mkdir()
    (interrupted / "auth.json").write_bytes(token(4))
    (interrupted / "config.toml").write_text("discarded prior configuration", encoding="utf-8")
    with codex_login(tmp_path, tmp_path / "recovered"):
        assert (tmp_path / "recovered/auth.json").read_bytes() == token(4)
        assert not (tmp_path / "recovered/config.toml").exists()
    owner.write_bytes(token(3))
    with codex_login(tmp_path, tmp_path / "third"):
        assert (tmp_path / "third" / "auth.json").read_bytes() == token(3)


def test_scored_interrupt_invalid_restore_and_resume(tmp_path, monkeypatch):

    batch = tmp_path / "batch"
    batch.mkdir()
    arm = "cc_hearth"
    home = batch / arm
    home.mkdir()
    (home / "cache").write_text("cold", encoding="utf-8")
    write_jsonl(batch / "runs.jsonl", [])
    write_jsonl(batch / "invalid-runs.jsonl", [])
    monkeypatch.setattr(runner, "BENCH", tmp_path)
    monkeypatch.setattr(runner, "pause_between_runs", lambda: None)
    monkeypatch.setattr(runner, "stop_own", lambda runtime, home: None)
    task = Task.model_construct(id="A1-01", row="A1", question="Which?")
    other = task.model_copy(update={"id": "A1-02"})
    checkpoint.begin(batch, task.id, arm)
    (home / "cache").write_text("partial", encoding="utf-8")
    assert checkpoint.recover(batch, [], lambda _: None)
    assert (home / "cache").read_text(encoding="utf-8") == "cold"
    calls = []

    def attempt(*args):
        calls.append(args[0])
        if args[0] == arm:
            assert (home / "cache").read_text(encoding="utf-8") == "cold"
            (home / "cache").write_text("warmed", encoding="utf-8")
        raise invalid.InvalidRun("inventory", "missing tool")

    monkeypatch.setattr(runner, "measure", attempt)
    pins = Pins("test", "low", "image")
    with pytest.raises(invalid.StopPass, match="three consecutive"):
        runner.run_pairs([(task, arm), (other, "cc_builtin")], tmp_path, batch, pins, 1, False, [])
    assert calls == [arm, arm, "cc_builtin"]
    assert not (batch / "in-flight.json").exists()
    settled = read_jsonl(batch / "runs.jsonl")
    assert [(r["id"], r["arm"], r["failure_cause"]) for r in settled] == [
        (task.id, arm, "invalid_exhausted")
    ]
    journal = read_jsonl(batch / "invalid-runs.jsonl")
    assert [r["step"] for r in journal] == ["interrupted", "inventory", "inventory", "inventory"]
    monkeypatch.setattr(runner, "measure", lambda *args: {"valid": True, "call_failed": False})
    runner.run_pairs([(other, "cc_builtin")], tmp_path, batch, pins, 1, False, settled)
    assert len(read_jsonl(batch / "runs.jsonl")) == 2
    assert read_jsonl(batch / "invalid-runs.jsonl") == journal


def test_baseline_hearth_in_page_content_is_allowed():

    init = json.loads(MANIFEST.read_bytes())["cc_builtin"]
    event = {
        "type": "system",
        "subtype": "init",
        "model": SONNET,
        "tools": init["tools"],
        "agents": init["agents"],
        "plugins": [{"name": x, "path": "builtin"} for x in init["plugins"]],
        "mcp_servers": [],
        "skills": [],
    }
    result = telemetry.claude(
        [
            event,
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "synthetic",
                            "content": "Hearthstone and mcp__hearth are mentioned on a web page",
                        }
                    ]
                },
            },
        ]
    )
    assert_catalog(
        "cc_builtin", result["catalog"], result["init_context"], model=SONNET, expected=SONNET
    )
    with pytest.raises(invalid.InvalidRun, match="baseline"):
        assert_catalog("cc_builtin", init, "run hearth mcp", model=SONNET, expected=SONNET)


def test_runner_resume_keeps_valid_results_cold_retries_and_audit(tmp_path, monkeypatch):
    """Drive the CLI entry point twice with synthetic answers and inert services."""
    bench = tmp_path / "bench"
    runtime = bench / "runtime"
    runtime.mkdir(parents=True)
    task_file = tmp_path / "tasks.jsonl"
    task = Task(
        id="A1-01",
        row="A1",
        question="Which tile?",
        gold="blue",
        locator="tile",
        valid_as_of=date(2000, 1, 1),
        url="https://invented.example/tiles",
    )
    write_jsonl(task_file, [task.model_dump(mode="json")])
    (runtime / "pin.json").write_text(
        json.dumps({"codex_model": "test", "codex_effort": "low", "image": "sha256:" + "f" * 64}),
        encoding="utf-8",
    )
    monkeypatch.setattr(isolation, "BENCH", bench)
    monkeypatch.setattr(runner, "BENCH", bench)
    monkeypatch.setattr(runner, "check_tasks", lambda *_: None)
    monkeypatch.setattr(runner, "versions", lambda *_: None)
    monkeypatch.setattr(runner, "recover_services", lambda *_: None)
    monkeypatch.setattr(runner, "pass_services", lambda *_: nullcontext("capbench-shell"))
    monkeypatch.setattr(runner, "pause_between_runs", lambda: None)
    monkeypatch.setattr(runner, "stop_own", lambda *_: None)
    batch = bench / "batch"

    def intermittent(arm, *_args):
        if arm in {"cc_hearth", "cc_shell"}:
            raise invalid.InvalidRun("login", "login error")
        return {"valid": True, "answer": "blue"}

    monkeypatch.setattr(runner, "measure", intermittent)
    monkeypatch.setattr(
        sys,
        "argv",
        ["runner", "--runtime", str(runtime), "--tasks", str(task_file), "--batch", str(batch)],
    )
    with pytest.raises(invalid.StopPass, match="three consecutive"):
        runner.main()
    first = read_jsonl(batch / "runs.jsonl")
    assert [r["arm"] for r in first] == ["cc_builtin"]
    seen = []

    def recovered(arm, *_args):
        seen.append(arm)
        return {"valid": True, "answer": "blue"}

    monkeypatch.setattr(runner, "measure", recovered)
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--resume"])
    runner.main()
    assert len(read_jsonl(batch / "invalid-runs.jsonl")) == 3
    assert seen == ["cc_hearth", "cc_shell", "cx_builtin", "cx_hearth"]
    assert read_jsonl(batch / "runs.jsonl")[:1] == first


@posix_processes
def test_killed_driver_releases_attempt_and_terminates_its_client(tmp_path):
    # The stand-in is our own process; it never starts an agent or opens a network connection.
    driver = """
import os, subprocess, sys
from pathlib import Path
from evals.capability.client_lifetime import guarded
batch = Path(sys.argv[1])
program = "import os,sys,time; print(os.getpid(), flush=True); time.sleep(20)"
with guarded([sys.executable, "-c", program], batch) as (args, fds):
    with subprocess.Popen(args, pass_fds=fds, start_new_session=True,
                          stdout=subprocess.PIPE, text=True) as proc:
        print(proc.stdout.readline().strip(), flush=True)
        os._exit(55)
"""
    child = subprocess.run(
        [sys.executable, "-c", driver, str(tmp_path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        encoding="utf-8",
    )
    assert child.returncode == 55
    await_client_exit(tmp_path)
    # Kernel signal delivery and init reaping can finish just after our shared lock releases.
    with suppress(psutil.NoSuchProcess):
        client = psutil.Process(int(child.stdout))
        deadline = time.monotonic() + 3
        while client.status() != psutil.STATUS_ZOMBIE:
            assert time.monotonic() < deadline, "guarded client survived driver exit"
            time.sleep(0.01)
