"""Finding this user's processes by program name and arguments."""

import os
import subprocess
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import psutil
import pytest

from hearth.system import processes
from hearth.system.spawn import python_environment, python_executable
from tests.support.platform import posix_only, posix_processes


@pytest.fixture
def mark() -> str:
    return f"Mark-{uuid4().hex}"  # Parallel workers run these tests side by side.


@pytest.fixture
def sleeper(tmp_path: Path, mark: str):
    # The interpreter itself: python.exe of a Windows environment starts it as a second process.
    sleep = [python_executable(), "-c", "import time; time.sleep(30)"]
    child = subprocess.Popen(
        [*sleep, f"--user-data-dir={tmp_path}/{mark}"],
        env={**os.environ, **python_environment()},
    )
    try:
        yield child
    finally:
        child.kill()
        child.wait(10)


def test_a_scan_reads_arguments_only_of_programs_with_a_listed_name(sleeper, mark) -> None:
    own = processes.plain_name(psutil.Process(sleeper.pid).name())
    assert [p.pid for p in processes._scan(f"--user-data-dir=.*{mark}", {own})] == [sleeper.pid]
    assert processes._scan(f"--user-data-dir=.*{mark}", {"no-such-program"}) == []


def test_windows_matches_arguments_in_any_letter_case(monkeypatch, sleeper, mark) -> None:
    monkeypatch.setattr(processes.sys, "platform", "win32")
    own = processes.plain_name(psutil.Process(sleeper.pid).name())
    found = processes.matching(f"--USER-DATA-DIR=.*{mark.lower()}", {own})
    assert [p.pid for p in found] == [sleeper.pid]


def test_a_process_that_refuses_the_question_is_skipped(monkeypatch, sleeper) -> None:
    def refuse(self: psutil.Process) -> list[str]:
        raise psutil.AccessDenied(self.pid)

    monkeypatch.setattr(psutil.Process, "cmdline", refuse)
    assert processes._scan("--user-data-dir", None) == []


@posix_only  # Windows reads arguments by program name: the first two tests.
def test_macos_and_linux_find_by_arguments_alone(sleeper, mark) -> None:
    found = processes.matching(f"--user-data-dir=.*{mark}", {"no-such-program"})
    assert [p.pid for p in found] == [sleeper.pid]


@posix_processes
@pytest.mark.parametrize(
    "failure",
    [subprocess.TimeoutExpired("pgrep", 5), FileNotFoundError("/usr/bin/pgrep")],
    ids=["hangs", "not-installed"],
)
def test_without_an_answer_from_pgrep_the_scan_finds_them(
    monkeypatch, sleeper, mark, failure
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise failure

    monkeypatch.setattr(processes.subprocess, "run", fail)
    found = processes.matching(f"--user-data-dir=.*{mark}", {"no-such-program"})
    assert [p.pid for p in found] == [sleeper.pid]


@pytest.mark.parametrize("gone", [True, False])
@pytest.mark.parametrize(
    "refusal",
    [psutil.AccessDenied(1), SystemError("returned a result with an exception set")],
    ids=["refused", "psutil-bug"],
)
def test_macos_hides_the_arguments_of_a_process_that_is_exiting(monkeypatch, refusal, gone) -> None:
    # psutil 7.2 raised SystemError here once, while a test closed its Chrome (2026-12-16).
    process = Mock(pid=1)
    process.cmdline.side_effect = refusal
    process.is_running.side_effect = [True, not gone, not gone]
    process.status.return_value = psutil.STATUS_RUNNING
    monkeypatch.setattr(processes.sys, "platform", "darwin")
    with pytest.raises(psutil.NoSuchProcess if gone else psutil.AccessDenied):
        processes.arguments(process)
