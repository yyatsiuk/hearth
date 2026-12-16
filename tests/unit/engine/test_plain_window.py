"""The unlock window's waiting rule and its look at the profile, without a browser."""

import sqlite3
from pathlib import Path
from typing import cast

import pytest

from hearth.unlock import plain_window
from hearth.unlock.plain_window import PlainWindow, check_cookie_on_disk


class Process:
    def __init__(self) -> None:
        self.pid = 4242
        self.returncode: int | None = None


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    ticking = Clock()

    async def sleep(seconds: float) -> None:
        ticking.now += seconds

    monkeypatch.setattr("hearth.unlock.plain_window.asyncio.sleep", sleep)
    return ticking


def window(process: Process, counts: list[int | None], passed_at: int | None = None) -> PlainWindow:
    polls = iter(counts)
    looks = {"n": 0}

    def windows(pid: int) -> int | None:
        assert pid == process.pid
        return next(polls, counts[-1])

    def passed(profile: Path) -> bool:
        looks["n"] += 1
        return passed_at is not None and looks["n"] > passed_at

    return PlainWindow(
        cast("plain_window.asyncio.subprocess.Process", process),
        Path("/nonexistent/profile"),
        Path("/nonexistent/chrome"),
        windows=windows,
        passed=passed,
    )


async def test_a_clearance_cookie_on_disk_ends_the_wait(clock: Clock) -> None:
    assert await window(Process(), [1], passed_at=3).wait_done(60, clock) == "passed"
    assert clock.now == 3


async def test_a_window_that_is_gone_for_two_polls_was_closed(clock: Clock) -> None:
    # One poll without it is a window between screens; two is the person closing it.
    assert await window(Process(), [1, 0, 1, 1, 0, 0]).wait_done(60, clock) == "closed"
    assert clock.now == 5


async def test_a_window_never_seen_is_not_taken_as_closed(clock: Clock) -> None:
    # macOS may refuse to list windows (None), or the window is not up yet (0).
    assert await window(Process(), [None, 0, 0, None]).wait_done(5, clock) == "timeout"


async def test_quitting_that_chrome_ends_the_wait(clock: Clock) -> None:
    process = Process()
    process.returncode = 0
    assert await window(process, [1]).wait_done(60, clock) == "closed"


def _cookie_database(profile: Path, names: list[str]) -> None:
    (profile / "Default").mkdir(parents=True)
    connection = sqlite3.connect(profile / "Default" / "Cookies")
    connection.execute("create table cookies (host_key text, name text, encrypted_value blob)")
    connection.executemany(
        "insert into cookies values ('.example.org', ?, x'00')", [(name,) for name in names]
    )
    connection.commit()
    connection.close()


def test_only_a_check_vendors_cookie_counts_as_cleared(tmp_path: Path) -> None:
    assert not check_cookie_on_disk(tmp_path / "missing")
    _cookie_database(tmp_path / "plain", ["_ga", "session"])
    assert not check_cookie_on_disk(tmp_path / "plain")
    _cookie_database(tmp_path / "cleared", ["_ga", "cf_clearance"])
    assert check_cookie_on_disk(tmp_path / "cleared")
    (tmp_path / "broken" / "Default").mkdir(parents=True)
    (tmp_path / "broken" / "Default" / "Cookies").write_text("not a database", encoding="utf-8")
    assert not check_cookie_on_disk(tmp_path / "broken")
