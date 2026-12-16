import json
import logging
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest
from evals.capability import isolation
from evals.capability.invalid import InvalidRun
from evals.capability.login import LOGIN_FOLDER

from tests.support.platform import fcntl, needs_fcntl, posix_modes

NOW = 1_800_000_000


def login(token, seconds):
    return json.dumps(
        {"claudeAiOauth": {"accessToken": token, "expiresAt": (NOW + seconds) * 1000}}
    ).encode()


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(isolation, "OWNER", tmp_path)
    return tmp_path / LOGIN_FOLDER


def subscribe(read, run):
    return isolation.subscription(read_keychain=read, clock=lambda: NOW, run=run)


def unexpected(*args, **kwargs):
    pytest.fail("unexpected login I/O")


def test_valid_for_an_hour_skips_refresh(state):
    read = Mock(return_value=login("current", 3600))
    assert subscribe(read, unexpected) == "current"
    read.assert_called_once_with()
    assert not state.exists()


def test_env_token_skips_keychain_and_refresh(state, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "override")
    assert subscribe(unexpected, unexpected) == "override"
    assert not state.exists()


@posix_modes
@pytest.mark.parametrize("seconds", [300, 900])
def test_expiring_login_refreshes_once(state, caplog, monkeypatch, seconds):
    monkeypatch.setenv("USER", "owner")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-for-the-refresh")
    state.mkdir()
    state.chmod(0o755)
    stale = login("old-value", seconds)
    read = Mock(side_effect=[stale, stale, login("new-value", 8 * 3600)])
    directories = []

    def run(argv, *, cwd, env, stdout, stderr, timeout, **kwargs):
        assert list(argv) == [str(isolation.CLAUDE), "-p", "Reply with the single word OK."]
        # The CLI looks up its keychain login by user name.
        assert env["USER"] == "owner" and "ANTHROPIC_API_KEY" not in env
        assert stdout == stderr == subprocess.DEVNULL
        assert timeout == 120
        directory = Path(cwd)
        assert list(directory.iterdir()) == []
        directories.append(directory)
        return subprocess.CompletedProcess(argv, 0)

    with caplog.at_level(logging.INFO):
        assert subscribe(read, run) == "new-value"
    assert len(directories) == 1 and not directories[0].exists()
    assert caplog.messages == ["Claude subscription login refresh succeeded"]
    (lock,) = state.iterdir()
    assert lock.read_bytes() == b""
    assert (state.stat().st_mode | lock.stat().st_mode) & 0o077 == 0


@pytest.mark.parametrize("after", [login("expired-value", -1), None], ids=["expired", "missing"])
def test_expired_or_missing_after_refresh_pauses(state, caplog, after):
    expired = login("expired-value", -1)
    read = Mock(side_effect=[expired, expired, after])
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    with caplog.at_level(logging.INFO), pytest.raises(InvalidRun) as caught:
        subscribe(read, run)
    assert (caught.value.step, str(caught.value)) == ("login", "Claude subscription login expired")
    run.assert_called_once()
    assert caplog.messages == ["Claude subscription login refresh failed"]


@pytest.mark.parametrize("failure", ["timeout", "nonzero"])
def test_cli_failure_pauses_without_secret(state, caplog, failure):
    read = Mock(return_value=login("private-value", 300))
    run = Mock(return_value=subprocess.CompletedProcess([], 1, stderr=b"private-value"))
    if failure == "timeout":
        run.side_effect = subprocess.TimeoutExpired(["private-value"], 120)
    with caplog.at_level(logging.INFO), pytest.raises(InvalidRun) as caught:
        subscribe(read, run)
    assert (caught.value.step, str(caught.value)) == ("login", "Claude subscription login expired")
    run.assert_called_once()
    assert caplog.messages == ["Claude subscription login refresh failed"]


@needs_fcntl
def test_two_callers_share_one_refresh(state):
    first_reads = threading.Barrier(2)
    caller = threading.local()
    current = login("old-value", 300)

    def read():
        snapshot = current
        if not getattr(caller, "started", False):
            caller.started = True
            first_reads.wait(timeout=5)
        return snapshot

    def refresh(argv, **kwargs):
        nonlocal current
        (lock,) = state.iterdir()
        with lock.open(encoding="utf-8") as file, pytest.raises(BlockingIOError):
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        current = login("new-value", 3600)
        return subprocess.CompletedProcess(argv, 0)

    run = Mock(side_effect=refresh)
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(subscribe, read, run) for _ in range(2)]
        assert [call.result(timeout=10) for call in calls] == ["new-value", "new-value"]
    run.assert_called_once()
