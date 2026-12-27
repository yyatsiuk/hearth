"""Navigate, settle and capture one page within its read deadline."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Protocol

from playwright.async_api import Error, Page, Response

from hearth.config import SettleSettings, paths
from hearth.egress.browser_errors import browser_error_label
from hearth.engine.browser.diagrams import svg_labels
from hearth.engine.browser.early_reading import answering_early
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.late_text import (
    LateText,
    behind_window,
    only_a_frame,
    thin,
    without_text,
)
from hearth.engine.browser.navigation_check import PendingCheck, navigate
from hearth.engine.browser.open_items import read_closed_items
from hearth.engine.browser.replaced_page import PageKeptReloading, observe_replaced
from hearth.engine.browser.settle import SettleResult, settle
from hearth.engine.browser.shots import capture_shots, render_shots
from hearth.engine.browser.tables import capture_table_rows
from hearth.engine.detect.check_window import behind_check
from hearth.engine.direct.resources import from_raw
from hearth.engine.direct.served_html import read_served
from hearth.engine.direct.unfinished import Piece, whole_or_part
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.document.outside_text import with_outside_text
from hearth.engine.extract.page_completeness import AWAITING_DATA
from hearth.engine.ladder.refusal_exit import read_at_once
from hearth.engine.ladder.still_loading import Late, in_time, read_as_it_stands, reserve_s
from hearth.engine.result import ScrapeResult
from hearth.engine.snapshot.editor_lines import join_editor_lines
from hearth.engine.snapshot.page import PageSnapshot, capture
from hearth.engine.snapshot.split_grid import join_split_rows
from hearth.engine.snapshot.word_buttons import read_word_buttons
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource
from hearth.reading.request_budget import current_budget, request_deadline
from hearth.reading.steps import timed
from hearth.request_context import glancing, original_redirect

if TYPE_CHECKING:
    from hearth.registry import PageReadings

log = logging.getLogger(__name__)


class SnapshotHook(Protocol):
    async def __call__(
        self,
        page: Page,
        url: str,
        deadline: float,
        /,
        *,
        public: bool,
        observed: PageReadings | None,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class OpenPage:
    """The tab, its network observer and the request they serve."""

    page: Page
    reader: BrowserFetch
    url: str
    options: ScrapeOptions
    deadline: float


@dataclass(frozen=True, slots=True)
class _Reading:
    document: Document
    snapshot: PageSnapshot
    captured_at: float
    shown: int | None = None  # characters on the page just before the capture


async def read_page(
    opened: OpenPage,
    *,
    settle_settings: SettleSettings,
    before_snapshot: SnapshotHook,
    public: bool,
    observed: PageReadings | None,
) -> ScrapeResult:
    navigation = await _navigate_with_reserve(opened)
    if isinstance(navigation, ScrapeResult):
        return navigation
    response, navigation_ms, reserve = navigation
    ordinary = await _early_result(opened, response, navigation_ms, public)
    if isinstance(ordinary, ScrapeResult):
        return ordinary

    async def read_once() -> _Reading:
        settled, snapshot, snapshot_ms = await _capture_settled_page(
            opened, ordinary, reserve, settle_settings, before_snapshot, public, observed
        )
        captured_at = time.monotonic() - snapshot_ms / 1000
        document, snapshot = await _extract_observed_page(
            opened, settled, snapshot, navigation_ms, snapshot_ms, public
        )
        return _Reading(document, snapshot, captured_at, settled.shown)

    try:
        reading = await read_once()
    except PageKeptReloading:
        # A check or refusal that reloads itself is reported as that, not as a reload.
        refusal = await read_at_once(opened.page, opened.reader, opened.url, None, opened.options)
        if refusal is None:
            raise
        return ScrapeResult(refusal.observed(opened.reader, navigation_ms), refusal.snapshot)
    if _may_fill(reading.document) and not glancing.get():
        reading = await _with_late_text(opened, reading, reserve, settle_settings.max_s, read_once)
    return await _finish_page(opened, ordinary, reading.snapshot, reading.document)


def _may_fill(document: Document) -> bool:
    return without_text(document) or thin(document)


async def _with_late_text(
    opened: OpenPage,
    empty: _Reading,
    reserve: float,
    max_s: float,
    read_once: Callable[[], Awaitable[_Reading]],
) -> _Reading:
    """The page as it is once its own text came, else the empty reading (late_text.py)."""
    reader = opened.reader
    late = LateText(opened.page, reader.activity, reader.own_data, max_s)
    reading = empty

    def deadline() -> float:
        return request_deadline(opened.deadline) - reserve

    def came(document: Document) -> Callable[[float, Callable[[], float]], Awaitable[bool]]:
        if only_a_frame(document):
            return partial(late.filled, shown=reading.shown)
        if thin(document):
            return late.data_came
        return late.quieted if behind_window(document) else late.came

    try:
        while _may_fill(reading.document) and await timed(
            "settling", came(reading.document)(reading.captured_at, deadline)
        ):
            log.debug("Text may have come after an empty reading; reading the open page again")
            reading = await read_once()
            late.read_again()
    except (Error, TimeoutError) as exc:
        # The first reading is still a true account of what the page showed.
        label = browser_error_label(exc)
        log.info("Second look at an empty page failed (%s)", label)
        return empty
    # The frame that was read stays the answer when the page shows a wall or an error after it.
    return reading if reading.document.ok or not empty.document.ok else empty


async def _navigate_with_reserve(
    opened: OpenPage,
) -> ScrapeResult | tuple[Response | PendingCheck | None, int, float]:
    page, reader, url = opened.page, opened.reader, opened.url
    options, deadline = opened.options, opened.deadline
    budget = current_budget.get()
    navigation_start = budget.active_s if budget else time.monotonic()
    # Kept back to capture the page as it stands when its time runs out (still_loading.py).
    reserve = reserve_s(options.budget_s)
    try:
        response = await _navigate_for_file(opened, reserve)
    except Late:
        return await as_it_stands(page, reader, url, options, deadline, navigation_start)
    reader.navigation_done()
    navigation_ms = int(
        ((budget.active_s if budget else time.monotonic()) - navigation_start) * 1000
    )
    return response, navigation_ms, reserve


async def _navigate_for_file(opened: OpenPage, reserve: float) -> Response | PendingCheck | None:
    """Navigate once; for a PDF that does not arrive in time, again for a part of it."""
    reader = opened.reader
    if reader.unfinished is None:
        return await _navigate_once(opened, reserve)
    response: Response | PendingCheck | None = None
    reader.download_latest_s = reserve + 0.05  # The navigation itself is given up at `reserve`.

    async def ask(piece: Piece | None) -> RawResource | None:
        nonlocal response
        reader.ask_for(piece)
        try:
            # Of a tab that was to bring the end of a file there is nothing to capture.
            ends = piece is not None and piece.only
            response = await _navigate_once(opened, 0.0 if ends else reserve)
        except Late:
            if piece is not None and piece.only:
                raise TimeoutError("Read timed out") from None
            raise
        if reader.raw is None and reader.response and reader.response[0] == 416:
            status, headers = reader.response
            return RawResource(opened.url, opened.url, status, headers, b"", datetime.now(UTC))
        return reader.raw

    reader.raw = await whole_or_part(reader.unfinished, opened.url, ask)
    return response


async def _navigate_once(opened: OpenPage, reserve: float) -> Response | PendingCheck | None:
    page, reader, url = opened.page, opened.reader, opened.url
    options, deadline = opened.options, opened.deadline
    budget = current_budget.get()
    try:
        timeout_ms = (
            0
            if budget and budget.exclude_queue
            else max(1, (request_deadline(deadline) - time.monotonic()) * 1000)
        )
        return await in_time(
            navigate(page, reader, url, options, timeout_ms),
            lambda: request_deadline(deadline),
            reserve,
        )
    except Error as exc:
        if failure := (
            reader.failure or reader.connection_refusal(exc) or reader.client_block(exc)
        ):
            raise failure from exc
        if reader.raw is None:
            raise
        return None


async def _early_result(
    opened: OpenPage, response: Response | PendingCheck | None, navigation_ms: int, public: bool
) -> ScrapeResult | Response | None:
    reader, options = opened.reader, opened.options
    if isinstance(response, PendingCheck):
        return ScrapeResult(response.observed(reader, navigation_ms), response.snapshot)
    if reader.raw:
        document = reader.original_refusal() or await asyncio.to_thread(
            from_raw,
            reader.raw,
            deadline=request_deadline(opened.deadline),
            first_page=options.first_page,
            keep=public,
        )
        if document is not None:
            reader.observe(document)
            if not public and document.meta.get("workbook"):
                # Use the bytes in this call only when the browser carried a pass.
                document = document.model_copy(
                    update={"meta": {**document.meta, "workbook": "session"}}
                )
            return ScrapeResult(document.model_copy(update={"tier": "browser"}), raw=reader.raw)
        raise ValueError("HTML attachment cannot be rendered without a page navigation")
    if (
        refusal := await read_at_once(opened.page, reader, opened.url, response, options)
    ) is not None:
        # The response is itself the refusal: nothing to wait out (refusal_exit.py).
        return ScrapeResult(refusal.observed(reader, navigation_ms), refusal.snapshot)
    return response


async def _capture_settled_page(
    opened: OpenPage,
    response: Response | None,
    reserve: float,
    settle_settings: SettleSettings,
    before_snapshot: SnapshotHook,
    public: bool,
    observed: PageReadings | None,
) -> tuple[SettleResult, PageSnapshot, int]:
    observe = partial(
        _observe_once, opened, response, reserve, settle_settings, before_snapshot, public, observed
    )
    return await observe_replaced(
        opened.page,
        observe,
        lambda: request_deadline(opened.deadline),
        lambda: opened.reader.response[0] if opened.reader.response else None,
    )


async def _observe_once(
    opened: OpenPage,
    response: Response | None,
    reserve: float,
    settle_settings: SettleSettings,
    before_snapshot: SnapshotHook,
    public: bool,
    observed: PageReadings | None,
) -> tuple[SettleResult, PageSnapshot, int]:
    page, reader, url = opened.page, opened.reader, opened.url
    options, deadline = opened.options, opened.deadline
    # A travel page's own response reader completes its reading; such a page is not shown early.
    async with answering_early(opened, response, public=public and observed is None):
        settled = await timed(
            "settling",
            settle(
                page,
                settle_settings,
                # Leave time to capture the observed shell if it stays pending.
                deadline=max(time.monotonic(), request_deadline(deadline) - reserve),
                wait_for=options.wait_for,
                mode=options.mode,
                glance=glancing.get(),
                data_pending=reader.data_pending,
                only_external_data=reader.only_external_data,
            ),
        )
    if original_redirect.get() is None:
        await before_snapshot(
            page, url, request_deadline(deadline), public=public, observed=observed
        )
    snapshot_start = time.monotonic()
    remaining_ms = (request_deadline(deadline) - time.monotonic()) * 1000
    diagrams = await svg_labels(page, page.url, remaining_ms / 4)
    # A fetch still running at capture may change the text after our snapshot. This
    # rules out a trust comparison even when the page has no recognized placeholder.
    if reader.data_pending():
        settled = replace(settled, pending_at_capture=True)
    take = partial(
        capture,
        page,
        url,
        response,
        seen_visible=settled.visible_nodes,
        observed_articles=settled.articles,
        numbers=settled.numbers,
        diagrams=diagrams,
    )
    snapshot = await take()
    took = time.monotonic() - snapshot_start
    with_rows = await capture_table_rows(
        page,
        snapshot,
        settle_settings,
        request_deadline(deadline),
        enabled=public and not glancing.get(),
    )
    if not glancing.get():
        # Last: from the first click on the tab may only read. A second capture would not hold
        # the rows a table gave up while it was scrolled.
        with_rows, unread = await read_closed_items(
            page,
            reader,
            with_rows,
            take,
            request_deadline(deadline),
            took=took,
            may_click=public and with_rows is snapshot,
        )
        settled = replace(settled, unread_items=unread)
    snapshot_ms = int((time.monotonic() - snapshot_start) * 1000)
    whole = read_word_buttons(join_editor_lines(join_split_rows(with_rows)))
    return settled, whole, snapshot_ms


async def _extract_observed_page(
    opened: OpenPage,
    settled: SettleResult,
    snapshot: PageSnapshot,
    navigation_ms: int,
    snapshot_ms: int,
    public: bool,
) -> tuple[Document, PageSnapshot]:
    reader, options = opened.reader, opened.options
    if reader.failure:
        raise reader.failure
    if reader.response:
        snapshot = await asyncio.to_thread(
            replace, snapshot, http_status=reader.response[0], headers=reader.response[1]
        )
    extraction_start = time.monotonic()
    document = await asyncio.to_thread(
        from_snapshot,
        snapshot,
        options,
        settled.elapsed_ms - settled.scroll_ms,
        page_hooks=public,
    )
    document = await asyncio.to_thread(behind_check, document, snapshot)
    if time.monotonic() < request_deadline(opened.deadline) - 1:
        document = await asyncio.to_thread(
            with_outside_text, document, options, partial(from_snapshot, snapshot)
        )
    extraction_ms = int((time.monotonic() - extraction_start) * 1000)
    document = document.model_copy(
        update={
            "meta": {
                **document.meta,
                **reader.ad_block.meta(),
                **({"pending_page_data": "true"} if settled.pending_at_capture else {}),
            },
            "diagnostics": document.diagnostics.model_copy(
                update={
                    "navigation_ms": navigation_ms,
                    "scroll_ms": settled.scroll_ms,
                    "snapshot_ms": snapshot_ms,
                    "extraction_ms": extraction_ms,
                    "closed_child_targets": reader.closed_child_targets,
                    "connected_ip_version": reader.connected_ip_version,
                    "warnings": document.diagnostics.warnings
                    + (("virtualized_content_limit",) if settled.articles.truncated else ())
                    + settled.growth.warnings(document.stats.words)
                    # Marked incomplete, so that the reading neither earns a host trust nor
                    # passes for a finished page (http_first.comparable, the cache lifetime).
                    + ((AWAITING_DATA,) if settled.awaiting_data else ())
                    + ((settled.unread_items,) if settled.unread_items else ()),
                }
            ),
        }
    )
    return document, snapshot


async def _finish_page(
    opened: OpenPage, response: Response | None, snapshot: PageSnapshot, document: Document
) -> ScrapeResult:
    page, reader, url = opened.page, opened.reader, opened.url
    options, deadline = opened.options, opened.deadline
    # The page's scripts drew an error screen over a response that held the page
    # (article-medium-airbnb): read that response (served_html.py).
    # Chrome already holds the body; 3 s bounds a renderer that does not answer.
    seconds = min(3.0, request_deadline(deadline) - time.monotonic() - 0.5)
    served = (
        await read_served(response, snapshot, document, options, seconds)
        if response is not None and original_redirect.get() is None
        else None
    )
    if served is not None:
        document = served[0]
    if options.screenshots:
        budget_s = (request_deadline(deadline) - time.monotonic()) / 2
        shots = await capture_shots(page, url, paths().home, budget_s)
        document = document.model_copy(update={"markdown": document.markdown + render_shots(shots)})
    reader.observe(document)
    return ScrapeResult(document, snapshot, raw=served[1] if served else None)


async def as_it_stands(
    page: Page,
    reader: BrowserFetch,
    url: str,
    options: ScrapeOptions,
    deadline: float,
    navigation_start: float,
) -> ScrapeResult:
    """The deadline nears and the page is still loading: read it as it is now."""
    reader.navigation_done()
    budget = current_budget.get()
    navigation_ms = int(
        ((budget.active_s if budget else time.monotonic()) - navigation_start) * 1000
    )
    document, snapshot = await read_as_it_stands(
        page, reader, url, options, lambda: request_deadline(deadline)
    )
    # It did not finish in time: its host is paced as after a timeout.
    reader.ran_out_of_time()
    diagnostics = document.diagnostics.model_copy(update={"navigation_ms": navigation_ms})
    return ScrapeResult(document.model_copy(update={"diagnostics": diagnostics}), snapshot)
