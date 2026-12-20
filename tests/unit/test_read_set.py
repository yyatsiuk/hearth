"""An evidence call's reads: one deadline, a reading per page, nothing left running."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

import pytest

from hearth.answers.evidence.read_set import NEED_MARGIN_S, ReadSet, _Page
from hearth.cleanup import finish_cleanup
from hearth.config import EvidenceSparesSettings
from hearth.engine.http_first.stand_in import race, stood_in
from hearth.models import Document, ScrapeOptions
from hearth.request_context import current_job, glancing, standing_in
from tests.support.fake_engine import page
from tests.support.jumping_clock import clock, elapsed, jumping_clock  # noqa: F401 - a fixture

pytestmark = pytest.mark.usefixtures("jumping_clock")

HOST = "https://docs.example.com/"


@dataclass(frozen=True)
class Script:
    render_s: float | None = 0.05  # None: the render never finishes
    plain_s: float | None = None  # a passing plain reading after this long; None: none
    final: str | None = None  # where the read lands (a redirect)
    status: str = "ok"  # how the render ends: "blocked" or "error" is a read without a reading
    plain_ok: bool = True  # False: the plain request ends after `plain_s` without a reading


@dataclass(frozen=True)
class Plain:
    document: Document | None


class Engine:
    """Each page as the HTTP-first stand-in path reads it: a render and a plain reading."""

    def __init__(self, scripts: dict[str, Script]) -> None:
        self.scripts = scripts
        self.started: list[str] = []
        self.cancelled: list[str] = []
        self.closed: list[str] = []

    async def _render(self, url: str, script: Script) -> Document:
        try:
            if script.render_s is None:
                await asyncio.Event().wait()
            await asyncio.sleep(script.render_s or 0)
        except asyncio.CancelledError:
            self.cancelled.append(url)
            # A real read closes its page here, shielded from further cancellation.
            await finish_cleanup(self._close(url))
            raise
        landed = script.final or url
        document = page(url, text="Rendered " + url).model_copy(update={"final_url": landed})
        if script.status != "ok":
            update = {"status": script.status, "error": script.status, "markdown": ""}
            return document.model_copy(update=update)
        return document

    async def _close(self, url: str) -> None:
        await asyncio.sleep(0.05)
        self.closed.append(url)

    async def _plain(self, url: str, script: Script) -> Plain:
        if script.plain_s is None:
            return Plain(None)
        await asyncio.sleep(script.plain_s)
        if not script.plain_ok:
            return Plain(None)
        landed = script.final or url
        return Plain(page(url, text="Plain " + url).model_copy(update={"final_url": landed}))

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        slot = standing_in.get()
        assert slot is not None and glancing.get() and current_job.get() == "batch"
        assert options is not None and options.fallback is False and options.timeout_s
        assert options.timeout_s <= slot.deadline - asyncio.get_running_loop().time() + 0.01
        self.started.append(url)
        script = self.scripts[url]
        reading = asyncio.ensure_future(self._render(url, script))
        plain = asyncio.ensure_future(self._plain(url, script))
        try:
            offered = await race(reading, plain, slot)
        except asyncio.CancelledError:
            for work in (reading, plain):
                work.cancel()
            await asyncio.gather(reading, plain, return_exceptions=True)
            raise
        if offered is not None:
            assert offered.document is not None
            reading.cancel()
            slot.track(reading)
            return stood_in(offered.document)
        plain.cancel()
        return reading.result()

    async def close(self) -> None:
        return None


def call(engine: Engine, urls: list[str], *, pages: int, wait_s: float, prefer_s: float) -> ReadSet:
    now = asyncio.get_running_loop().time()
    return ReadSet(engine, urls, pages=pages, deadline=now + wait_s, prefer_until=now + prefer_s)


async def wait_until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - ReadSet exposes counts, not an event.
            await asyncio.sleep(0.01)


def urls(n: int) -> list[str]:
    return [f"{HOST}page-{i}" for i in range(n)]


@pytest.mark.slow
async def test_a_page_that_never_finishes_ends_at_the_deadline_and_leaves_nothing_running() -> None:
    names = urls(3)
    engine = Engine({names[0]: Script(), names[1]: Script(render_s=None), names[2]: Script()})
    reads = call(engine, names, pages=3, wait_s=0.6, prefer_s=0.2)
    began = clock()
    pages = await reads.read()
    assert elapsed(began) < 0.6 + 0.05
    assert [p.document.status for p in pages if p.document] == ["ok", "error", "ok"]
    stuck = pages[1].document
    assert stuck is not None and stuck.block is not None and stuck.block.kind == "timeout"
    assert "reader wait" in stuck.block.evidence and "site" in stuck.block.evidence
    # Cancelled at the deadline; its page closes within a moment of the reply.
    assert reads.unwinding() == 1
    await wait_until(lambda: reads.unwinding() == 0)
    assert engine.cancelled == engine.closed == [names[1]] and reads.unwinding() == 0


async def test_the_call_returns_once_every_page_has_a_reading_not_at_the_deadline() -> None:
    names = urls(2)
    # The first page renders slowly but its plain reading is in hand at once; the second
    # renders within the preference window.
    engine = Engine({names[0]: Script(render_s=None, plain_s=0.02), names[1]: Script(render_s=0.1)})
    reads = call(engine, names, pages=2, wait_s=5, prefer_s=0.3)
    began = clock()
    pages = await reads.read()
    took = elapsed(began)
    assert 0.3 <= took < 0.45, took
    first, second = (p.document for p in pages)
    assert first is not None and first.meta["html_source"] == "http_stand_in"
    assert first.markdown.startswith("Plain")
    assert second is not None and second.markdown.startswith("Rendered")
    plain_at, rendered_at = (p.read_s for p in pages)
    assert plain_at is not None and rendered_at is not None
    assert 0 < plain_at < rendered_at < 0.3
    await wait_until(lambda: reads.unwinding() == 0)
    assert engine.cancelled == [names[0]] and reads.unwinding() == 0


async def test_a_queued_page_uses_the_budget_at_dispatch() -> None:
    class DelayedReadSet(ReadSet):
        async def _read_page(self, page: _Page, url: str, options: ScrapeOptions) -> Document:
            await asyncio.sleep(0.03)
            return await super()._read_page(page, url, options)

    names = urls(1)
    engine = Engine({names[0]: Script()})
    now = asyncio.get_running_loop().time()
    reads = DelayedReadSet(engine, names, pages=1, deadline=now + 1, prefer_until=now + 0.25)
    (reading,) = await reads.read()
    assert reading.document is not None and reading.document.ok


@pytest.mark.slow
async def test_after_the_window_a_plain_reading_stands_in_while_another_page_renders() -> None:
    names = urls(3)
    engine = Engine(
        {
            names[0]: Script(render_s=0.35, plain_s=0.02),  # its render would come later
            names[1]: Script(render_s=0.5),  # no plain reading: the call waits for it
            names[2]: Script(render_s=0.05, plain_s=0.02),  # rendered within the window
        }
    )
    began = clock()
    pages = await call(engine, names, pages=3, wait_s=5, prefer_s=0.1).read()
    assert 0.5 <= elapsed(began) < 0.6
    words = [p.document.markdown.split()[0] for p in pages if p.document]
    assert words == ["Plain", "Rendered", "Rendered"]
    # The stand-in is taken at the window and its render stopped, not left to compete.
    assert pages[0].read_s is not None and pages[0].read_s < 0.05
    assert engine.cancelled == [names[0]]


@pytest.mark.slow
async def test_plain_readings_stand_in_before_the_deadline_for_a_page_still_rendering() -> None:
    names = urls(2)
    engine = Engine(
        {names[0]: Script(render_s=None, plain_s=0.02), names[1]: Script(render_s=None)}
    )
    began = clock()
    pages = await call(engine, names, pages=2, wait_s=1.0, prefer_s=0.2).read()
    took = elapsed(began)
    assert 1.0 - 0.05 < took < 1.05
    first, second = (p.document for p in pages)
    assert first is not None and first.meta["html_source"] == "http_stand_in"
    assert pages[0].read_s is not None and pages[0].read_s < 0.1
    assert second is not None and second.status == "error"
    await wait_until(lambda: len(engine.closed) == len(names))
    assert sorted(engine.cancelled) == sorted(engine.closed) == sorted(names)
    assert NEED_MARGIN_S < 1.0


async def test_a_read_that_lands_on_another_results_page_frees_its_slot() -> None:
    names = urls(4)

    # Keep the first read open until the redirected second read gives the third its slot.
    class RedirectEngine(Engine):
        async def _render(self, url: str, script: Script) -> Document:
            if url == names[0]:
                await wait_until(lambda: names[2] in self.started)
            return await super()._render(url, script)

    engine = RedirectEngine(
        {
            names[0]: Script(render_s=0),
            names[1]: Script(render_s=None, plain_s=0, final=names[0]),
            names[2]: Script(render_s=0),
            names[3]: Script(render_s=0),
        }
    )
    now = asyncio.get_running_loop().time()
    # Isolate replacement of a duplicate from speculative reads beside slow pages.
    reads = ReadSet(
        engine,
        names,
        pages=2,
        deadline=now + 10,
        prefer_until=now + 5,
        spares=EvidenceSparesSettings(after_s=0, pending_after_s=0),
    )
    pages = await reads.read()
    assert sorted(engine.started) == sorted(names[:3])
    assert pages[1].document is None and pages[1].copy_of == 0
    assert [p.document is not None for p in pages] == [True, False, True, False]
    assert all(p.document.ok for p in pages if p.document)
    await wait_until(lambda: reads.unwinding() == 0)
    assert engine.cancelled == engine.closed == [names[1]]


async def test_an_address_that_asks_for_what_an_earlier_one_asked_is_never_read_again() -> None:
    # A listing's likely copies (a `.md` twin) are left out before this call (result_copies.py);
    # here only a request that is the same as an earlier one is a copy.
    names = [HOST + "a/", HOST + "a/?utm_source=x", HOST + "a.md", HOST + "b/"]
    engine = Engine({url: Script() for url in names})
    pages = await call(engine, names, pages=2, wait_s=5, prefer_s=0.2).read()
    assert engine.started == [names[0], names[2]]
    assert [p.copy_of for p in pages] == [None, 0, None, None]


async def test_pages_named_in_another_order_of_a_repeated_parameter_are_both_read() -> None:
    names = [HOST + "trip?stop=Reno&stop=Boise", HOST + "trip?stop=Boise&stop=Reno"]
    engine = Engine({url: Script() for url in names})
    pages = await call(engine, names, pages=2, wait_s=5, prefer_s=0.2).read()
    assert sorted(engine.started) == sorted(names) and [p.copy_of for p in pages] == [None, None]
    assert [p.document.markdown for p in pages if p.document] == ["Rendered " + n for n in names]


async def test_a_read_is_another_pages_copy_only_where_it_landed_on_that_address() -> None:
    # A redirect to `a/` is not a landing on `a.md`, which a server can show differently.
    names = [HOST + "a", HOST + "a.md"]
    engine = Engine({names[0]: Script(final=HOST + "a/"), names[1]: Script()})
    pages = await call(engine, names, pages=2, wait_s=5, prefer_s=0.2).read()
    assert [p.copy_of for p in pages] == [None, None]
    assert all(p.document and p.document.ok for p in pages)


async def test_a_caller_that_goes_away_cancels_every_read() -> None:
    names = urls(3)
    engine = Engine({url: Script(render_s=None, plain_s=None) for url in names})
    reads = call(engine, names, pages=3, wait_s=30, prefer_s=3)
    task = asyncio.create_task(reads.read())
    await wait_until(lambda: len(engine.started) == len(names))
    assert sorted(engine.started) == sorted(names)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reads.unwinding() == 3
    await wait_until(lambda: reads.unwinding() == 0)
    assert sorted(engine.cancelled) == sorted(engine.closed) == sorted(names)
    assert reads.unwinding() == 0


async def test_a_failed_page_read_is_an_unread_source() -> None:
    class Broken(Engine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            raise RuntimeError("engine bug")

    pages = await call(Broken({}), urls(1), pages=1, wait_s=1, prefer_s=0.2).read()
    document = pages[0].document
    assert document is not None and document.block is not None
    assert document.block.kind == "error"
