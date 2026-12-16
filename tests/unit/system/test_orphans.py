import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import psutil
import pytest

from hearth.system import orphans
from hearth.system.orphans import spawn_orphan
from hearth.system.processes import is_mine, is_running, orphaned

slow = pytest.mark.slow


def _until(condition, seconds: float = 10) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def _place(directory: Path, log: Path) -> dict[str, Any]:
    return {"cwd": directory, "env": dict(os.environ), "log": log}


@slow
def test_the_process_is_below_no_one_and_writes_to_its_log(tmp_path: Path) -> None:
    log = tmp_path / "log with a space.txt"
    script = "import sys, time; print(sys.argv[1:], flush=True); time.sleep(60)"
    argument = 'quotes " and \\ and ünicode'
    started = spawn_orphan(
        [sys.executable, "-X", "utf8", "-c", script, argument],
        cwd=tmp_path,
        env=dict(os.environ),
        log=log,
    )
    try:
        assert started.poll() is None
        process = psutil.Process(started.pid)
        assert _until(lambda: orphaned(process))
        assert started.pid not in {p.pid for p in psutil.Process().children(recursive=True)}
        assert is_mine(process)
        assert _until(lambda: bool(log.read_bytes()))
        assert repr([argument]) in log.read_text(encoding="utf-8")
    finally:
        started.kill()
        started.wait(10)
    assert started.poll() == 1
    assert _until(lambda: not is_running(started.pid))


def test_a_process_that_ends_while_it_is_asked_has_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    started = orphans.Orphan(os.getpid())

    def gone(self: psutil.Process) -> str:
        raise psutil.NoSuchProcess(self.pid)

    monkeypatch.setattr(psutil.Process, "status", gone)
    assert started.poll() == 1


@slow
def test_an_immediate_exit_is_reported(tmp_path: Path) -> None:
    log = tmp_path / "log"
    started = spawn_orphan(
        [sys.executable, "-c", "raise SystemExit('broken')"],
        cwd=tmp_path,
        env=dict(os.environ),
        log=log,
    )
    assert _until(lambda: started.poll() is not None)
    started.terminate()  # harmless once it is gone
    assert "broken" in log.read_text(encoding="utf-8")


@slow
def test_a_command_that_cannot_start_raises(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="background process"):
        spawn_orphan(
            [str(tmp_path / "missing")], cwd=tmp_path, env=dict(os.environ), log=tmp_path / "log"
        )


@slow
def test_a_start_that_takes_too_long_is_an_os_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(orphans, "_HELPER_S", 0.001)
    with pytest.raises(OSError, match="background process"):
        spawn_orphan([sys.executable], cwd=tmp_path, env=dict(os.environ), log=tmp_path / "log")


@pytest.mark.parametrize(
    ("parent", "expected"), [("init", True), ("systemd", True), ("python3", False)]
)
def test_a_desktop_session_adopts_what_lost_its_parent(
    parent: str, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On a Linux desktop it is the person's own systemd, not process 1, that does.
    monkeypatch.setattr(sys, "platform", "linux")
    number = 1 if parent == "init" else 2042
    process = Mock(ppid=lambda: number)
    monkeypatch.setattr(psutil, "Process", lambda _pid: SimpleNamespace(name=lambda: parent))
    assert orphaned(process) is expected
