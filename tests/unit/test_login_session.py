"""Deciding that a daemon outlived its login session, and who may replace it."""

import os
import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from hearth.daemon import lifecycle, login_session
from hearth.daemon.stopping import Presented, stop_reason
from hearth.system import processes
from hearth.system.spawn import python_environment, python_executable
from hearth.tools.requests import Health

# The shape scutil prints for `show State:/Users/ConsoleUser`, names left out.
LIVE = b"""<dictionary> {
  GID : 20
  SessionInfo : <array> {
    0 : <dictionary> {
      kCGSSessionAuditIDKey : 201641
      kCGSSessionOnConsoleKey : TRUE
      kCGSSessionUserIDKey : 501
      kSCSecuritySessionID : 201641
    }
  }
  UID : 501
}
"""
# What scutil prints from a process without a bootstrap port (2026-12-08 reproduction).
UNREACHABLE = b"  (ipc/send) invalid destination port\n"


def test_a_process_outlived_its_session_only_when_the_listing_says_so() -> None:
    assert login_session.outlived(201641, LIVE) is False
    # loginwindow gives every login a new audit session: the old daemon's id is gone.
    assert login_session.outlived(201007, LIVE)
    assert login_session.outlived(201641, UNREACHABLE)
    assert login_session.outlived(None, UNREACHABLE)
    # Nobody at the screen, or an unreadable own id: no evidence either way.
    assert login_session.outlived(201007, b"  No such key\n") is None
    assert login_session.outlived(None, LIVE) is None
    assert login_session.outlived(201007, b"") is None


def test_this_test_process_reads_its_own_audit_session() -> None:
    session = login_session.audit_session()
    assert (session is not None) == (sys.platform == "darwin")


async def test_daemon_asks_again_only_after_its_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(login_session.time, "monotonic", lambda: now[0])
    check = AsyncMock(side_effect=[False, True, None])
    watch = login_session.SessionWatch(check, interval_s=2.0)
    assert not await watch.ended()
    now[0] += 1.9
    assert not await watch.ended()
    now[0] += 0.2
    assert await watch.ended()
    now[0] += 2.0
    # The daemon reports an ended session only when the check could tell.
    assert not await watch.ended()
    assert check.await_count == 3


DAEMON = Presented("build", "hash", "identity")


@pytest.mark.parametrize(
    ("requester", "expected"),
    [
        (DAEMON, "its login session ended"),
        (Presented("build", "other", "identity"), "its login session ended"),
        # Older code never checked its own session; it gets the usual answer.
        (Presented("old", "hash", "identity"), None),
        (None, None),
    ],
)
def test_daemon_stops_for_its_ended_session_only_for_a_current_client(
    requester: Presented | None, expected: str | None
) -> None:
    reason = stop_reason(
        intent="replace",
        requester=requester,
        daemon=DAEMON,
        installed_build="build",
        policy_error=None,
        login_session_ended=True,
    )
    assert reason == expected


HEALTH = Health(version="v", build_id="build", pid=1)


def test_outlived_daemon_is_replaced_even_when_everything_else_matches() -> None:
    action = lifecycle.lifecycle_action(True, HEALTH, "build", "v", (), "")
    assert action == "connect"
    outlived = lifecycle.lifecycle_action(True, HEALTH, "build", "v", (), "", True)
    assert outlived == "replace"


@pytest.mark.parametrize(
    ("daemon_ended", "client_ended", "expected"),
    [(True, False, True), (True, True, False), (True, None, False), (False, False, False)],
)
async def test_only_a_client_in_a_live_session_replaces_the_daemon(
    monkeypatch: pytest.MonkeyPatch, daemon_ended: bool, client_ended: bool | None, expected: bool
) -> None:
    # A replacement inherits its starter's session: one started from an ended session could
    # not reach Chrome either, and would take the daemon from every live client.
    monkeypatch.setattr(lifecycle.login_session, "ended", AsyncMock(return_value=client_ended))
    lifecycle._daemon_session_ended.set(daemon_ended)
    assert await lifecycle._outlived(HEALTH) is expected
    assert not await lifecycle._outlived(None)


def test_processes_are_found_when_pgrep_cannot_list_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Without its login session pgrep fails ("sysmond service not found", status 3), and the
    # daemon could not confirm its browsers stopped, so its replacement failed.
    home = tmp_path / "home"
    child = subprocess.Popen(
        [python_executable(), "-c", "import time; time.sleep(30)", "--home", str(home)],
        env={**os.environ, **python_environment()},
    )
    real_run = subprocess.run

    def no_sysmond(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[0] == "/usr/bin/pgrep":
            return subprocess.CompletedProcess(args, 3, b"", b"sysmond service not found")
        return real_run(args, **kwargs)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(processes.subprocess, "run", no_sysmond)
    try:
        pattern = f"--home {re.escape(str(home))}$"
        names = {processes.plain_name(python_executable())}  # Windows reads only these programs
        assert [p.pid for p in processes.matching(pattern, names)] == [child.pid]
        if sys.platform != "win32":  # without pgrep, Windows always reads the list itself
            assert processes._pgrep(pattern) is None
    finally:
        child.kill()
        child.wait(10)
