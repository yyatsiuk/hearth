"""Review fixes: clean home, inventory, dry-run, effort, and the Grok tool cap."""

import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from evals.capability.b3_analyze import split_crawl4ai
from evals.capability.b3_codex import require_effort
from evals.capability.b3_home import restore_clean, snapshot_clean
from evals.capability.b3_inventory import require_connected
from evals.capability.b3_invoke import invoke_capped
from evals.capability.b3_plan import BenchTask, arms_for
from evals.capability.b3_probe import probe_commands
from evals.capability.b3_runner import Job, dry_run, run_task
from evals.capability.b3_services import Service, arm_services
from evals.capability.commands import B3_ARMS, Pins
from evals.capability.containers import PROXY
from evals.capability.invalid import InvalidRun
from evals.capability.isolation import Session
from evals.capability.mcp_bridge import Endpoint
from evals.capability.playwright_arm import profile_directory

PINS = Pins(
    "example-model",
    "low",
    "sha256:" + "ab" * 32,
    network="capbench-shell-" + "cd" * 16,
    mcp_token="secret-token-value",
    wigolo_image="sha256:" + "ef" * 32,
    playwright_image="sha256:" + "12" * 32,
)


def test_restore_removes_a_cache_written_between_hearth_runs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    (home / "cache.db").write_text("run-1")
    restore_clean(home, snap, lambda path: None)
    assert not (home / "cache.db").exists()
    assert (home / "config.toml").read_text() == "clean"
    (home / "cache.db").write_text("run-2")
    restore_clean(home, snap, lambda path: None)
    assert not (home / "cache.db").exists()


def test_w_draw_alternates_which_browser_arm_goes_first() -> None:
    even = arms_for(BenchTask("W1-02", "W1", "q", 2, 1), 1)
    odd = arms_for(BenchTask("W1-01", "W1", "q", 1, 1), 1)
    assert even.index("cc_hearth3") < even.index("cc_playwright_ext")
    assert odd.index("cc_playwright_ext") < odd.index("cc_hearth3")
    late = arms_for(BenchTask("R1-99", "R1", "q", 9, 99), 1)
    assert late == ["cc_default", "cc_hearth3"]


def test_missing_mcp_server_is_a_harness_invalid_run() -> None:
    with pytest.raises(InvalidRun, match="not connected") as raised:
        require_connected("cc_hearth3", {"catalog": {"servers": []}})
    assert raised.value.cause == "harness"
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


def test_hearth_service_restores_the_home_and_starts_the_relay(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    (home / "cache.db").write_text("stale")
    stopped: list[Path] = []
    calls: list[tuple[str, ...]] = []

    with arm_services(
        Service("cc_hearth3", PINS, Path("/bench/runtime"), home, tmp_path / "work", snap),
        run=lambda *args: calls.append(args) or "",
        bridge=_bridge,
        stop=stopped.append,
    ) as ready:
        assert ready.pins.mcp_url == "http://capbench-mcp:9/mcp"
        assert not (home / "cache.db").exists()
    assert stopped == [home]
    assert any(args[0] == "rm" for args in calls)


def test_probe_sends_container_browsers_through_the_egress_proxy(tmp_path: Path) -> None:
    env = tmp_path / "crawl4ai.env"
    env.write_text("CRAWL4AI_API_TOKEN=not-in-argv\n")
    commands = probe_commands("sha256:" + "ab" * 32, "capbench-shell-" + "cd" * 16, str(env))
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
        "time.sleep(30)\n"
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
def _bridge(_spec: object):
    yield Endpoint(9, "http://127.0.0.1:9/mcp", "http://capbench-mcp:9/mcp")


def test_invalid_run_is_journaled_and_a_third_failure_is_exhausted(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text("clean")
    snap = tmp_path / "snap"
    snapshot_clean(home, snap)
    batch = tmp_path / "batch"
    batch.mkdir()
    task = BenchTask("R1-99", "R1", "q", 1, 99)

    def fail(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise InvalidRun("inventory", "required MCP server was not connected", cause="harness")

    job = Job(task, Path("/bench/runtime"), home, PINS, batch, snap, 1)
    run_task(job, run=lambda *_args: "", measure_fn=fail, stop=lambda _path: None, bridge=_bridge)
    journal = (batch / "invalid-runs.jsonl").read_text()
    assert journal.count("inventory") == 4
    assert not (batch / "runs.jsonl").exists()
    run_task(job, run=lambda *_args: "", measure_fn=fail, stop=lambda _path: None, bridge=_bridge)
    saved = [json.loads(line) for line in (batch / "runs.jsonl").read_text().splitlines()]
    assert {row["arm"] for row in saved} == {"cc_default", "cc_hearth3"}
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
        )
    )
    assert profile_directory(state) == "Profile 1"
    with pytest.raises(ValueError, match="capbench-gold"):
        profile_directory(state, "capbench-gold")
