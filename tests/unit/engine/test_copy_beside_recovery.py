"""A refused page's copy is looked for while the recovery browser waits for the site's check."""

import asyncio
from collections.abc import Awaitable, Callable

import httpx
import pytest

from hearth.config import RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.archive import routes
from hearth.engine.challenge import controller
from hearth.engine.challenge.controller import RecoveryRead
from hearth.engine.direct.client import DirectClient
from hearth.engine.http_first.checks import CopyUnreachable
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.reading.steps import decoded
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache
from tests.unit.engine.test_recovery_router import (
    BODY,
    CHALLENGE,
    PAGE,
    RECENT,
    FakeBrowser,
    PublicGate,
    Services,
    _availability,
    _doc,
    _index,
    _snapshot,
)

LIVE = "The live page as it is today, with what changed this week. " * 30


class Read:
    """One scrape of a refused page whose archive and recovery browser are fakes."""

    def __init__(self, *, plain: bool = True, captured: bool = True) -> None:
        self.plain = plain
        self.services = Services(captures={PAGE: RECENT} if captured else None)
        self.browser = FakeBrowser(
            {
                PAGE: _doc(PAGE, "blocked", CHALLENGE),
                _snapshot(): _doc(_snapshot(), markdown=BODY),
            }
        )
        self.opened = asyncio.Event()  # the copy's HTML was read
        self.gate = PublicGate()
        self.over = False  # the recovery has ended
        self.unreachable = False  # the archive refuses connections until then
        self.rendered_during_recovery = False

    async def run(
        self,
        monkeypatch: pytest.MonkeyPatch,
        recovery: Callable[[], Awaitable[RecoveryRead]],
    ) -> Document:
        async def recover(*args: object, **kwargs: object) -> RecoveryRead:
            try:
                return await recovery()
            finally:
                self.over = True

        async def stored(url: str, *args: object) -> Document | None:
            assert url == _snapshot()
            self.opened.set()
            if self.unreachable and not self.over:
                raise CopyUnreachable("no_response_ConnectError")
            return _doc(url, markdown=BODY) if self.plain else None

        async def read(url: str, *args: object, **kwargs: object) -> object:
            if url == _snapshot() and not self.over:
                self.rendered_during_recovery = True
            return await self.browser(url, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(controller, "read_with_artifact", recover)
        transport = httpx.MockTransport(self.services)
        async with Engine(
            Settings(recovery=RecoverySettings()),
            cache=NullCache(),
            gate=self.gate,
            passes=None,
            unlock_available=False,
            direct=DirectClient(self.gate, transport=transport),
        ) as engine:
            install_browser_read(monkeypatch, engine, read)
            monkeypatch.setattr(engine.http_first, "stored_copy", stored)
            return await engine.scrape(PAGE, ScrapeOptions(fallback=False))


async def test_the_copy_is_in_hand_when_the_check_did_not_pass(monkeypatch) -> None:
    read = Read()

    async def recovery() -> RecoveryRead:
        # Ends only once the copy was opened: looked for afterwards, it would never be.
        await asyncio.wait_for(read.opened.wait(), 3)
        return RecoveryRead(_doc(PAGE, "blocked", CHALLENGE))

    document = await read.run(monkeypatch, recovery)
    assert document.ok and "archived_copy" in document.diagnostics.warnings
    assert document.meta["original_state"] == "is blocked (cloudflare_challenge)"
    assert read.services.requests == [_availability(PAGE)]  # asked once
    # The read's time is the recovery's; the search beside it is not added to it.
    assert "plain" not in decoded(document.meta)


async def test_the_live_page_is_the_answer_although_a_copy_is_in_hand(monkeypatch) -> None:
    read = Read()

    async def recovery() -> RecoveryRead:
        await asyncio.wait_for(read.opened.wait(), 3)
        return RecoveryRead(_doc(PAGE, markdown=LIVE))

    document = await read.run(monkeypatch, recovery)
    assert document.ok and "The live page" in document.markdown
    assert "archived_copy" not in document.diagnostics.warnings


async def test_a_search_still_running_does_not_hold_the_live_page(monkeypatch) -> None:
    read = Read(plain=False)  # the copy needs Chrome, whose turn never comes

    async def recovery() -> RecoveryRead:
        await asyncio.wait_for(read.opened.wait(), 3)
        return RecoveryRead(_doc(PAGE, markdown=LIVE))

    async with asyncio.timeout(5):
        document = await read.run(monkeypatch, recovery)
    assert "The live page" in document.markdown and read.browser.calls == [PAGE]


async def test_a_copy_that_needs_chrome_waits_for_the_recovery_to_end(monkeypatch) -> None:
    read = Read(plain=False)

    async def recovery() -> RecoveryRead:
        await asyncio.wait_for(read.opened.wait(), 3)
        await asyncio.sleep(0.05)
        return RecoveryRead(_doc(PAGE, "blocked", CHALLENGE))

    document = await read.run(monkeypatch, recovery)
    assert document.ok and "archived_copy" in document.diagnostics.warnings
    assert read.browser.calls == [PAGE, _snapshot()] and not read.rendered_during_recovery


@pytest.mark.parametrize("captured", [True, False])
async def test_what_the_recovery_left_is_kept(monkeypatch, captured: bool) -> None:
    """A rate limit asks to wait and takes no copy; without a copy the check stays the answer."""
    read = Read(captured=captured)

    async def recovery() -> RecoveryRead:
        if not captured:
            return RecoveryRead(_doc(PAGE, "blocked", CHALLENGE))
        await asyncio.wait_for(read.opened.wait(), 3)
        limited = BlockInfo(kind="rate_limited", evidence="HTTP 429", suggestion="x")
        return RecoveryRead(_doc(PAGE, "blocked", limited).model_copy(update={"http_status": 429}))

    document = await read.run(monkeypatch, recovery)
    assert document.status == "blocked" and document.block is not None
    assert document.block.kind == ("rate_limited" if captured else "cloudflare_challenge")
    if not captured:
        assert "browser_recovery_failed" in document.diagnostics.warnings


async def test_a_rule_that_changed_meanwhile_keeps_the_copy_out(monkeypatch) -> None:
    read = Read()

    async def recovery() -> RecoveryRead:
        await asyncio.wait_for(read.opened.wait(), 3)
        read.gate.public = False
        return RecoveryRead(_doc(PAGE, "blocked", CHALLENGE))

    document = await read.run(monkeypatch, recovery)
    assert document.status == "blocked"


@pytest.mark.parametrize("failure", ["refused", "busy", "slow"])
async def test_an_archive_that_did_not_answer_is_asked_again(monkeypatch, failure: str) -> None:
    """It refused connections, answered 403 or took over 5 s during a live run (2026-12-26)."""
    monkeypatch.setattr(routes, "LOOKUP_BESIDE_S", 0.05)
    monkeypatch.setattr(routes, "_HEAD_START_S", 0.01)
    read = Read()
    services, asked = read.services, asyncio.Event()

    async def failing(request: httpx.Request) -> httpx.Response:
        if read.over:
            return services(request)
        if request.url.host == "web.archive.org":
            asked.set()
        if failure == "slow":
            await asyncio.sleep(30)
        if failure == "busy":
            return httpx.Response(503, text="busy")
        raise httpx.ConnectError("refused", request=request)

    read.services = failing  # type: ignore[assignment]

    async def recovery() -> RecoveryRead:
        await asyncio.wait_for(asked.wait(), 3)
        await asyncio.sleep(0.2)
        return RecoveryRead(_doc(PAGE, "blocked", CHALLENGE))

    document = await read.run(monkeypatch, recovery)
    assert document.ok and "archived_copy" in document.diagnostics.warnings
    assert _availability(PAGE) in services.requests


async def test_an_archive_without_a_capture_is_asked_once(monkeypatch) -> None:
    read = Read(captured=False)

    async def recovery() -> RecoveryRead:
        await asyncio.sleep(0.2)
        return RecoveryRead(_doc(PAGE, "blocked", CHALLENGE))

    document = await read.run(monkeypatch, recovery)
    assert document.status == "blocked"
    assert read.services.requests == [_availability(PAGE), _index(PAGE)]


async def test_a_copy_that_could_not_be_reached_is_opened_again(monkeypatch) -> None:
    read = Read()
    read.unreachable = True

    async def recovery() -> RecoveryRead:
        await asyncio.wait_for(read.opened.wait(), 3)
        return RecoveryRead(_doc(PAGE, "blocked", CHALLENGE))

    document = await read.run(monkeypatch, recovery)
    assert document.ok and "archived_copy" in document.diagnostics.warnings
    assert read.browser.calls == [PAGE]  # over plain HTTP again, not in Chrome
