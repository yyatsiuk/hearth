"""The `unlock` tool on fakes: an agent hands a site's check to the person and gets the page.

2026-12-10: agents met Cloudflare checks on three sites, were told to ask the user to run
`hearth unlock`, and reported BLOCKED. Run by hand, the same unlock read every page.
"""

import asyncio
import os
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from mcp.types import CallToolResult

from hearth.config import PolicySettings, Settings, UnlockSettings, paths
from hearth.config.policy_files import HostPolicy
from hearth.daemon import tool_registry
from hearth.engine.browser.passes import PassStore
from hearth.mcp import server as mcp_server
from hearth.models import BlockInfo, Diagnostics, Document, Status
from hearth.policy.gate import PolicyGate
from hearth.tools.requests import ScrapeRequest
from hearth.unlock.agent import Unlocks
from hearth.unlock.session import Outcome, Window
from tests.support.platform import fcntl, needs_fcntl
from tests.support.reply_service import installed_replies

URL = "https://www.example-forum.com/thread/1"
SITE = "www.example-forum.com"
SECRET = "unlock-secret"
server = mcp_server.server


def page(status: Status, kind: str | None = None, warnings: tuple[str, ...] = ()) -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status=status,
        title="Thread" if status == "ok" else None,
        markdown="The thread body." if status == "ok" else "",
        fetched_at=datetime.now(UTC),
        diagnostics=Diagnostics(warnings=warnings),
        block=BlockInfo(kind=kind, evidence="e", suggestion="s") if kind else None,
    )


CHECK = page("blocked", "cloudflare_challenge")
CONTENT = page("ok")


def clearance() -> dict[str, Any]:
    return {
        "name": "cf_clearance",
        "value": SECRET,
        "domain": ".example-forum.com",
        "path": "/",
        "expires": time.time() + 1800,
        "httpOnly": True,
        "secure": True,
        "sameSite": "None",
    }


class Person:
    """The ordinary window: it ends when the test says the person is done with it."""

    def __init__(
        self, outcome: Outcome = "passed", cookies: list[dict[str, Any]] | None = None
    ) -> None:
        self.outcome = outcome
        self._cookies = [clearance()] if cookies is None else cookies
        self.done = asyncio.Event()
        self.waited: float | None = None

    async def wait_done(self, timeout_s: float) -> Outcome:
        self.waited = timeout_s
        try:
            await asyncio.wait_for(self.done.wait(), timeout_s)
        except TimeoutError:
            return "timeout"
        return self.outcome

    async def cookies(self) -> list[dict[str, Any]]:
        return self._cookies


class Desk:
    """The daemon side: reads, the window, the notification and the display."""

    def __init__(
        self,
        reads: list[Document],
        person: Person | None = None,
        *,
        display: str | None = None,
        notify: bool = True,
        **rule: Any,
    ) -> None:
        self.reads = list(reads)
        self.requests: list[ScrapeRequest] = []
        self.person = person
        self.opened: list[str] = []
        self.notified: list[str] = []
        self.store = PassStore()
        settings = Settings(
            policy_defaults=PolicySettings(allow_private_hosts=True),
            policy=(HostPolicy(host="example-forum.com", **rule),) if rule else (),
            unlock=UnlockSettings(timeout_s=600, notify=notify),
        )
        self.unlocks = Unlocks(
            PolicyGate(settings),
            store=self.store,
            window=self.window,
            notify=self.notified.append,
            display=lambda _: display,
        )
        self.settings = settings

    async def scrape(self, request: ScrapeRequest) -> Document:
        self.requests.append(request)
        return self.reads.pop(0)

    @asynccontextmanager
    async def window(self, url: str, settings: Settings) -> AsyncIterator[Window]:
        assert self.person is not None, "no window may open in this case"
        self.opened.append(url)
        yield self.person


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    # One call waits about a minute and a half in the daemon; here a fraction of a second.
    # The tool modules load in catalog order first: importing this one alone would list
    # `unlock` first and change the catalog revision for every later test in the worker.
    tool_registry.load_tools()
    monkeypatch.setattr("hearth.daemon.unlock_tool.CALL_S", 0.3)
    monkeypatch.setattr("hearth.daemon.unlock_tool.READ_RESERVE_S", 0.0)


@pytest.fixture(autouse=True)
def all_tools() -> Iterator[None]:
    yield
    server.use_tools("all")


def serve(monkeypatch: pytest.MonkeyPatch, desk: Desk) -> None:
    installed_replies(monkeypatch, settings=desk.settings, unlocks=desk.unlocks, scrape=desk.scrape)


async def call(url: str = URL) -> str:
    reply = await server.call_tool("unlock", {"url": url})
    assert isinstance(reply, CallToolResult)
    return "\n".join(item.text for item in reply.content if item.type == "text")


async def test_a_page_that_reads_without_a_check_comes_back_and_opens_no_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk([CONTENT])
    serve(monkeypatch, desk)
    text = await call()
    assert text.startswith("The page reads without a check now; nothing to unlock.")
    assert "The thread body." in text
    assert desk.opened == [] and desk.notified == []


async def test_the_person_passes_and_the_agent_gets_the_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = Person()
    person.done.set()
    desk = Desk([CHECK, CONTENT], person)
    serve(monkeypatch, desk)
    text = await call()
    assert desk.opened == [URL] and desk.notified == [SITE]
    assert person.waited == 600  # unlock.timeout_s: the window waits for the person
    (made,) = desk.store.list()
    assert made.site == SITE
    assert text.startswith(f"The user passed the check. Pass stored for {SITE}")
    assert "The thread body." in text and SECRET not in text
    # The ordinary reader alone, fresh, before and after: a recovered or paid read would
    # hide whether there is a check and whether the pass works.
    assert len(desk.requests) == 2
    for request in desk.requests:
        options = request.options
        assert options.fresh and options.fallback is False
        assert options.browser_recovery is False and options.browser_http is False


async def test_a_window_still_open_asks_for_another_call_that_waits_on_the_same_window(
    monkeypatch: pytest.MonkeyPatch, quick: None
) -> None:
    person = Person()
    desk = Desk([CHECK, CONTENT], person)
    serve(monkeypatch, desk)
    waiting = await call()
    assert f"An ordinary Chrome window is open on {SITE}" in waiting
    assert "notification" in waiting and "hearth does not control" in waiting
    assert f'Next step: call unlock(url="{URL}") again' in waiting
    assert desk.store.list() == () and len(desk.requests) == 1

    asyncio.get_running_loop().call_later(0.05, person.done.set)
    text = await call()
    assert desk.opened == [URL] and desk.notified == [SITE]  # one window, one notification
    assert "Pass stored for" in text and "The thread body." in text
    assert len(desk.requests) == 2


async def test_the_person_is_not_notified_when_notifications_are_off(
    monkeypatch: pytest.MonkeyPatch, quick: None
) -> None:
    desk = Desk([CHECK], Person(), notify=False)
    serve(monkeypatch, desk)
    waiting = await call()
    assert desk.opened == [URL] and desk.notified == []
    assert "notification" not in waiting


@pytest.mark.parametrize(
    ("first", "said"),
    [
        (page("login_wall", "login_required"), "Refused: this page needs a login"),
        (page("blocked", "http_403"), "Nothing to unlock: hearth found no check"),
        (page("blocked", "rate_limited"), "Nothing to unlock: the site is rate limiting"),
        (page("not_found", "http_404"), "Nothing to unlock: the page was not found"),
    ],
)
async def test_only_a_check_a_person_can_pass_opens_a_window(
    monkeypatch: pytest.MonkeyPatch, first: Document, said: str
) -> None:
    desk = Desk([first])
    serve(monkeypatch, desk)
    text = await call()
    assert text.startswith(said)
    assert desk.opened == [] and desk.notified == []


async def test_a_host_that_forbids_retries_is_refused_before_any_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk([], retry_on_block=False)
    serve(monkeypatch, desk)
    assert "retry_on_block = false" in await call()
    assert desk.requests == [] and desk.opened == []


async def test_without_a_screen_it_says_why_and_opens_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk([CHECK], display="No display: hearth unlock needs the Mac's logged-in desktop.")
    serve(monkeypatch, desk)
    assert (await call()).startswith("No display:")
    assert desk.opened == []


async def test_one_window_at_a_time(monkeypatch: pytest.MonkeyPatch, quick: None) -> None:
    desk = Desk([CHECK], Person())
    serve(monkeypatch, desk)
    await call()
    other = await call("https://other.example-forum.org/page")
    assert other.startswith(f"Refused: the unlock window for {SITE} is still open")
    assert desk.opened == [URL]


@needs_fcntl
async def test_a_terminal_unlock_in_progress_is_respected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = paths().home / "unlock.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    holder = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        desk = Desk([CHECK], Person())
        serve(monkeypatch, desk)
        assert "another hearth unlock is in progress" in await call()
        assert desk.opened == []
    finally:
        os.close(holder)


async def test_a_window_closed_before_the_site_set_a_cookie_stores_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = Person("closed", cookies=[])
    person.done.set()
    desk = Desk([CHECK], person)
    serve(monkeypatch, desk)
    text = await call()
    assert text.startswith(f"The window was closed before {SITE} set a cookie")
    assert desk.store.list() == () and len(desk.requests) == 1


class RejectingDesk(Desk):
    async def scrape(self, request: ScrapeRequest) -> Document:
        if self.requests:
            self.store.forget_all()  # what the reader does when the check comes back
        return await super().scrape(request)


async def test_a_pass_the_reader_rejects_is_reported_and_not_offered_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = Person()
    person.done.set()
    desk = RejectingDesk([CHECK, CHECK], person)
    serve(monkeypatch, desk)
    text = await call()
    assert f"The check the user passed for {SITE} did not carry over" in text
    assert "Status: blocked (cloudflare_challenge)" in text
    assert "do not call unlock again" in text and "unlock(url=" not in text


async def test_unlock_is_listed_in_the_default_set_with_one_argument() -> None:
    server.use_tools("core")
    tools = {tool.name: tool for tool in await server.list_tools()}
    schema = tools["unlock"].input_schema
    assert schema["required"] == ["url"] and set(schema["properties"]) == {"url"}
    assert "never" in (tools["unlock"].description or "")
