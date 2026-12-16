"""Shared runner state, with fixture homes, fake agents and real OS locks."""

import json
import os
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from evals.capability import b3_locks, b3_runner, isolation
from evals.capability.b3_home import SEARCH_CONFIG, native_socket
from evals.capability.b3_plan import BenchTask
from evals.capability.b3_runner import Job, run_arm, run_task
from evals.capability.commands import B3_ARMS, Pins
from evals.capability.invalid import InvalidRun, StopPass
from evals.capability.mcp_bridge import Endpoint, StdioSpec

from hearth.config.daemon_paths import paths
from tests.support.platform import needs_fcntl, needs_symlinks, unix_sockets

CHROME = {"cc_hearth3", "cc_hearth_added", "cx_hearth3", "gk_hearth", "cc_playwright_ext"}


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Job:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CAPBENCH_CHROME_LOCK", str(tmp_path / "chrome.lock"))
    monkeypatch.setenv("CAPBENCH_PACING_DIR", str(tmp_path / "pace"))
    monkeypatch.delenv("CAPBENCH_CHROME_HOME", raising=False)
    monkeypatch.setattr(b3_runner, "require_effort", lambda *_: None)
    snap = tmp_path / "snapshot"
    snap.mkdir()
    (snap / "config.toml").write_text(SEARCH_CONFIG, encoding="utf-8")
    state = tmp_path / "Local State"
    state.write_text(
        json.dumps({"profile": {"info_cache": {"Default": {"name": "capbench"}}}}), encoding="utf-8"
    )
    token = tmp_path / "token"
    token.write_text("fixture", encoding="utf-8")
    monkeypatch.setenv("CAPBENCH_PLAYWRIGHT_EXTENSION_TOKEN_FILE", str(token))
    key = tmp_path / "tavily.key"
    key.write_text("tvly-fixture-not-a-key\n", encoding="utf-8")
    monkeypatch.setenv("CAPBENCH_TAVILY_KEY_FILE", str(key))
    pins = Pins("model", "low", "sha256:" + "ab" * 32, network="capbench-shell-" + "cd" * 16)
    task = BenchTask("R1-01", "R1", "Read https://One.example/this", 1, 1)
    return Job(task, tmp_path, tmp_path / "home", pins, tmp_path / "batch", snap, 1, state)


def _docker(*args: str) -> str:
    return "ready" if args[0] == "exec" else "simulate_user: true\n"


def _locked(path: Path) -> bool:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """import fcntl, sys
with open(sys.argv[1], 'a') as f:
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(75)
""",
            str(path),
        ],
        timeout=5,
        check=False,
    )
    assert result.returncode in {0, 75}
    return result.returncode == 75


@needs_fcntl
@pytest.mark.parametrize("arm", B3_ARMS)
def test_only_real_chrome_arms_hold_lock_from_setup_through_teardown(job: Job, arm: str) -> None:
    lock = job.runtime / "chrome.lock"
    checks: list[bool] = []

    @contextmanager
    def bridge(spec: StdioSpec) -> Iterator[Endpoint]:
        checks.append(_locked(lock))
        yield Endpoint(9, "http://127.0.0.1:9/mcp", "http://capbench-mcp:9/mcp")
        checks.append(_locked(lock))

    def measure(*_args: object) -> dict[str, object]:
        checks.append(_locked(lock))
        return {"valid": True}

    result = run_arm(
        job,
        arm,
        run=_docker,
        measure_fn=measure,
        stop=lambda _: checks.append(_locked(lock)),
        bridge=bridge,
    )
    assert result == {"valid": True}
    assert checks and all(held == (arm in CHROME) for held in checks)
    assert not _locked(lock)


@needs_fcntl
def test_retry_and_another_batch_observe_the_same_host_cooldown(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Mock()
    clock.time.return_value = 100
    monkeypatch.setattr(b3_locks, "time", clock)
    attempts = 0

    def measure(*_args: object) -> dict[str, object]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            (stamp,) = (job.runtime / "pace").iterdir()
            assert _locked(stamp)
            clock.time.return_value = 170
            raise InvalidRun("setup", "fixture")
        clock.time.return_value = 240
        return {"valid": True}

    run_task(job, arms=frozenset({"cc_default"}), measure_fn=measure)
    assert attempts == 2
    clock.sleep.assert_called_once_with(21)
    clock.sleep.reset_mock()
    clock.time.return_value = 245
    # A title-only task in another row still has a target URL in the task file.
    second = replace(job, batch=job.runtime / "other", home=job.runtime / "other-home")
    for url in ("https://two.example/", "https://www.one.example.:443/elsewhere"):
        task = BenchTask("T1-01", "T1", "Find the title", 1, 1, url)
        run_arm(replace(second, task=task), "cc_default", measure_fn=lambda *_: {})
    clock.sleep.assert_called_once_with(16)


@unix_sockets
def test_registered_native_socket_reaches_only_the_current_connected_home(
    job: Job,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(isolation, "BENCH", job.runtime)
    registered = job.runtime / "registered"
    registered.mkdir()
    monkeypatch.setenv("CAPBENCH_CHROME_HOME", str(registered))
    layout = paths().model_copy(update={"home": registered})
    local = layout.model_copy(update={"home": job.home})
    other = layout.model_copy(update={"home": job.runtime / "other"})
    assert len({layout.socket, local.socket, other.socket}) == 3
    assert len({layout.install_socket, local.install_socket, other.install_socket}) == 3
    stops: list[Path] = []

    def measure(*_args: object) -> dict[str, object]:
        local.socket.parent.mkdir(parents=True, exist_ok=True)
        with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
            server.settimeout(2)
            server.bind(str(local.socket))
            server.listen()
            assert layout.socket.is_socket()
            client.connect(str(layout.socket))
            peer, _ = server.accept()
            peer.close()
        return {"valid": True}

    assert run_arm(job, "gk_hearth", measure_fn=measure, stop=stops.append) == {"valid": True}
    assert stops == [job.home, job.home]
    assert not os.path.lexists(layout.socket)
    assert not other.socket.exists()


@needs_fcntl
@needs_symlinks
def test_registered_socket_in_use_stops_the_pass_without_overwriting_it(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(isolation, "BENCH", job.runtime)
    registered = job.runtime / "registered"
    monkeypatch.setenv("CAPBENCH_CHROME_HOME", str(registered))
    alias = paths().model_copy(update={"home": registered}).socket
    alias.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    alias.symlink_to("existing")
    with pytest.raises(StopPass, match="already in use"):
        run_arm(job, "gk_hearth", measure_fn=lambda *_: pytest.fail("started"), stop=lambda _: None)
    assert alias.readlink() == Path("existing")
    assert not _locked(job.runtime / "chrome.lock")


@pytest.mark.parametrize("arm", ["cc_hearth_public", "cc_hearth_installed", "gk_hearth"])
def test_never_restore_over_the_registered_home(
    job: Job, monkeypatch: pytest.MonkeyPatch, arm: str
) -> None:
    monkeypatch.setattr(isolation, "BENCH", job.runtime)
    monkeypatch.setenv("CAPBENCH_CHROME_HOME", str(job.home))
    job.home.mkdir()
    launcher = job.home / "launcher"
    launcher.touch()
    stops: list[Path] = []
    with pytest.raises(StopPass, match="registered Chrome home"):
        run_arm(
            job,
            arm,
            measure_fn=lambda *_: pytest.fail("started"),
            run=_docker,
            stop=stops.append,
            bridge=lambda _: pytest.fail("connected"),
        )
    assert launcher.exists() and not stops


@needs_symlinks
def test_next_runner_recovers_only_a_dead_runners_dangling_socket(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(isolation, "BENCH", job.runtime)
    registered = job.runtime / "registered"
    registered.mkdir()
    monkeypatch.setenv("CAPBENCH_CHROME_HOME", str(registered))
    alias = paths().model_copy(update={"home": registered}).socket
    child = """
import os, sys
from pathlib import Path
from evals.capability import isolation
from evals.capability.b3_home import native_socket
from hearth.config import daemon_paths
isolation.BENCH = Path(sys.argv[1])
daemon_paths.SHORT_ROOT = Path(os.environ["HEARTH_HOME"])
with native_socket(isolation.BENCH / "old"):
    os._exit(0)
"""
    subprocess.run([sys.executable, "-c", child, str(job.runtime)], timeout=15, check=True)
    assert alias.is_symlink() and not alias.exists()
    with native_socket(job.home):
        assert alias.readlink() == paths().model_copy(update={"home": job.home}).socket
    assert not os.path.lexists(alias)
