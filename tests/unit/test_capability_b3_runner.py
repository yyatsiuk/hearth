"""Review fixes: clean home, inventory, dry-run, effort, and the Grok tool cap."""

import json
import sys
import tomllib
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from functools import partial
from pathlib import Path

import pytest
from evals.capability import b3_canary, b3_locks, b3_runner, containers, runtime
from evals.capability.b3_analyze import split_crawl4ai
from evals.capability.b3_canary import check as check_canary
from evals.capability.b3_codex import require_effort
from evals.capability.b3_finish import TranscriptPaths
from evals.capability.b3_home import SEARCH_CONFIG, restore_clean, snapshot_clean
from evals.capability.b3_inventory import require_connected
from evals.capability.b3_invoke import invoke_capped
from evals.capability.b3_plan import BenchTask, arms_for
from evals.capability.b3_probe import probe_commands
from evals.capability.b3_runner import Job, dry_run, run_task
from evals.capability.b3_services import Service, arm_services
from evals.capability.commands import B3_ARMS, Pins, command
from evals.capability.containers import PROXY
from evals.capability.invalid import InvalidRun, client_failure
from evals.capability.isolation import SONNET, Session
from evals.capability.mcp_bridge import Endpoint, StdioSpec
from evals.capability.playwright_arm import profile_directory
from evals.capability.tasks import read_jsonl, write_jsonl

from tests.support.platform import posix_modes

# The three Claude arms every first-pass task runs, before any arm with a narrower scope.
CLAUDE_CORE = ("cc_default", "cc_hearth3", "cc_hearth_added")

PINS = Pins(
    "example-model",
    "low",
    "sha256:" + "ab" * 32,
    network="capbench-shell-" + "cd" * 16,
    mcp_token="secret-token-value",
    wigolo_image="sha256:" + "ef" * 32,
    playwright_image="sha256:" + "12" * 32,
    tavily_image="sha256:" + "34" * 32,
    pagesift_image="sha256:" + "56" * 32,
)


@pytest.fixture(autouse=True)
def isolated_locks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAPBENCH_CHROME_LOCK", str(tmp_path / "chrome.lock"))
    monkeypatch.setenv("CAPBENCH_PACING_DIR", str(tmp_path / "hosts"))
    monkeypatch.delenv("CAPBENCH_CHROME_HOME", raising=False)
    monkeypatch.setattr(b3_locks, "PAUSE", 0)
    key = tmp_path / "tavily.key"
    key.write_text("tvly-fixture-not-a-key\n", encoding="utf-8")
    monkeypatch.setenv("CAPBENCH_TAVILY_KEY_FILE", str(key))


def test_restore_removes_a_cache_written_between_hearth_runs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean", encoding="utf-8")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    (home / "cache.db").write_text("run-1", encoding="utf-8")
    restore_clean(home, snap, lambda path: None)
    assert not (home / "cache.db").exists()
    assert (home / "config.toml").read_text(encoding="utf-8") == "clean"
    (home / "cache.db").write_text("run-2", encoding="utf-8")
    restore_clean(home, snap, lambda path: None)
    assert not (home / "cache.db").exists()


def test_w_draw_alternates_which_browser_arm_goes_first() -> None:
    even = arms_for(BenchTask("W1-02", "W1", "q", 2, 1), 1)
    odd = arms_for(BenchTask("W1-01", "W1", "q", 1, 1), 1)
    assert even.index("cc_hearth3") < even.index("cc_playwright_ext")
    assert odd.index("cc_playwright_ext") < odd.index("cc_hearth3")
    assert even[-3:] == odd[-3:] == ["cc_hearth_installed", "cc_tavily", "cc_pagesift"]
    late = arms_for(BenchTask("R1-99", "R1", "q", 9, 99), 1)
    assert late == [
        *CLAUDE_CORE,
        "cc_hearth_public",
        "cc_wigolo",
        "cc_playwright",
        "cc_crawl4ai",
        "cc_hearth_installed",
        "cc_tavily",
        "cc_pagesift",
    ]


def test_missing_mcp_server_is_a_harness_invalid_run() -> None:
    for arm in ("cc_hearth3", "cc_hearth_added", "cc_hearth_installed"):
        with pytest.raises(InvalidRun, match="not connected") as raised:
            require_connected(arm, {"catalog": {"servers": []}})
        assert raised.value.cause == "harness"
        require_connected(arm, {"catalog": {"servers": ["hearth"]}})
    require_connected("cx_hearth3", {"catalog": {"servers": ["mcp__hearth"]}})
    with pytest.raises(InvalidRun, match="cc_default"):
        require_connected("cc_default", {"catalog": {"servers": ["hearth"]}})


def test_codex_builtin_effort_must_match_the_pin(tmp_path: Path) -> None:
    binary = tmp_path / "codex"
    binary.write_bytes(b'preamble model_reasoning_effort = "max" trailer')
    with pytest.raises(ValueError, match="differs"):
        require_effort(PINS, binary)
    binary.write_bytes(b'model_reasoning_effort = "low"')
    require_effort(PINS, binary)


def test_dry_run_prints_every_arm_and_masks_the_secret() -> None:
    task = BenchTask("W1-02", "W1", "Read secret-token-value", 2, 1)
    text = dry_run(task, Path("/bench/runtime"), Path("/bench/home"), PINS)
    assert "secret-token-value" not in text
    assert "***" in text
    for arm in B3_ARMS:
        assert arm in text


@pytest.mark.parametrize("arm", ["cc_hearth3", "cc_hearth_added"])
def test_hearth_service_restores_the_home_and_starts_the_relay(tmp_path: Path, arm: str) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean", encoding="utf-8")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    (home / "cache.db").write_text("stale", encoding="utf-8")
    stopped: list[Path] = []
    calls: list[tuple[str, ...]] = []

    def connected_bridge(spec: StdioSpec) -> AbstractContextManager[Endpoint]:
        assert spec.env["HEARTH_CONNECTED_BROWSER__ALLOW_MCP"] == "true"
        assert json.loads(spec.env["HEARTH_CONNECTED_ANY_SITE"]) == {"enabled": True}
        return _bridge(spec)

    with arm_services(
        Service(arm, PINS, Path("/bench/runtime"), home, tmp_path / "work", snap),
        run=lambda *args: calls.append(args) or "",
        bridge=connected_bridge,
        stop=stopped.append,
    ) as ready:
        assert ready.pins.mcp_url == "http://capbench-mcp:9/mcp"
        assert not (home / "cache.db").exists()
    assert stopped == [home, home]
    assert any(args[0] == "rm" for args in calls)


@pytest.mark.parametrize("arm", ["cc_hearth_public", "cc_hearth_installed"])
def test_public_hearth_service_restores_the_home_with_the_connected_browser_off(
    tmp_path: Path, arm: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean", encoding="utf-8")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    (home / "cache.db").write_text("stale", encoding="utf-8")
    stopped: list[Path] = []

    def public_bridge(spec: StdioSpec) -> AbstractContextManager[Endpoint]:
        assert spec.env["HEARTH_CONNECTED_BROWSER__ALLOW_MCP"] == "false"
        assert json.loads(spec.env["HEARTH_CONNECTED_ANY_SITE"]) == {"enabled": False}
        return _bridge(spec)

    with arm_services(
        Service(arm, PINS, Path("/bench/runtime"), home, tmp_path / "work", snap),
        run=lambda *_args: "",
        bridge=public_bridge,
        stop=stopped.append,
    ) as ready:
        assert ready.pins.mcp_url == "http://capbench-mcp:9/mcp"
        assert not (home / "cache.db").exists()
    assert stopped == [home, home]


def test_probe_sends_container_browsers_through_the_egress_proxy(tmp_path: Path) -> None:
    env = tmp_path / "crawl4ai.env"
    env.write_text("CRAWL4AI_API_TOKEN=not-in-argv\n", encoding="utf-8")
    commands = probe_commands("sha256:" + "ab" * 32, "capbench-shell-" + "cd" * 16, str(env))
    assert commands["cc_hearth_added"] == commands["cc_hearth3"]
    assert commands["cc_hearth_installed"] == commands["cc_hearth_public"]
    browser = " ".join(commands["cc_playwright"])
    assert PROXY in browser and "example.com" in browser
    crawl = " ".join(commands["cc_crawl4ai"])
    assert "not-in-argv" not in crawl and "--env-file" in crawl
    assert commands["cc_playwright_ext"][0] == "skip"


def test_analysis_splits_flagged_crawl4ai_rows() -> None:
    rows = [
        {"arm": "cc_crawl4ai", "id": "R1-01", "crawl4ai_stealth": True},
        {"arm": "cc_crawl4ai", "id": "R1-02", "crawl4ai_stealth": False},
        {"arm": "cc_hearth3", "id": "R1-01", "crawl4ai_stealth": True},
    ]
    split = split_crawl4ai(rows)
    assert split == {"with_stealth_fields": ["R1-01"], "without_stealth_fields": ["R1-02"]}


def test_grok_run_stops_after_the_tool_cap(tmp_path: Path) -> None:
    script = tmp_path / "talk.py"
    script.write_text(
        "import json, time\n"
        "for i in range(40):\n"
        "    print(json.dumps({'type': 'tool_call', 'subtype': 'completed', 'n': i}), flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    cwd = tmp_path / "work"
    cwd.mkdir()
    done = invoke_capped(
        [sys.executable, str(script)],
        Session(tmp_path, cwd, tmp_path / "home", {"PATH": "/usr/bin:/bin"}),
        b"",
        cap=3,
    )
    assert done.tool_cap is True
    assert done.text.count('"tool_call"') == 3


@contextmanager
def _bridge(_spec: object) -> Iterator[Endpoint]:
    yield Endpoint(9, "http://127.0.0.1:9/mcp", "http://capbench-mcp:9/mcp")


def test_invalid_run_is_journaled_and_a_third_failure_is_exhausted(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean", encoding="utf-8")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    batch = tmp_path / "batch"
    batch.mkdir()
    task = BenchTask("R1-99", "R1", "q", 1, 99)

    def fail(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise InvalidRun("inventory", "required MCP server was not connected", cause="harness")

    job = Job(task, Path("/bench/runtime"), home, PINS, batch, snap, 1)
    core = frozenset(CLAUDE_CORE)
    run_task(
        job, arms=core, run=lambda *_a: "", measure_fn=fail, stop=lambda _p: None, bridge=_bridge
    )
    journal = (batch / "invalid-runs.jsonl").read_text(encoding="utf-8")
    assert journal.count("inventory") == 6
    assert not (batch / "runs.jsonl").exists()
    run_task(
        job, arms=core, run=lambda *_a: "", measure_fn=fail, stop=lambda _p: None, bridge=_bridge
    )
    saved = [
        json.loads(line) for line in (batch / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert {row["arm"] for row in saved} == {"cc_default", "cc_hearth3", "cc_hearth_added"}
    assert all(row["failure_cause"] == "invalid_exhausted" for row in saved)


def test_profile_directory_is_the_cache_key_not_the_display_name(tmp_path: Path) -> None:
    state = tmp_path / "Local State"
    state.write_text(
        json.dumps(
            {
                "profile": {
                    "info_cache": {
                        "Profile 1": {"name": "capbench"},
                        "Default": {"name": "Person"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    assert profile_directory(state) == "Profile 1"
    with pytest.raises(ValueError, match="capbench-gold"):
        profile_directory(state, "capbench-gold")


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    batch = tmp_path / "batch"
    (tmp_path / "snapshot").mkdir()
    (tmp_path / "snapshot/config.toml").write_text(SEARCH_CONFIG, encoding="utf-8")
    (tmp_path / "tasks").write_text('{"id":"R1-01","row":"R1","question":"q"}\n', encoding="utf-8")
    pin = {
        "codex_model": PINS.model,
        "codex_effort": PINS.effort,
        "image": PINS.image,
        "wigolo_image": PINS.wigolo_image,
        "playwright_image": PINS.playwright_image,
    }
    (tmp_path / "pin.json").write_text(json.dumps(pin), encoding="utf-8")
    rivals = {"tavily_image": PINS.tavily_image, "pagesift_image": PINS.pagesift_image}
    (tmp_path / "pin-rivals.json").write_text(json.dumps(rivals), encoding="utf-8")
    argv = ["runner", "--runtime", str(tmp_path)]
    for key in ("home", "tasks", "batch", "snapshot"):
        argv.extend([f"--{key}", str(tmp_path / key)])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(b3_runner, "require_effort", lambda *_: None)
    monkeypatch.setattr(b3_canary, "check", lambda *_: pytest.fail("unexpected Grok check"))

    @contextmanager
    def lease(runtime: Path, pins: dict[str, object], folder: Path) -> Iterator[tuple[str, str]]:
        assert runtime == tmp_path and pins == pin and folder == batch and batch.is_dir()
        yield PINS.network, "http://127.0.0.1:49123"

    def measure(
        arm: str, runtime: Path, home: Path, pins: Pins, *args: object
    ) -> dict[str, object]:
        argv = command(arm, runtime, home, pins, "q", tmp_path)
        assert pins.network == PINS.network
        if "hearth" in arm:
            config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
            assert config["search"]["searxng_url"] == "http://127.0.0.1:49123"
            assert config["search"]["min_interval_s"] == 21
            assert (tmp_path / "snapshot/config.toml").read_text(encoding="utf-8") == SEARCH_CONFIG
        if arm in {"cc_wigolo", "cc_playwright", "cc_tavily", "cc_pagesift"}:
            assert getattr(PINS, arm[3:] + "_image") in argv
        return {"valid": True}

    monkeypatch.setattr(containers, "pass_endpoints", lease)
    monkeypatch.setattr(
        b3_runner,
        "run_task",
        partial(
            run_task,
            run=lambda cmd, *_: "ready" if cmd == "exec" else "simulate_user: true\n",
            bridge=_bridge,
            stop=lambda _: None,
            measure_fn=measure,
        ),
    )
    return batch


def test_pass_leases_network_and_runs_non_grok_arms_when_canary_fails(
    bench: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bench.mkdir()
    monkeypatch.setattr(b3_canary, "check", lambda *_: {"clean": False, "counts": [1, 0, 0]})
    with pytest.raises(SystemExit) as exc:
        b3_runner.main()
    assert exc.value.code == 1
    errors = capsys.readouterr().err
    assert "Grok canary" in errors and "Waiting on a vendor" not in errors
    assert "R1-01 gk_default" in errors and "R1-01 gk_hearth" in errors
    assert [r["stage"] for r in read_jsonl(bench / b3_canary.LOG)] == ["before"]
    assert [r["arm"] for r in read_jsonl(bench / "runs.jsonl")] == [
        "cc_default",
        "cc_hearth3",
        "cc_hearth_added",
        "cc_hearth_public",
        "cc_wigolo",
        "cc_playwright",
        "cc_crawl4ai",
        "cx_default",
        "cx_hearth3",
        "cc_hearth_installed",
        "cc_tavily",
        "cc_pagesift",
    ]


def test_failed_preflight_names_only_missing_grok_runs(
    bench: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bench.mkdir()
    (bench / "runs.jsonl").write_text(
        '{"id":"R1-01","arm":"gk_default","pass":1,"valid":true}\n', encoding="utf-8"
    )
    monkeypatch.setattr(b3_canary, "check", lambda *_: {"clean": False, "counts": [None] * 3})
    sys.argv.extend(["--arms", "gk_default", "gk_hearth"])
    with pytest.raises(SystemExit) as caught:
        b3_runner.main()
    assert caught.value.code == 1
    errors = capsys.readouterr().err
    assert "R1-01 gk_hearth" in errors and "gk_default" not in errors


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        ('{"has_user_rules":false,"rules":[]}', 75),
        (InvalidRun("vendor", "client failed", cause="harness"), 1),
        ("{}", 1),
        ('{"has_user_rules":true,"rules":["x"]}', 1),
    ],
)
def test_only_vendor_canary_failures_allow_waiting(
    bench: Path, monkeypatch: pytest.MonkeyPatch, other: str | InvalidRun, expected: int
) -> None:
    sys.argv.extend(["--arms", "cc_default", "gk_default"])
    replies = iter([InvalidRun("vendor", "rate limit"), other, InvalidRun("login", "expired")])

    def ask(*_args: object) -> str:
        reply = next(replies)
        if isinstance(reply, InvalidRun):
            raise reply
        return reply

    monkeypatch.setattr(b3_canary, "check", lambda folder, _: check_canary(folder, ask))
    with pytest.raises(SystemExit) as caught:
        b3_runner.main()
    assert caught.value.code == expected
    assert [row["arm"] for row in read_jsonl(bench / "runs.jsonl")] == ["cc_default"]
    (check,) = read_jsonl(bench / b3_canary.LOG)
    assert check["failure_causes"][0] == "vendor"


def test_review_takes_precedence_over_vendor_wait_for_this_invocation(
    bench: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sys.argv.extend(["--arms", "cc_default", "cx_default"])
    resumed = False

    def measure(arm: str, *_args: object) -> dict[str, object]:
        if arm == "cc_default":
            raise InvalidRun("vendor", "rate limit")
        if not resumed:
            raise InvalidRun("client", "needs review", cause="unclassified")
        return {"valid": True}

    monkeypatch.setattr(b3_runner, "run_task", partial(b3_runner.run_task, measure_fn=measure))
    with pytest.raises(SystemExit) as caught:
        b3_runner.main()
    assert caught.value.code == 1
    assert "needs review" in capsys.readouterr().err
    resumed = True
    with pytest.raises(SystemExit) as retry:
        b3_runner.main()
    assert retry.value.code == 75


def test_selected_arms_skip_unneeded_checks_and_keep_schedule_order(
    bench: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        b3_runner, "require_effort", lambda *_: pytest.fail("unexpected Codex check")
    )
    sys.argv.extend(["--arms", "cc_playwright", "cc_hearth3", "cc_wigolo"])
    b3_runner.main()
    assert [r["arm"] for r in read_jsonl(bench / "runs.jsonl")] == [
        "cc_hearth3",
        "cc_wigolo",
        "cc_playwright",
    ]


def test_setup_error_is_private_and_does_not_stop_later_arms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b3_runner, "require_effort", lambda *_: None)
    task = BenchTask("W1-01", "W1", "q", 1, 1)
    job = Job(task, tmp_path, tmp_path / "home", PINS, tmp_path, tmp_path / "snap", 1)
    job.snapshot.mkdir()

    def fail(*args: str) -> str:
        raise ValueError("sensitive setup details")

    run_task(
        job, run=fail, stop=lambda _: None, bridge=_bridge, measure_fn=lambda *_: {"valid": True}
    )
    journal = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert [r["attempt"] for r in journal if r["arm"] == "cc_hearth3"] == [1, 2]
    assert "sensitive" not in str(journal)
    assert all(r["cause"] == "harness" for r in journal)
    saved = [row["arm"] for row in read_jsonl(tmp_path / "runs.jsonl")]
    assert {"cx_hearth3", "cc_pagesift"} <= set(saved)


def test_clean_pass_uses_lease_and_checks_grok_before_and_after(
    bench: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bench.mkdir()
    monkeypatch.setattr(b3_canary, "check", lambda *_: {"clean": True, "counts": [0, 0, 0]})
    b3_runner.main()
    assert [r["stage"] for r in read_jsonl(bench / b3_canary.LOG)] == ["before", "after"]
    assert [r["arm"] for r in read_jsonl(bench / "runs.jsonl")] == arms_for(
        BenchTask("R1-01", "R1", "q", 1, 1), 1
    )


def _job(tmp_path: Path, task: BenchTask) -> Job:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean", encoding="utf-8")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    batch = tmp_path / "batch"
    batch.mkdir()
    return Job(task, Path("/bench/runtime"), home, PINS, batch, snap, 1)


def test_vendor_limit_blocks_the_vendor_and_never_exhausts(tmp_path: Path) -> None:
    job = _job(tmp_path, BenchTask("R1-04", "R1", "q", 4, 4))
    calls: list[str] = []

    def measure(arm: str, *_args: object, **_kwargs: object) -> dict[str, object]:
        calls.append(arm)
        if arm.startswith("cc_"):
            raise InvalidRun("vendor", "claude rate limit", cause="vendor")
        return {"valid": True}

    for _ in range(3):
        state = run_task(
            job, run=lambda *_a: "", measure_fn=measure, stop=lambda _p: None, bridge=_bridge
        )
        assert state.blocked == {"cc"}
    saved = read_jsonl(job.batch / "runs.jsonl")
    assert {row["arm"] for row in saved} == {"gk_default", "gk_hearth", "cx_default", "cx_hearth3"}
    # One Claude call per invocation, then the vendor waits; nothing Claude is ever published.
    assert calls.count("cc_default") == 3
    assert not {a for a in calls if a.startswith("cc_")} - {"cc_default"}
    assert all(not row["arm"].startswith("cc_") for row in saved)


def test_a_finished_run_is_not_run_again(tmp_path: Path) -> None:
    job = _job(tmp_path, BenchTask("R1-99", "R1", "q", 1, 99))
    calls: list[str] = []

    def measure(arm: str, *_args: object, **_kwargs: object) -> dict[str, object]:
        calls.append(arm)
        return {"valid": True}

    for _ in range(2):
        state = run_task(
            job,
            arms=frozenset(CLAUDE_CORE),
            run=lambda *_a: "",
            measure_fn=measure,
            stop=lambda _p: None,
            bridge=_bridge,
        )
        assert not state.blocked
    assert calls == list(CLAUDE_CORE)
    assert len(read_jsonl(job.batch / "runs.jsonl")) == 3


def test_runner_exits_incomplete_after_two_invalid_attempts_and_resumes(
    bench: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sys.argv.extend(["--arms", "cc_default", "cc_hearth3"])
    original = b3_runner.run_task

    def measure(arm: str, *_args: object) -> dict[str, object]:
        if arm == "cc_default":
            raise InvalidRun("inventory", "missing tool")
        return {"valid": True}

    monkeypatch.setattr(b3_runner, "run_task", partial(original, measure_fn=measure))
    with pytest.raises(SystemExit) as exc:
        b3_runner.main()
    assert exc.value.code != 0
    assert [r["arm"] for r in read_jsonl(bench / "runs.jsonl")] == ["cc_hearth3"]
    assert len(read_jsonl(bench / "invalid-runs.jsonl")) == 2
    b3_runner.main()
    assert [r["arm"] for r in read_jsonl(bench / "runs.jsonl")] == ["cc_hearth3", "cc_default"]
    assert len(read_jsonl(bench / "invalid-runs.jsonl")) == 3


def test_weekly_limit_pauses_only_claude_and_reports_all_skipped_tasks(
    bench: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tasks = bench.parent / "tasks"
    tasks.write_text(
        "".join(
            json.dumps({"id": task, "row": "R8", "question": ""}) + "\n"
            for task in ("R8-01", "R8-02")
        ),
        encoding="utf-8",
    )
    sys.argv.extend(["--arms", "cc_default", "cc_hearth3", "cx_default"])

    def measure(arm: str, *_args: object) -> dict[str, object]:
        if arm.startswith("cc_"):
            event = {
                "type": "result",
                "is_error": True,
                "api_error_status": 429,
                "result": "You've hit your weekly limit",
            }
            client_failure("docker", [event], 1, False)
        return {"valid": True}

    monkeypatch.setattr(b3_runner, "run_task", partial(b3_runner.run_task, measure_fn=measure))
    with pytest.raises(SystemExit) as caught:
        b3_runner.main()
    assert caught.value.code == 75
    errors = capsys.readouterr().err
    for task in ("R8-01", "R8-02"):
        assert f"{task} cc_default" in errors and f"{task} cc_hearth3" in errors
    assert "cx_default" not in errors
    assert [r["arm"] for r in read_jsonl(bench / "runs.jsonl")] == ["cx_default"] * 2
    (attempt,) = read_jsonl(bench / "invalid-runs.jsonl")
    assert attempt["cause"] == "vendor"


def test_unclassified_attempts_never_become_exhausted_scores(
    bench: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.argv.extend(["--arms", "cc_default"])

    def measure(*_args: object) -> dict[str, object]:
        return {
            "valid": True,
            "call_failed": True,
            "failure_tag": "unclassified",
            "failure_cause": "arm",
        }

    monkeypatch.setattr(b3_runner, "run_task", partial(b3_runner.run_task, measure_fn=measure))
    for _ in range(4):
        with pytest.raises(SystemExit) as caught:
            b3_runner.main()
        assert caught.value.code != 0
    assert not (bench / "runs.jsonl").exists()
    assert {row["cause"] for row in read_jsonl(bench / "invalid-runs.jsonl")} == {"unclassified"}


def test_resume_refuses_to_count_an_old_unclassified_score_as_done(
    bench: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sys.argv.extend(["--arms", "cc_default"])
    bench.mkdir()
    bad = {
        "id": "R1-01",
        "arm": "cc_default",
        "pass": 1,
        "valid": True,
        "call_failed": True,
        "failure_tag": "unclassified",
        "failure_cause": "arm",
    }
    saved = bench / "runs.jsonl"
    saved.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        b3_runner.main()
    assert caught.value.code != 0
    assert "R1-01 cc_default" in capsys.readouterr().err
    assert read_jsonl(saved) == [bad]


def test_requeue_only_quarantines_rejected_runs_and_keeps_prior_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = tmp_path / "runs.jsonl"
    quarantine = tmp_path / "runs.quarantined.jsonl"
    prior = {"id": "R1-00", "quarantine_reason": "invalid run"}
    good = {"id": "R1-01", "arm": "cc_default", "pass": 1, "valid": True}
    unknown = good | {"pass": 2, "call_failed": True, "failure_tag": "unclassified"}
    bad = good | {"arm": "cc_hearth3", "valid": False}
    write_jsonl(saved, [good, unknown, bad])
    write_jsonl(quarantine, [prior])
    monkeypatch.setattr(sys, "argv", ["runner", "--batch", str(tmp_path), "--requeue-unclassified"])
    for count in (2, 0):
        b3_runner.main()
        assert str(count) in capsys.readouterr().out
        assert read_jsonl(saved) == [good]
        assert read_jsonl(quarantine) == [
            prior,
            unknown | {"quarantine_reason": "unclassified client failure"},
            bad | {"quarantine_reason": "invalid run"},
        ]


@posix_modes
def test_review_transcripts_survive_retries_separately_from_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = BenchTask("R1-01", "R1", "", 1, 1)
    job = _job(tmp_path, task)
    session = Session(tmp_path, tmp_path, job.home, {})
    monkeypatch.setattr(runtime, "session", lambda _: nullcontext(session))
    init = {
        "type": "system",
        "subtype": "init",
        "permissionMode": "auto",
        "model": SONNET,
        "cwd": "/work",
        "tools": [],
        "skills": [],
        "mcp_servers": [],
        "plugins": [],
        "agents": [],
    }
    for attempt in (1, 2):
        events = [init, {"type": "error", "message": f"diagnostic-{attempt}"}]
        raw = "".join(json.dumps(event) + "\n" for event in events)
        monkeypatch.setattr(runtime, "invoke", lambda *_, text=raw, **kw: (text, "", 1.0, False, 1))
        run_task(job, arms=frozenset({"cc_default"}), run=lambda *_: "")
    rows = read_jsonl(job.batch / "invalid-runs.jsonl")
    assert [row["cause"] for row in rows] == ["unclassified", "unclassified"]
    assert "diagnostic" not in json.dumps(rows)
    transcripts = job.batch / "transcripts"
    assert not (transcripts / "R1-01-cc_default.jsonl").exists()
    for attempt, row in enumerate(rows, 1):
        path = transcripts / "invalid" / f"R1-01-cc_default-pass1-a{attempt}.jsonl"
        assert row["transcript_path"] == str(path)
        assert row["attempt"] == attempt
        assert path.stat().st_mode & 0o777 == 0o600
        assert read_jsonl(path)[-1]["message"] == f"diagnostic-{attempt}"


def test_first_pass_invalid_attempts_do_not_exhaust_the_repeat(tmp_path: Path) -> None:
    task = BenchTask("R1-01", "R1", "", 1, 1)
    job = _job(tmp_path, task)

    def fail(*_args: object) -> dict[str, object]:
        raise InvalidRun("inventory", "missing tool")

    arms = frozenset({"cc_default"})
    for number in (1, 2):
        run_task(
            Job(task, job.runtime, job.home, job.pins, job.batch, job.snapshot, number),
            arms=arms,
            measure_fn=fail,
            run=lambda *_: "",
        )
    assert [r["attempt"] for r in read_jsonl(job.batch / "invalid-runs.jsonl")] == [1, 2, 1, 2]
    assert not (job.batch / "runs.jsonl").exists()


def test_repeat_cannot_overwrite_first_pass_evidence(tmp_path: Path) -> None:
    task = BenchTask("R1-01", "R1", "", 1, 1)
    job = _job(tmp_path, task)

    def store(
        _arm: str,
        _runtime: Path,
        _home: Path,
        _pins: Pins,
        _prompt: str,
        paths: TranscriptPaths,
        _shared: object,
    ) -> dict[str, object]:
        path = paths.scored
        path.parent.mkdir(exist_ok=True)
        path.write_text(str(number), encoding="utf-8")
        return {"valid": True, "transcript_path": str(path)}

    for number in (1, 2):
        run_task(
            Job(task, job.runtime, job.home, job.pins, job.batch, job.snapshot, number),
            arms=frozenset({"cc_default"}),
            measure_fn=store,
            run=lambda *_: "",
        )
    runs = read_jsonl(job.batch / "runs.jsonl")
    assert [Path(row["transcript_path"]).read_text(encoding="utf-8") for row in runs] == ["1", "2"]
