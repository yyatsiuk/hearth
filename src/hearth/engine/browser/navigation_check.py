"""Recognize a rendered, interactive check when a deferred script holds DOMContentLoaded."""

import asyncio
import logging
from dataclasses import dataclass, replace

from playwright.async_api import Error, Page, Response

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.detect.checks import passable
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import PageSnapshot, capture
from hearth.models import Document, ScrapeOptions
from hearth.policy.throttle import asks_to_wait
from hearth.request_context import map_landing

log = logging.getLogger(__name__)

# This cheap screen only decides whether to take a snapshot. The ordinary detector must
# confirm the wall. An automatic "checking your browser" page still gets its normal wait.
_INTERACTIVE = r"""() => {
    if (!document.querySelector('form,button,[role="button"],iframe')) return false;
    const text = document.body?.innerText || '';
    const action =
        /\b(?:press|click|activate|tap|select)\b.{0,60}\b(?:button|hold|human|continue|proceed)\b/i;
    return text.length < 1800 && action.test(text);
}"""


@dataclass(frozen=True, slots=True)
class PendingCheck:
    document: Document
    snapshot: PageSnapshot

    def observed(self, reader: BrowserFetch, elapsed_ms: int) -> Document:
        reader.observe(self.document)
        diagnostics = self.document.diagnostics.model_copy(
            update={
                "navigation_ms": elapsed_ms,
                "connected_ip_version": reader.connected_ip_version,
            }
        )
        return self.document.model_copy(update={"diagnostics": diagnostics})


async def _inspect(
    page: Page, reader: BrowserFetch, url: str, options: ScrapeOptions
) -> PendingCheck | None:
    try:
        handle = await page.wait_for_function(_INTERACTIVE, polling=400, timeout=0)
        await handle.dispose()
        if reader.failure or reader.raw or not reader.response:
            return None
        snapshot = await capture(page, url)
        status, headers = reader.response
        snapshot = replace(snapshot, http_status=status, headers=headers)
        waits = asks_to_wait(status, snapshot.headers.get("retry-after"), snapshot.headers)
        if snapshot.final_url != page.url or waits:
            return None
        doc = await asyncio.to_thread(from_snapshot, snapshot, options)
        if passable(doc) and (
            doc.meta.get("check_prompt") or (doc.block and doc.block.kind == "perimeterx")
        ):
            return PendingCheck(doc, snapshot)
    except (Error, ValueError) as exc:
        # Observation is optional. The real navigation still reports its own outcome.
        label = browser_error_label(exc)
        log.debug("Cannot inspect the pending document (%s)", label)
    return None


async def navigate(
    page: Page, reader: BrowserFetch, url: str, options: ScrapeOptions, timeout_ms: float
) -> Response | PendingCheck | None:
    loading = asyncio.create_task(page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms))
    probe: asyncio.Task[PendingCheck | None] | None = None
    try:
        # Fast navigations take the original path. After the ordinary load grace, observe
        # without extending the deadline or waiting for network-idle.
        if not (await asyncio.wait({loading}, timeout=2.5))[0]:
            probe = asyncio.create_task(_inspect(page, reader, url, options))
            await asyncio.wait((loading, probe), return_when=asyncio.FIRST_COMPLETED)
            if not loading.done() and (found := probe.result()) and reader.failure is None:
                return found
        response = await loading
        if response is not None and reader.raw is None and (report := map_landing.get()):
            report(url, response.url)
        return response
    finally:
        loading.cancel()
        if probe is not None:
            probe.cancel()
            await asyncio.gather(probe, return_exceptions=True)
        await asyncio.gather(loading, return_exceptions=True)
