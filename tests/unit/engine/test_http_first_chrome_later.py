"""An evidence call's page: Chrome starts only once its plain request may not answer."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.ladder.signed_in import BulkAfterCheck, signed_in_scope
from hearth.models import Document, ScrapeOptions
from hearth.ports import Admission
from tests.support.engine_defaults import SchemeGate
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture
from tests.unit.engine.test_http_first_router import ARTICLE, HOST, Site
from tests.unit.engine.test_http_first_stand_in import (
    SETTINGS,
    Cache,
    Slot,
    evidence_page,
    needed_after,
)

pytestmark = pytest.mark.usefixtures("jumping_clock")

THIN = "<html><body><main>Loading</main></body></html>"


@pytest.fixture(autouse=True)
def inline_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The jumping clock cannot wait for a thread: extraction runs on the loop."""

    async def inline(work: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        return work(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", inline)


class Queued(SchemeGate):
    """A host whose queue holds each plain request this long (the fake Chrome takes no turn)."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        await asyncio.sleep(self.seconds)
        yield await self.allows(url)


class Reads:
    """A fake origin and Chrome, noting when each Chrome load started."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        plain_after: float | None,  # the plain response arrives then; None: never
        render_s: float = 1.0,
        status: int = 200,
        html: str = ARTICLE,
    ) -> None:
        self.site = Site(monkeypatch, lambda _: httpx.Response(status, html=html))
        self.site.delay = render_s
        self.site.gate = asyncio.Event()
        self.plain_after = plain_after
        self.chrome: list[float] = []  # seconds into the page's read
        self.began = 0.0
        render: Any = BrowserReader.read  # the site's own, patched above

        async def timed_render(*args: Any, **kwargs: Any) -> Any:
            self.chrome.append(elapsed(self.began))
            return await render(*args, **kwargs)

        monkeypatch.setattr(BrowserReader, "read", timed_render)

    async def read(self, engine: Engine, slot: Slot) -> tuple[Document, float]:
        self.began = clock()
        if self.plain_after is not None:
            assert self.site.gate is not None
            asyncio.get_running_loop().call_later(self.plain_after, self.site.gate.set)
        options = ScrapeOptions(timeout_s=slot.deadline - clock(), fallback=False)
        with evidence_page(slot):
            document = await engine.scrape(HOST + "/page", options)
        return document, elapsed(self.began)


def slot_for(seconds: float = 10) -> Slot:
    return Slot(clock() + seconds)


def about(seconds: float) -> Any:
    return pytest.approx(seconds, abs=0.02)


async def test_a_plain_reading_that_passes_first_is_the_page_and_chrome_never_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, plain_after=0.1)
    cache = Cache()
    async with Engine(SETTINGS, gate=SchemeGate(), cache=cache, passes=None) as engine:
        slot = slot_for()  # the preference window never closes here
        document, took = await reads.read(engine, slot)
        record = await engine.http_first.store.get(HOST)
    # No render to prefer: nothing is waited for past the plain reading.
    assert took == about(0.1) and reads.chrome == [] and reads.site.renders == []
    assert document.ok and document.meta["html_source"] == "http_stand_in"
    assert slot.offers == [HOST + "/page"] and slot.declines == 0 and slot.tracked == []
    assert cache.written == [] and record.streak == 0


@pytest.mark.parametrize(("status", "html"), [(403, ARTICLE), (200, THIN)])
async def test_a_plain_request_that_ends_without_a_reading_starts_chrome_at_once(
    monkeypatch: pytest.MonkeyPatch, status: int, html: str
) -> None:
    reads = Reads(monkeypatch, plain_after=0.1, render_s=0.2, status=status, html=html)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        slot = slot_for()
        document, took = await reads.read(engine, slot)
    assert reads.chrome == [about(0.1)] and took == about(0.3)
    assert document.tier == "browser" and slot.offers == [] and slot.declines == 1


async def test_chrome_starts_once_a_slow_plain_request_has_had_its_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, plain_after=None, render_s=0.2)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        document, took = await reads.read(engine, slot_for())
    assert reads.chrome == [about(0.8)] and took == about(1.0)
    assert document.tier == "browser"
    assert reads.site.events[-1] == "plain cancelled"


async def test_a_plain_reading_after_chrome_started_waits_for_the_render_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, plain_after=1.0, render_s=30)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        slot = slot_for()
        needed_after(slot, 1.2)  # the preference window closes
        document, took = await reads.read(engine, slot)
    assert reads.chrome == [about(0.8)] and took == about(1.2)
    assert document.meta["html_source"] == "http_stand_in"
    assert "render cancelled" in reads.site.events and len(slot.tracked) == 1


async def test_time_in_the_hosts_queue_does_not_count_against_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, plain_after=None, render_s=0.2)
    async with Engine(SETTINGS, gate=Queued(2.0), passes=None) as engine:
        document, took = await reads.read(engine, slot_for())
    assert reads.chrome == [about(2.8)] and took == about(3.0)
    assert document.tier == "browser"


async def test_a_queued_plain_request_that_then_answers_still_needs_no_chrome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = Reads(monkeypatch, plain_after=2.1)
    async with Engine(SETTINGS, gate=Queued(2.0), passes=None) as engine:
        document, took = await reads.read(engine, slot_for())
    assert reads.chrome == [] and took == about(2.1)
    assert document.meta["html_source"] == "http_stand_in"


@pytest.mark.parametrize("queue_s", [0.0, 2.0])
async def test_a_caller_that_goes_away_before_chrome_starts_leaves_nothing_running(
    monkeypatch: pytest.MonkeyPatch, queue_s: float
) -> None:
    reads = Reads(monkeypatch, plain_after=None)
    gate = Queued(queue_s) if queue_s else SchemeGate()
    async with Engine(SETTINGS, gate=gate, passes=None) as engine:
        before = asyncio.all_tasks()
        reading = asyncio.ensure_future(reads.read(engine, slot_for()))
        await asyncio.sleep(0.3)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        # Chrome's idle closer is the engine's own, not the read's.
        left = [t for t in asyncio.all_tasks() - before if "_close_when_idle" not in repr(t)]
        assert left == []
        assert not engine.http_first._tasks and not engine.http_first._abandoned
    assert reads.chrome == []
    assert reads.site.events == ([] if queue_s else ["plain", "plain cancelled"])


async def test_zero_starts_chrome_beside_the_plain_request_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(http_first={"enabled": True}, evidence={"render_after_s": 0})
    reads = Reads(monkeypatch, plain_after=0.1, render_s=30)
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        slot = slot_for()
        needed_after(slot, 0.3)
        document, took = await reads.read(engine, slot)
    assert reads.chrome == [about(0.0)] and took == about(0.3)
    assert document.meta["html_source"] == "http_stand_in"
    assert "render cancelled" in reads.site.events


async def test_a_page_the_persons_own_browser_may_take_starts_chrome_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def nothing_found(*args: Any) -> None:
        return None

    reads = Reads(monkeypatch, plain_after=0.1, render_s=30)
    async with Engine(SETTINGS, gate=SchemeGate(), passes=None) as engine:
        slot = slot_for()
        needed_after(slot, 0.3)
        # A named page of a call with the connected browser (daemon/evidence.py): the render
        # is what shows a login wall there.
        with signed_in_scope(BulkAfterCheck(nothing_found)):
            _, took = await reads.read(engine, slot)
    assert reads.chrome == [about(0.0)] and took == about(0.3)
