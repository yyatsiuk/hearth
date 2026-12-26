"""Read a URL in the engine's Chrome and run HTTP-first browser comparisons."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from playwright.async_api import CDPSession, Page, ProxySettings

from hearth.config import Settings
from hearth.egress.bridge import ProxyBridge
from hearth.egress.context import routing_active
from hearth.engine.browser.ad_hosts import listed_hosts
from hearth.engine.browser.ad_notice import ad_block_notice
from hearth.engine.browser.attachments import PendingAttachments
from hearth.engine.browser.driver import ChromeManager
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.page_read import OpenPage, SnapshotHook, read_page
from hearth.engine.browser.pass_use import PassUse
from hearth.engine.browser.queue import BrowserQueue
from hearth.engine.ladder.finishing_reads import FinishingReads
from hearth.engine.ladder.still_loading import reserve_s
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.ports import Gatekeeper
from hearth.raw_resource import RawResource
from hearth.reading.early_answer import holding_tab
from hearth.reading.request_budget import (
    RequestBudget,
    check_host_pause,
    current_budget,
    request_deadline,
)
from hearth.request_context import current_job, glancing, host_place, original_redirect

if TYPE_CHECKING:
    from hearth.registry import PageReadings

log = logging.getLogger(__name__)


class BrowserReader:
    def __init__(  # noqa: PLR0913 - the engine owns the shared resources and supplies the hooks
        self,
        settings: Settings,
        gate: Gatekeeper,
        chrome: ChromeManager,
        attachments: PendingAttachments,
        passes: PassUse,
        *,
        passes_fit: bool,
        observe_session: Callable[[CDPSession | None, str], PageReadings | None],
        before_snapshot: SnapshotHook,
        finishing: FinishingReads | None = None,
    ) -> None:
        self._settings = settings
        self._gate = gate
        self._chrome = chrome
        self._attachments = attachments
        self._passes = passes
        self._passes_fit = passes_fit
        self._observe_session = observe_session
        self._before_snapshot = before_snapshot
        self._queue = BrowserQueue(finishing)

    @property
    def ad_hosts(self) -> frozenset[str]:
        """Each page gets the current list and keeps it for that navigation."""
        return listed_hosts() if self._settings.ad_blocking.enabled else frozenset()

    async def read(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        *,
        use_passes: bool = False,
        prefetched: RawResource | None = None,
    ) -> ScrapeResult:
        # Before reserving Chrome, check the navigation that would contact this host.
        # A prefetched response is already in hand; any subsequent hop checks at dispatch.
        if prefetched is None:
            check_host_pause(self._gate, url, deadline)
        attempt = partial(
            self._attempt,
            url,
            options,
            deadline,
            use_passes=use_passes,
            prefetched=prefetched,
        )
        result = await attempt(ad_hosts=self.ad_hosts)
        if original_redirect.get() is not None or ad_block_notice(result.document) is None:
            return result
        # The page answered its refused ads by withholding its text: that thin reading is a
        # wall, not the page. Read it once more with every request, within the same deadline;
        # that reading is the reply (docs/DESIGN.md section 5, Ad hosts).
        log.info("Ad-block notice instead of the page; reading it again with ads")
        retried = await attempt(ad_hosts=frozenset())
        document = retried.document.model_copy(
            update={"meta": {**retried.document.meta, "ad_block_notice": "read again with ads"}}
        )
        return replace(retried, document=document)

    async def _attempt(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        *,
        use_passes: bool,
        prefetched: RawResource | None,
        ad_hosts: frozenset[str],
    ) -> ScrapeResult:
        budget = current_budget.get()
        host = (urlsplit(url).hostname or "").rstrip(".")
        async with (
            self._navigation_tab(host if prefetched is None else "", options) as (
                page,
                proxy,
                release_turn,
            ),
            BrowserFetch(
                page,
                self._gate,
                url,
                budget=budget,
                proxy=proxy,
                abort=partial(self._chrome.abort, page.context.browser),
                attachments=self._attachments,
                prefetched=prefetched,
                ad_hosts=ad_hosts,
                release_turn=release_turn,
            ) as reader,
        ):
            # A pass was made from this machine's own address in real Chrome; a relayed or
            # headless read can differ. The local pinning relay on a direct route keeps it here.
            if use_passes and self._passes_fit and not routing_active(self._gate):
                used = await self._passes.apply(page.context, url)
                if used:  # A signed-in file is read whole or not at all, and never held.
                    reader.unfinished = None
            else:
                used = ()
            observed = (
                self._observe_session(reader.session, url)
                if not used and original_redirect.get() is None
                else None
            )
            if budget:
                budget.check_browser_start()
            result = await read_page(
                OpenPage(page, reader, url, options, deadline),
                settle_settings=self._settings.settle,
                before_snapshot=self._before_snapshot,
                public=not used,
                observed=observed,
            )
            block = result.document.block
            if block and block.kind == "not_rendered":
                # An exception elsewhere on a readable page does not invalidate the reading.
                errors = await page.page_errors(filter="since-navigation")
                if errors and (message := " ".join(str(errors[0]).split())[:240]):
                    block = block.model_copy(
                        update={"evidence": f"{block.evidence} Page script: {message}"}
                    )
                    result = replace(
                        result, document=result.document.model_copy(update={"block": block})
                    )
            if observed and result.snapshot:
                document = await observed.enrich(
                    result.document, result.snapshot, request_deadline(deadline)
                )
                result = replace(result, document=document)
            if (
                prefetched
                and reader.rendered_prefetch
                and result.document.final_url == prefetched.final_url
            ):
                document = result.document.model_copy(
                    update={
                        "meta": {
                            **result.document.meta,
                            "html_source": "http_rendered",
                            "public_http": "true",
                        }
                    }
                )
                result = replace(result, document=document, raw=prefetched if document.ok else None)
            if used:
                settled = await self._passes.settle(page.context, used, url, result.document)
                result = replace(result, document=settled)
            return result

    @asynccontextmanager
    async def _navigation_tab(
        self, host: str, options: ScrapeOptions
    ) -> AsyncIterator[tuple[Page, ProxyBridge, Callable[[], None] | None]]:
        batch = current_job.get() == "batch"
        search = glancing.get() and original_redirect.get() is None
        queued = bool(host and (batch or search))
        # A search's pages share a fixed deadline. Let them wait for the gate in
        # prepared tabs, keeping one tab free for a different host. Batch and ranked
        # reads keep their ordered handoff at network admission.
        prepare = queued and search and not batch and host_place.get() is None
        # A plain scrape has no turn: it waits for the host's pacing in its own tab. Eight
        # of them for one host held all eight tabs, and a read of another host timed out
        # without a request. It takes a permit in the search's room, so a host never holds
        # the last tab; the gate still admits its requests in the order they arrive.
        standalone = bool(host) and not queued
        async with (
            self._queue.tab_room(host, self._chrome.settings.max_tabs)
            if prepare or standalone
            else nullcontext(),
            self._queue.turn(host) if queued else nullcontext() as handoff,
        ):
            budget = current_budget.get()
            if (
                prepare
                and budget
                and asyncio.get_running_loop().time()
                >= budget.deadline - reserve_s(options.budget_s)
            ):
                budget.timing.no_time_to_navigate = True
                raise TimeoutError("Read timed out")
            async with self.page() as (page, proxy):
                if prepare and handoff:
                    handoff()
                    yield page, proxy, None
                else:
                    yield page, proxy, handoff

    async def compare(self, url: str, options: ScrapeOptions) -> Document:
        """A browser read outside any request: an HTTP-first spot check."""
        async with (
            self._chrome.operation(),
            RequestBudget(options.budget_s, exclude_queue=False) as budget,
        ):
            return (await self.read(url, options, budget.deadline)).document

    @asynccontextmanager
    async def page(self) -> AsyncIterator[tuple[Page, ProxyBridge]]:
        # The relay connects to the admitted IP. Even a direct read must not let Chrome
        # resolve the name again between policy admission and opening the socket.
        direct_only = original_redirect.get() is not None or not routing_active(self._gate)
        async with ProxyBridge(self._gate, direct_only=direct_only) as bridge:
            config = bridge.proxy
            proxy = ProxySettings(
                server=config["server"],
                username=config["username"],
                password=config["password"],
                bypass=config["bypass"],
            )
            async with self._chrome.page(proxy=proxy) as page:
                with holding_tab():
                    yield page, bridge
