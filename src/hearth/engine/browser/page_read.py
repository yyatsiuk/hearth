"""Navigate, settle and capture one page within its read deadline."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from playwright.async_api import Error, Page

from hearth.config import SettleSettings, paths
from hearth.engine.browser.diagrams import svg_labels
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.navigation_check import PendingCheck, navigate
from hearth.engine.browser.settle import settle
from hearth.engine.browser.shots import capture_shots, render_shots
from hearth.engine.browser.tables import capture_table_rows
from hearth.engine.direct.resources import from_raw
from hearth.engine.direct.served_html import read_served
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.ladder.refusal_exit import read_at_once
from hearth.engine.ladder.still_loading import Late, in_time, read_as_it_stands, reserve_s
from hearth.engine.result import ScrapeResult
from hearth.engine.snapshot.page import capture
from hearth.models import ScrapeOptions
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


async def read_page(  # noqa: PLR0912, PLR0913, PLR0915 - ordered navigation, capture, checks
    page: Page,
    reader: BrowserFetch,
    url: str,
    options: ScrapeOptions,
    deadline: float,
    *,
    settle_settings: SettleSettings,
    before_snapshot: SnapshotHook,
    public: bool,
    observed: PageReadings | None,
) -> ScrapeResult:
    budget = current_budget.get()
    navigation_start = budget.active_s if budget else time.monotonic()
    response = None
    # Kept back to capture the page as it stands when its time runs out (still_loading.py).
    reserve = reserve_s(options.budget_s)
    try:
        timeout_ms = (
            0
            if budget and budget.exclude_queue
            else max(1, (request_deadline(deadline) - time.monotonic()) * 1000)
        )
        response = await in_time(
            navigate(page, reader, url, options, timeout_ms),
            lambda: request_deadline(deadline),
            reserve,
        )
    except Late:
        return await as_it_stands(page, reader, url, options, deadline, navigation_start)
    except Error as exc:
        if failure := (
            reader.failure or reader.connection_refusal(exc) or reader.client_block(exc)
        ):
            raise failure from exc
        if reader.raw is None:
            raise
    reader.navigation_done()
    navigation_ms = int(
        ((budget.active_s if budget else time.monotonic()) - navigation_start) * 1000
    )
    if isinstance(response, PendingCheck):
        return ScrapeResult(response.observed(reader, navigation_ms), response.snapshot)
    if reader.raw:
        document = reader.original_refusal() or await asyncio.to_thread(
            from_raw,
            reader.raw,
            deadline=request_deadline(deadline),
            first_page=options.first_page,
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
    if (refusal := await read_at_once(page, reader, url, response, options)) is not None:
        # The response is itself the refusal: nothing to wait out (refusal_exit.py).
        return ScrapeResult(refusal.observed(reader, navigation_ms), refusal.snapshot)
    for attempt in range(2):
        try:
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
                ),
            )
            if original_redirect.get() is None:
                await before_snapshot(
                    page, url, request_deadline(deadline), public=public, observed=observed
                )
            snapshot_start = time.monotonic()
            remaining_ms = (request_deadline(deadline) - time.monotonic()) * 1000
            diagrams = await svg_labels(page, page.url, remaining_ms / 4)
            snapshot = await capture(
                page,
                url,
                response,
                seen_visible=settled.visible_nodes,
                observed_articles=settled.articles,
                numbers=settled.numbers,
                diagrams=diagrams,
            )
            snapshot = await capture_table_rows(
                page,
                snapshot,
                settle_settings,
                request_deadline(deadline),
                enabled=public and not glancing.get(),
            )
            snapshot_ms = int((time.monotonic() - snapshot_start) * 1000)
            break
        except Error as exc:
            # A client-side navigation can replace the DOM during settling (CSDN eval).
            if attempt or "Execution context was destroyed" not in str(exc):
                raise
            log.debug("Document navigated while settling; observing the replacement")
            await page.wait_for_load_state(
                "domcontentloaded",
                timeout=max(1, (request_deadline(deadline) - time.monotonic()) * 1000),
            )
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
    extraction_ms = int((time.monotonic() - extraction_start) * 1000)
    document = document.model_copy(
        update={
            "meta": {**document.meta, **reader.ad_block.meta()},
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
                    + settled.growth.warnings(document.stats.words),
                }
            ),
        }
    )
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
