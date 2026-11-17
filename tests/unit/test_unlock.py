"""The unlock flow on fakes: when it refuses, when it waits, and what it stores."""

import fcntl
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hearth.config import PolicySettings, Settings, paths
from hearth.models import BlockInfo, Diagnostics, Document, Status
from hearth.passes import PassStore, StoredCookie
from hearth.policy import PolicyGate
from hearth.policy_files import HostPolicy
from hearth.unlock import UnlockDeps, Window, unlock, wait_for_pass

URL = "https://www.example-forum.com/thread/1"
SECRET = "unlock-secret"


def page(status: Status, kind: str | None = None, warnings: tuple[str, ...] = ()) -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status=status,
        markdown="Body" if status == "ok" else "",
        fetched_at=datetime.now(UTC),
        diagnostics=Diagnostics(warnings=warnings),
        block=BlockInfo(kind=kind, evidence="e", suggestion="s") if kind else None,
    )


CHECK = page("blocked", "cloudflare_challenge")
CONTENT = page("ok")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeWindow:
    """Plays a page through scripted looks; each look advances the clock one second."""

    def __init__(self, looks: list[Document | None], clock: Clock, close_after: int = -1) -> None:
        self.looks, self.clock, self.close_after = looks, clock, close_after
        self.count = 0
        self.cookie_reads = 0

    @property
    def closed(self) -> bool:
        return self.count == self.close_after

    @property
    def final_url(self) -> str:
        return URL

    async def look(self) -> Document | None:
        self.clock.now += 1
        seen = self.looks[min(self.count, len(self.looks) - 1)]
        self.count += 1
        return seen

    async def cookies(self) -> list[dict[str, Any]]:
        self.cookie_reads += 1
        return [
            {
                "name": "cf_clearance",
                "value": SECRET,
                "domain": ".example-forum.com",
                "path": "/",
                "expires": datetime.now(UTC).timestamp() + 1800,
                "httpOnly": True,
                "secure": True,
                "sameSite": "None",
            },
            {"name": "ad", "value": "x", "domain": ".ads.example", "path": "/", "expires": -1},
        ]


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_: float) -> None:
        return None

    monkeypatch.setattr("hearth.unlock.asyncio.sleep", instant)


def gate(**rule: Any) -> PolicyGate:
    return PolicyGate(
        Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            policy=(HostPolicy(host="example-forum.com", **rule),) if rule else (),
        )
    )


class Run:
    def __init__(self, reads: list[Document], window: FakeWindow | None = None, **rule: Any):
        self.reads = list(reads)
        self.read_urls: list[str] = []
        self.said: list[str] = []
        self.window = window
        self.opened = 0
        self.store = PassStore()
        self.deps = UnlockDeps(
            gate=gate(**rule),
            store=self.store,
            read=self.read,
            window=self.open_window,
            say=self.said.append,
            clock=window.clock if window else Clock(),
        )

    async def read(self, url: str) -> Document:
        self.read_urls.append(url)
        return self.reads.pop(0)

    @asynccontextmanager
    async def open_window(self, url: str) -> AsyncIterator[Window]:
        assert self.window is not None, "no window may open in this case"
        assert url == URL
        self.opened += 1
        yield self.window

    async def __call__(self, timeout_s: float = 180) -> int:
        return await unlock(URL, timeout_s, self.deps)

    @property
    def text(self) -> str:
        return "\n".join(self.said)


async def test_a_page_that_reads_fine_stores_nothing() -> None:
    run = Run([CONTENT])
    assert await run() == 0
    assert run.said == [f"{URL} reads fine; nothing to unlock."]
    assert run.store.list() == ()


async def test_policy_that_forbids_retries_refuses_before_reading() -> None:
    run = Run([], retry_on_block=False)
    assert await run() == 1
    assert "retry_on_block = false" in run.text and run.read_urls == []


async def test_a_denied_host_is_refused() -> None:
    run = Run([], deny=True, note="Use the forum's own tool.")
    assert await run() == 1
    assert run.said == ["Refused: Use the forum's own tool."]


async def test_a_login_wall_is_refused_without_a_window() -> None:
    run = Run([page("login_wall", "login_required")])
    assert await run() == 1
    assert "needs a login" in run.text and run.opened == 0


@pytest.mark.parametrize(
    "first", [page("not_found", "http_404"), page("blocked", "rate_limited"), page("error")]
)
async def test_nothing_to_pass_opens_no_window(first: Document) -> None:
    run = Run([first])
    assert await run() == 1
    assert run.text.startswith("Nothing to unlock") and run.opened == 0


async def test_a_second_unlock_is_refused_while_one_runs() -> None:
    path = paths().home / "unlock.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        run = Run([])
        assert await run() == 1
        assert "another hearth unlock is in progress" in run.text
    finally:
        os.close(holder)


async def test_a_passed_check_is_stored_then_read_normally() -> None:
    clock = Clock()
    window = FakeWindow([CHECK, CHECK, None, CONTENT, CONTENT], clock)
    run = Run([CHECK, CONTENT], window)
    assert await run() == 0
    (made,) = run.store.list()
    assert made.site == "www.example-forum.com"
    assert [c.name for c in made.cookies] == ["cf_clearance"]  # third-party cookie dropped
    assert run.read_urls == [URL, URL] and window.count == 5
    assert "A Chrome window opened on www.example-forum.com" in run.said[0]
    assert "Status: ok" in run.said[1]
    assert run.said[2].startswith("Pass stored for www.example-forum.com; it expires ")
    assert "Body" not in run.text and SECRET not in run.text


async def test_a_thin_or_flickering_page_is_not_a_pass() -> None:
    clock = Clock()
    thin = page("ok", warnings=("thin_content",))
    window = FakeWindow([CONTENT, CHECK, thin, thin, CHECK], clock)
    run = Run([CHECK], window)
    assert await run(timeout_s=20) == 1
    assert run.store.list() == () and window.cookie_reads == 0
    assert run.said[-1].startswith("No pass: the page did not show its content within")


async def test_closing_the_window_stores_nothing() -> None:
    clock = Clock()
    window = FakeWindow([CHECK], clock, close_after=3)
    run = Run([CHECK], window)
    assert await run() == 1
    assert run.said[-1] == "No pass: the window was closed. Nothing was stored."
    assert run.store.list() == ()


class StaleRun(Run):
    async def read(self, url: str) -> Document:
        if self.read_urls:
            self.store.forget_all()  # what the reader does when the check comes back
        return await super().read(url)


async def test_the_reported_pass_is_the_one_just_made() -> None:
    # An older pass for the parent host also applies; its expiry is not this pass's.
    run = Run([CHECK, CONTENT], FakeWindow([CONTENT], Clock()))
    old = StoredCookie("session", "old", "example-forum.com", expires=4e9)
    run.store.save("example-forum.com", [], [old])
    assert await run() == 0
    assert run.said[2].startswith("Pass stored for www.example-forum.com; it expires ")
    assert "(in 30 min)" in run.said[2]


async def test_a_pass_that_fails_in_the_reader_is_reported() -> None:
    run = StaleRun([CHECK, CHECK], FakeWindow([CONTENT], Clock()))
    assert await run() == 1
    assert run.said[-1] == "The pass did not work in hearth's reader and was removed."


async def test_wait_for_pass_times_out_on_the_clock() -> None:
    clock = Clock()
    window = FakeWindow([CHECK], clock)
    outcome = await wait_for_pass(window, 5, clock)
    assert outcome == "timeout" and window.count == 5


def test_the_pass_file_is_under_hearth_home(tmp_path: Path) -> None:
    assert PassStore().path == paths().home / "passes.json"
