"""A browser read that runs out of time is answered with the page's plain HTTP reading."""

import asyncio
import os
import sys
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from hearth.cache.store import SQLiteCache, reader_hashed
from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.browser.reader import BrowserReader
from hearth.engine.http_first.rescue import MARGIN_S, start_after
from hearth.engine.ladder.still_loading import WARNING as STILL_LOADING
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_header
from hearth.reading.request_budget import current_budget
from hearth.reading.steps import decoded
from hearth.request_context import Job, glance, request_scope
from tests.support.engine_defaults import SchemeGate
from tests.support.platform import SLOW_MACHINE
from tests.unit.engine.test_http_first_router import (
    ARTICLE,
    HOST,
    OTHER,
    Site,
    _shell,
    browser_document,
)

# The plain request is asked 50 ms into a browser read; a limit of 1.8 s leaves it 1.25 s.
RESCUE = Settings(http_first={"enabled": True}, http_rescue={"after_s": 0.05})
NO_RESCUE = Settings(http_first={"enabled": True}, http_rescue={"after_s": 0})
# The first read of a process also loads modules: GitHub's Windows machine needs longer for it.
LIMIT = 1.8 * SLOW_MACHINE
# How long a browser read lasts at least. One that must still run when the plain request starts
# also waits for that request (`outlast_the_start`): on a busy Mac 0.3 s passed before it.
BROWSER_S = 0.3 * SLOW_MACHINE
NOTE = (
    "Chrome did not finish this page in time. This is its HTML read over plain HTTP, not "
    "rendered: content that scripts draw may be missing. Call again with fresh=true to try "
    "Chrome again."
)


@pytest.fixture(autouse=True)
async def _hashed_as_by_the_daemon() -> None:
    await reader_hashed()


def busy() -> bool:
    """Whether this Mac has far more to run than it has cores.

    With a load of 19 to 94 on 12 cores (2026-12-24) replies came up to 3.8 s past their bound
    and plain readings needed more than the 1.25 s they have here. Below 18 all runs passed.
    GitHub's machines have SLOW_MACHINE for that.
    """
    return sys.platform == "darwin" and os.getloadavg()[0] > 1.5 * (os.cpu_count() or 1)


def roomy(limit: float) -> float:
    """The read's limit, three times as long on a busy Mac."""
    return 3 * limit if busy() else limit


def in_time(elapsed: float, bound: float) -> bool:
    """Whether a reply came by `bound`. A busy Mac may add 5 s, still far less than a reply
    that waits for a page or request that never ends."""
    return elapsed < bound or (busy() and elapsed < bound + 5)


def outlast_the_start(site: Site) -> None:
    """The browser read lasts BROWSER_S, and longer until the plain request has started."""
    site.delay, site.hold = BROWSER_S, site.asked


def _timeout() -> PlaywrightTimeout:
    return PlaywrightTimeout("Timeout 15000ms exceeded.")


def _refused(_: httpx.Request) -> httpx.Response:
    return httpx.Response(403, html=ARTICLE)


async def timed(engine: Engine, path: str, options: ScrapeOptions) -> tuple[Document, float]:
    started = time.monotonic()
    document = await engine.scrape(HOST + path, options)
    return document, time.monotonic() - started


def assert_rescued(document: Document) -> None:
    assert document.ok and document.tier == "direct", document.error
    assert document.meta["html_source"] == "http_rescue"
    assert document.diagnostics.warnings == ("browser_timeout",)
    assert "promotes the standby" in document.markdown
    header = render_header(document)
    assert "html via plain HTTP" in header and NOTE in header
    assert "Warnings: browser_timeout" in header
    # Not the HTTP-first line: nothing was learned about the site.
    assert "earlier pages on this site read the same" not in header


@pytest.mark.slow
async def test_a_hanging_browser_read_is_given_up_for_a_passing_plain_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.hold = asyncio.Event()  # Chrome never finishes the page
    closing = asyncio.Event()
    original_close = site._close_page

    async def close_page() -> None:
        await closing.wait()
        await original_close()

    monkeypatch.setattr(site, "_close_page", close_page)
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        limit = roomy(LIMIT)
        options = ScrapeOptions(fresh=True, timeout_s=limit)
        try:
            # A slow VM can finish a 50 ms fake close before the test resumes. Hold
            # cleanup until the answer arrives; engine.close() must then join it.
            async with asyncio.timeout(limit + 6):
                document, elapsed = await timed(engine, "/slow", options)
            assert "page closed" not in site.events
        finally:
            closing.set()
    assert_rescued(document)
    # The browser kept its time until shortly before the explicit, hard limit.
    assert limit - MARGIN_S - 0.1 < elapsed and in_time(elapsed, limit)
    assert site.requests == [HOST + "/slow"]
    assert site.events == ["render", "plain", "render cancelled", "page closed"]


@pytest.mark.parametrize("late", ["cache-write", "event-loop"])
async def test_a_delay_at_the_deadline_does_not_cost_the_reading(
    monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    # A busy disk, or a saturated machine that wakes hearth late, used up the half second
    # kept back for the reply: the reading in hand became "Read timed out" (2026-12-16).
    site = Site(monkeypatch)
    site.hold = asyncio.Event()
    write = SQLiteCache._write

    def slow(*args: Any, **kwargs: Any) -> None:
        time.sleep(1)
        write(*args, **kwargs)

    if late == "cache-write":
        monkeypatch.setattr(SQLiteCache, "_write", slow)
    limit = roomy(LIMIT)
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        if late == "event-loop":
            asyncio.get_running_loop().call_later(limit - MARGIN_S - 0.1, time.sleep, 0.8)
        options = ScrapeOptions(fresh=True, timeout_s=limit)
        document, elapsed = await timed(engine, "/slow", options)
    assert_rescued(document)
    assert in_time(elapsed, limit + 0.5)


@pytest.mark.parametrize(
    "plain_late",
    [False, pytest.param(True, marks=pytest.mark.slow)],
    ids=["answered", "answered-later"],
)
async def test_a_browser_timeout_is_answered_with_the_plain_reading(
    monkeypatch: pytest.MonkeyPatch, plain_late: bool
) -> None:
    site = Site(monkeypatch)
    outlast_the_start(site)
    site.fail = _timeout()
    if plain_late:
        # Still in flight when Chrome gives up: the rescue is waited for, within the limit.
        site.gate = asyncio.Event()
        asyncio.get_running_loop().call_later(2 * BROWSER_S, site.gate.set)
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        document, elapsed = await timed(engine, "/slow", ScrapeOptions(fresh=True))
    assert_rescued(document)
    assert in_time(elapsed, (4 if plain_late else 3.3) * BROWSER_S)
    assert site.requests == [HOST + "/slow"]


def _stable(document: Document) -> dict[str, object]:
    # Step times differ between two reads by a tenth of a second (read_steps.py): the two
    # readings are compared without them.
    stable = document.model_dump(exclude={"fetched_at", "diagnostics"}) | {
        "warnings": document.diagnostics.warnings
    }
    stable["meta"] = {k: v for k, v in document.meta.items() if k != "read_steps"}
    return stable


@pytest.mark.slow
@pytest.mark.parametrize(
    ("form", "serve"),
    [
        ("hang", _refused),
        ("hang", None),  # the plain request never answers
        ("raise", _shell),
        ("raise", _refused),
    ],
    ids=["hang-403", "hang-silent", "raise-shell", "raise-403"],
)
async def test_without_a_passing_plain_reading_the_error_is_todays(
    monkeypatch: pytest.MonkeyPatch,
    form: str,
    serve: Callable[[httpx.Request], httpx.Response] | None,
) -> None:
    # A browser that raises after 0.3 s must do so well before the limit: with 0.1 s between
    # them, a slow machine answered one of the two reads with the limit's own error.
    limit = roomy(LIMIT) if form == "raise" else 0.4
    documents = []
    for settings in (RESCUE, NO_RESCUE):
        site = Site(monkeypatch, serve)
        if serve is None:
            site.gate = asyncio.Event()
        if form == "hang":
            site.hold = asyncio.Event()
        else:
            site.delay, site.fail = BROWSER_S, _timeout()
            if settings is RESCUE:
                outlast_the_start(site)
        async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
            # No passing plain reading: the browser is given up at the caller's limit.
            options = ScrapeOptions(fresh=True, timeout_s=limit)
            document, elapsed = await timed(engine, "/slow", options)
            assert in_time(elapsed, limit + 0.2)
            if form == "raise":
                assert site.requests == ([HOST + "/slow"] if settings is RESCUE else [])
            documents.append(document)
            record = await engine.http_first.store.get(HOST)
            assert record.streak == 0 and not record.trusted
    rescued, today = documents
    assert rescued.status == "error" and rescued.block and rescued.block.kind == "timeout"
    assert _stable(rescued) == _stable(today)


async def test_a_fast_browser_read_asks_over_http_only_after_its_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.delay = 0.1
    settings = Settings(http_first={"enabled": True}, http_rescue={"after_s": 0.5})
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        document, _ = await timed(engine, "/fast", ScrapeOptions(fresh=True))
        await engine.http_first.drain()
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "browser" and "browser_timeout" not in document.diagnostics.warnings
    # The one plain request is the comparison after the reply, as without a rescue.
    assert site.events == ["render", "rendered", "plain"]
    assert record.streak == 1


@pytest.mark.parametrize(("html", "streak"), [(ARTICLE, 1), (OTHER, 0)])
async def test_a_slow_browser_read_uses_its_rescue_as_the_comparison(
    monkeypatch: pytest.MonkeyPatch, html: str, streak: int
) -> None:
    site = Site(monkeypatch, lambda _: httpx.Response(200, html=html))
    outlast_the_start(site)
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        document, _ = await timed(engine, "/slow", ScrapeOptions(fresh=True))
        await engine.http_first.drain()
        record = await engine.http_first.store.get(HOST)
    assert document.tier == "browser" and document.markdown == browser_document(HOST).markdown
    assert site.events == ["render", "plain", "rendered"]  # no second plain request
    assert record.streak == streak and not record.trusted


async def test_a_rescue_still_in_flight_never_delays_the_browsers_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    outlast_the_start(site)
    site.gate = asyncio.Event()  # the plain response waits until released
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        document, elapsed = await timed(engine, "/slow", ScrapeOptions(fresh=True))
        assert document.tier == "browser" and in_time(elapsed, 3.3 * BROWSER_S)
        assert not (await engine.http_first.store.get(HOST)).streak
        site.gate.set()
        await engine.http_first.drain()
        record = await engine.http_first.store.get(HOST)
    assert site.events == ["render", "plain", "rendered"]
    assert record.streak == 1


async def test_expired_read_returns_while_its_browser_page_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch, _shell)
    site.hold = asyncio.Event()
    closing, release = asyncio.Event(), asyncio.Event()
    original_close = site._close_page

    async def close_page() -> None:
        closing.set()
        await release.wait()
        await original_close()

    monkeypatch.setattr(site, "_close_page", close_page)
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        options = ScrapeOptions(fresh=True, timeout_s=0.5 * SLOW_MACHINE)
        request = asyncio.create_task(engine.scrape(HOST + "/slow", options))
        try:
            await asyncio.wait_for(closing.wait(), timeout=10)
            done, _ = await asyncio.wait({request}, timeout=5.5 if busy() else 0.5)
            assert request in done, "Read deadline waited for browser cleanup"
            document = request.result()
            assert document.block and document.block.kind == "timeout"
            assert decoded(document.meta)["render"] >= 0.15
            assert "page closed" not in site.events
        finally:
            release.set()
            await request
    assert "page closed" in site.events
    assert not engine.http_first._abandoned


async def test_cancelling_the_request_cancels_the_plain_request_and_leaves_no_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.hold, site.gate = asyncio.Event(), asyncio.Event()
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        before = asyncio.all_tasks()
        request = asyncio.create_task(engine.scrape(HOST + "/a", ScrapeOptions(fresh=True)))
        await asyncio.wait_for(site.asked.wait(), timeout=10)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        # Both were cancelled, and the page was closed before the cancellation completed.
        assert {"render cancelled", "page closed", "plain cancelled"} <= set(site.events)
        assert not engine.http_first._tasks and not engine.http_first._abandoned
        # Only Chrome's idle timer, which every finished operation starts, is new.
        new = asyncio.all_tasks() - before
        left = {getattr(task.get_coro(), "__qualname__", "") for task in new}
        assert left <= {"ChromeManager._close_when_idle"}


async def test_close_cancels_a_rescue_kept_as_the_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.hold, site.gate = site.asked, asyncio.Event()
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        await timed(engine, "/slow", ScrapeOptions(fresh=True))
        assert len(engine.http_first._tasks) == 1
    assert site.events[-1] == "plain cancelled"
    assert not engine.http_first._tasks and not engine.http_first._abandoned


@pytest.mark.slow
@pytest.mark.parametrize(
    "settings",
    [NO_RESCUE, Settings(http_first={"enabled": False}, http_rescue={"after_s": 0.05})],
    ids=["rescue-off", "http-first-off"],
)
async def test_switched_off_nothing_is_asked_during_the_read(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    site = Site(monkeypatch)
    site.delay, site.fail = BROWSER_S, _timeout()
    async with Engine(settings, gate=SchemeGate(), passes=None) as engine:
        failed, _ = await timed(engine, "/a", ScrapeOptions(fresh=True))
        site.fail = None
        slow, _ = await timed(engine, "/b", ScrapeOptions(fresh=True))
        await engine.http_first.drain()
    assert failed.status == "error" and failed.block and failed.block.kind == "timeout"
    assert slow.tier == "browser"
    expected = ["render", "render", "rendered"]
    assert site.events == ([*expected, "plain"] if settings.http_first.enabled else expected)


@pytest.mark.slow
async def test_crawls_evals_glances_and_rendering_options_never_rescue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    # Keep a render pending past the configured rescue start on each excluded path.
    site.delay, site.fail = 0.08, _timeout()
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        documents = []
        with request_scope("crawl"):
            documents.append(await engine.scrape(HOST + "/crawl", ScrapeOptions(fresh=True)))
        with request_scope("eval"):
            documents.append(await engine.scrape(HOST + "/eval", ScrapeOptions(fresh=True)))
        with glance():
            documents.append(await engine.scrape(HOST + "/glance", ScrapeOptions(fresh=True)))
        for path, options in (
            ("/full", ScrapeOptions(fresh=True, mode="full")),
            ("/shots", ScrapeOptions(fresh=True, screenshots=True)),
            ("/wait", ScrapeOptions(fresh=True, wait_for="main")),
            ("/frag#part", ScrapeOptions(fresh=True)),
            ("/forced", ScrapeOptions(fresh=True, browser_http=False)),
        ):
            documents.append(await engine.scrape(HOST + path, options))
    assert [document.status for document in documents] == ["error"] * 8
    assert site.requests == [] and len(site.renders) == 8


async def test_a_rescued_page_is_cached_and_fresh_tries_chrome_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = Site(monkeypatch)
    site.fail = _timeout()
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        for path in ("/a", "/b", "/c"):
            site.asked.clear()
            site.hold = site.asked  # Chrome times out after this page's plain request starts.
            assert_rescued(await engine.scrape(HOST + path, ScrapeOptions(timeout_s=10)))
        # Reading on with an offset (applied by the caller) must not pay the timeout again.
        cached = await engine.scrape(HOST + "/a", ScrapeOptions())
        assert cached.cached and cached.meta["html_source"] == "http_rescue"
        assert NOTE in render_header(cached) and render_header(cached).startswith("Cached · ")
        assert site.renders == [HOST + "/a", HOST + "/b", HOST + "/c"]
        site.hold = site.fail = None
        fresh = await engine.scrape(HOST + "/a", ScrapeOptions(fresh=True))
        forced = await engine.scrape(HOST + "/b", ScrapeOptions(browser_http=False))
    async with Engine(NO_RESCUE, gate=SchemeGate(), passes=None) as engine:
        switched_off = await engine.scrape(HOST + "/c", ScrapeOptions())
    for document in (fresh, forced, switched_off):
        assert document.tier == "browser" and not document.cached
    assert site.renders[3:] == [HOST + "/a", HOST + "/b", HOST + "/c"]


async def test_a_rescue_leaves_the_hosts_record_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(monkeypatch)
    outlast_the_start(site)
    site.fail = _timeout()
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        store = engine.http_first.store
        await store.compared(HOST + "/seed", True, 3)
        before = await store.get(HOST)
        assert_rescued(await engine.scrape(HOST + "/a", ScrapeOptions(fresh=True)))
        await engine.http_first.drain()
        assert await store.get(HOST) == before


@pytest.mark.parametrize(
    "failure",
    ["refused", "blocked", "not_found"],
)
async def test_other_browser_failures_stand_even_with_a_passing_plain_reading(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    site = Site(monkeypatch)
    outlast_the_start(site)
    if failure == "refused":
        site.fail = PlaywrightError("page.goto: net::ERR_CONNECTION_REFUSED at " + HOST)
    elif failure == "blocked":
        site.result = browser_document(HOST + "/a").model_copy(
            update={"status": "blocked", "markdown": ""}
        )
    else:
        site.browser_html = "<html><head><title>404 Not Found</title></head><body></body></html>"
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        document = await engine.scrape(HOST + "/a", ScrapeOptions(fresh=True))
        await engine.http_first.drain()
        record = await engine.http_first.store.get(HOST)
    assert not document.ok and document.meta.get("html_source") != "http_rescue"
    assert site.requests == [HOST + "/a"]  # the rescue was asked, and not used
    assert record.streak == 0


@pytest.mark.parametrize(("job", "asked_in_line"), [("batch", False), ("scrape", True)])
async def test_a_batch_page_waiting_in_line_is_not_asked_over_plain_http(
    monkeypatch: pytest.MonkeyPatch, job: Job, asked_in_line: bool
) -> None:
    # A batch page's time stops in the line for its host, so it cannot run out there; a single
    # read's does not. Once the page is being read, both ask.
    site = Site(monkeypatch)
    site.delay = BROWSER_S
    browser = BrowserReader.read
    in_line: list[str] = []

    async def queued(*args: Any, **kwargs: Any) -> ScrapeResult:
        budget = current_budget.get()
        assert budget is not None
        with budget.reader_queue():
            await asyncio.sleep(4 * RESCUE.http_rescue.after_s)
        in_line.extend(site.requests)
        return await browser(*args, **kwargs)

    monkeypatch.setattr(BrowserReader, "read", queued)
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        with request_scope(job):
            document, _ = await timed(engine, "/queued", ScrapeOptions(fresh=True))
        await engine.http_first.drain()
    assert document.tier == "browser"
    assert bool(in_line) is asked_in_line
    assert site.requests == [HOST + "/queued"]


def test_a_short_limit_starts_the_plain_request_sooner() -> None:
    assert start_after(8, 30) == 8  # an ordinary read: unchanged
    assert start_after(8, 6) == pytest.approx(2.4)  # a page read for `evidence`
    assert start_after(0.05, 30) == 0.05
    assert start_after(8, -1) == 0


@pytest.mark.slow
async def test_with_the_default_start_a_short_limit_is_still_rescued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The default start is 8 s into a read; a read with 3 s of its own would never get there.
    limit = roomy(3 * SLOW_MACHINE)
    site = Site(monkeypatch)
    site.hold = asyncio.Event()
    async with Engine(
        Settings(http_first={"enabled": True}), gate=SchemeGate(), passes=None
    ) as engine:
        options = ScrapeOptions(fresh=True, timeout_s=limit)
        document, elapsed = await timed(engine, "/slow", options)
    assert_rescued(document)
    assert limit - MARGIN_S - 0.1 < elapsed and in_time(elapsed, limit)


@pytest.mark.parametrize("passing", [True, False], ids=["plain-passes", "plain-refused"])
async def test_a_page_read_as_it_stood_gives_way_to_a_passing_plain_reading(
    monkeypatch: pytest.MonkeyPatch, passing: bool
) -> None:
    # Chrome's time ran out with text on screen (still_loading.py). Before, such a read
    # timed out and the rescue answered; it still does. Without one, the page as it stood is
    # the reply instead of an error.
    site = Site(monkeypatch, None if passing else _refused)
    outlast_the_start(site)
    partial = browser_document(HOST + "/slow")
    site.result = partial.model_copy(
        update={
            "diagnostics": partial.diagnostics.model_copy(update={"warnings": (STILL_LOADING,)})
        }
    )
    async with Engine(RESCUE, gate=SchemeGate(), passes=None) as engine:
        document, _ = await timed(engine, "/slow", ScrapeOptions(fresh=True))
    if passing:
        assert_rescued(document)
    else:
        assert document.tier == "browser" and STILL_LOADING in document.diagnostics.warnings
    assert site.requests == [HOST + "/slow"]
