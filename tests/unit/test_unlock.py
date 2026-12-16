"""The unlock flow on fakes: when it refuses, what it stores, and what it says."""

import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hearth.config import PolicySettings, Settings, paths
from hearth.config.policy_files import HostPolicy
from hearth.engine.browser.passes import Pass, PassStore, StoredCookie
from hearth.models import BlockInfo, Diagnostics, Document, Status
from hearth.policy.gate import PolicyGate
from hearth.tools.requests import ScrapeRequest
from hearth.unlock import cli as cli_unlock
from hearth.unlock.session import Outcome, UnlockDeps, Window, pass_line, unlock
from tests.support.platform import fcntl, needs_fcntl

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
COPY = page("ok", warnings=("archived_copy",))


def clearance() -> dict[str, Any]:
    # As Chrome reports Cloudflare's cookie: partitioned, both halves of the key.
    return {
        "name": "cf_clearance",
        "value": SECRET,
        "domain": ".example-forum.com",
        "path": "/",
        "expires": time.time() + 1800,
        "httpOnly": True,
        "secure": True,
        "sameSite": "None",
        "partitionKey": "https://example-forum.com",
        "_crHasCrossSiteAncestor": False,
    }


THIRD_PARTY = {"name": "ad", "value": "x", "domain": ".ads.example", "path": "/", "expires": -1}


class FakeWindow:
    """The person's window: it only ends somehow and then holds some cookies."""

    def __init__(
        self, outcome: Outcome = "passed", cookies: list[dict[str, Any]] | None = None
    ) -> None:
        self.outcome = outcome
        self._cookies = [clearance(), THIRD_PARTY] if cookies is None else cookies
        self.waited: float | None = None

    async def wait_done(self, timeout_s: float) -> Outcome:
        self.waited = timeout_s
        return self.outcome

    async def cookies(self) -> list[dict[str, Any]]:
        assert self.waited is not None, "cookies are read only after the window ended"
        return self._cookies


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


@needs_fcntl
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
    window = FakeWindow()
    run = Run([CHECK, CONTENT], window)
    assert await run(timeout_s=120) == 0
    (made,) = run.store.list()
    assert made.site == "www.example-forum.com"
    # The site's own cookie with its partition; the advertiser's cookie is dropped.
    (cookie,) = made.cookies
    assert cookie.name == "cf_clearance" and cookie.partition_key == "https://example-forum.com"
    assert run.read_urls == [URL, URL] and window.waited == 120
    assert "hearth does not control it" in run.said[0]
    assert run.said[1] == "The site cleared you; closing the window."
    assert run.said[2] == "The window left 1 cookie(s) for www.example-forum.com: cf_clearance."
    assert "Status: ok" in run.said[3]
    assert run.said[4].startswith("Pass stored for www.example-forum.com; it expires ")
    assert "Body" not in run.text and SECRET not in run.text


@pytest.mark.parametrize(
    ("outcome", "line"),
    [("closed", None), ("timeout", "The window was still open after 3 min; closing it.")],
)
async def test_however_the_window_ended_its_cookies_are_tried(
    outcome: Outcome, line: str | None
) -> None:
    # The person may close the window, or leave it open after passing: the read that
    # follows says whether the check was passed.
    run = Run([CHECK, CONTENT], FakeWindow(outcome))
    assert await run() == 0
    assert len(run.store.list()) == 1
    assert (line in run.said) if line else all("closing" not in said for said in run.said[1:])


async def test_a_window_that_left_no_cookie_stores_nothing() -> None:
    run = Run([CHECK], FakeWindow("closed", cookies=[THIRD_PARTY]))
    assert await run() == 1
    assert run.said[-1] == "The site set no cookie in that window; nothing stored."
    assert run.store.list() == () and run.read_urls == [URL]


class StaleRun(Run):
    async def read(self, url: str) -> Document:
        if self.read_urls:
            self.store.forget_all()  # what the reader does when the check comes back
        return await super().read(url)


async def test_a_pass_that_fails_in_the_reader_is_reported() -> None:
    run = StaleRun([CHECK, CHECK], FakeWindow())
    assert await run() == 1
    assert run.said[-1] == "The pass did not work in hearth's reader and was removed."


async def test_a_copy_read_in_place_of_the_page_is_not_the_page() -> None:
    # hearth answers a blocked page from an archived copy. That is not "reads fine", before
    # the window or after it.
    run = Run([COPY, COPY], FakeWindow())
    assert await run() == 1
    assert run.opened == 1 and "nothing to unlock" not in run.text
    removed = StaleRun([COPY, COPY], FakeWindow())
    assert await removed() == 1
    assert removed.said[-1] == "The pass did not work in hearth's reader and was removed."


async def test_the_reported_pass_is_the_one_just_made() -> None:
    # An older pass for the parent host also applies; its date is not this pass's.
    run = Run([CHECK, CONTENT], FakeWindow())
    old = StoredCookie("session", "old", "example-forum.com", expires=time.time() + 3600)
    run.store.save("example-forum.com", [], [old])
    assert await run() == 0
    assert run.said[-1].startswith("Pass stored for www.example-forum.com; it expires ")
    assert "(in 30 min)" in run.said[-1]


def test_a_cookie_dated_a_year_ahead_is_not_reported_as_the_pass_lifetime() -> None:
    # Cloudflare dates cf_clearance a year ahead and honours it for as long as the site's
    # owner set, 30 minutes by default: "expires in 8760 h" was printed and was wrong.
    now = time.time()
    year = Pass("a.example", ("a.example",), now, now, now + 365 * 86400, ())
    assert "The site decides how long it holds" in pass_line(year, now)
    assert "8760" not in pass_line(year, now)
    soon = Pass("a.example", ("a.example",), now, now, now + 1800, ())
    assert pass_line(soon, now).endswith("(in 30 min).")


def test_the_pass_file_is_under_hearth_home(tmp_path: Path) -> None:
    assert PassStore().path == paths().home / "passes.json"


def test_the_pass_is_verified_by_the_ordinary_reader_alone(monkeypatch) -> None:
    # Browser recovery is on by default; a recovered page would hide whether the pass works.
    sent: list[ScrapeRequest] = []

    def request(method: str, endpoint: str, body: ScrapeRequest) -> dict[str, Any]:
        sent.append(body)
        return Document(
            url=body.url, final_url=body.url, status="ok", fetched_at=datetime.now(UTC)
        ).model_dump(mode="json")

    monkeypatch.setattr("hearth.daemon.one_shot.request_sync", request)
    cli_unlock._read("https://www.example-forum.com/article")
    (body,) = sent
    assert body.options.browser_recovery is False
    assert body.options.fallback is False and body.options.browser_http is False
