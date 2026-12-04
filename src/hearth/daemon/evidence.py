"""`/v1/evidence-read`: an evidence call's page reads, ended by its deadline or its caller.

docs/DESIGN.md section 10, Evidence for a question. The deadline counts from when the
daemon received the call (the request log middleware notes it before the browser lease is
taken), so time spent queued is inside it. A caller that goes away (its connection closes)
ends the reads at once, as the deadline does; nothing of the call keeps a Chrome page, a
plain request or a place in a host's queue.
"""

import asyncio
import logging
from contextvars import copy_context
from functools import partial

from fastapi import FastAPI, Request

from hearth.answers.evidence.read_set import PageRead, ReadSet, _Page
from hearth.config import EvidenceEnoughSettings, EvidenceSparesSettings, Settings
from hearth.connected_browser.after_check import AfterCheck
from hearth.connected_browser.service import After, ConnectedBrowser
from hearth.engine.http_first.stand_in import SOURCE
from hearth.engine.ladder.signed_in import (
    BulkAfterCheck,
    SignedIn,
    after_check,
    noted,
    signed_in_scope,
)
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import ScrapeEngine
from hearth.reading.focus import named_pdf_query
from hearth.reading.journal import page_read
from hearth.text.links import clean_url
from hearth.tools.requests import (
    ENOUGH_HEADER,
    SPARES_HEADER,
    EvidencePage,
    EvidenceRead,
    EvidenceReadRequest,
)

log = logging.getLogger(__name__)
# The reply is assembled, serialised and sent within this much of the caller's wait.
REPLY_S = 0.25
# A call's given-up work (pages closing) still running this long after its reply is logged.
CHECK_AFTER_S = 1.0
NAMED_ATTEMPTS = 2


class _NamedPages:
    """Give one call two serial attempts through the connected profile."""

    def __init__(self, browser: ConnectedBrowser) -> None:
        self._browser = browser
        self.gate = browser.gate
        self._attempts = 0
        self._lock = asyncio.Lock()

    def status(self) -> dict[str, object]:
        return self._browser.status()

    async def scrape(
        self, url: str, options: ScrapeOptions, *, automatic: bool, after: After = "login"
    ) -> Document:
        # AfterCheck may decline a page, or prefer the public text after making an attempt.
        # Count calls at the browser boundary; the connected service owns its hourly limits.
        self._attempts += 1
        return await self._browser.scrape(url, options, automatic=automatic, after=after)

    async def __call__(
        self, requested: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> Document:
        """Keep support for engines that return a document without running the ladder."""
        if isinstance(check := after_check.get(), BulkAfterCheck) and check.in_ladder:
            return public
        url = clean_url(requested)
        if url is None:
            return public
        outcome = await self._attempt(requested, url, options, public, deadline)
        if outcome is None or outcome.document is None:
            return noted(public, outcome)
        connected = outcome.document
        diagnostics = connected.diagnostics.model_copy(
            update={"attempts": public.diagnostics.attempts + connected.diagnostics.attempts}
        )
        return connected.model_copy(update={"diagnostics": diagnostics})

    async def before_copy(
        self, page: _Page, url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        # Keep the public result if ReadSet gives up this page during its optional retry.
        page.public, page.public_at = public, page.call.clock()
        page.call.changed.set()
        return await self._attempt(page.url, url, options, public, min(deadline, page.deadline))

    async def _attempt(
        self, requested: str, url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        async with self._lock:
            if (
                self._attempts >= NAMED_ATTEMPTS
                or not self.gate.settings.connected_any_site.enabled
            ):
                return None
            return await AfterCheck(self, requested)(url, options, public, deadline)


class _NamedReadSet(ReadSet):
    """Scope the hook to each named page, keeping discovered evidence on ReadSet."""

    async def _read_page(self, page: _Page, url: str, options: ScrapeOptions) -> Document:
        named = self._after_public
        assert isinstance(named, _NamedPages)
        with (
            signed_in_scope(BulkAfterCheck(partial(named.before_copy, page))),
            page_read(url) as read,
        ):
            return read.returned(await super()._read_page(page, url, options))


def register(app: FastAPI, engine: ScrapeEngine, gate: PolicyGate) -> None:
    @app.post("/v1/evidence-read")
    async def evidence_read(body: EvidenceReadRequest, request: Request) -> EvidenceRead:
        return await run(
            engine,
            gate.settings,
            body,
            request,
            spares=_spares(request, gate),
            enough=_enough(request, gate),
        )


async def run(  # noqa: PLR0913 - services and per-call read policy
    engine: ScrapeEngine,
    settings: Settings,
    body: EvidenceReadRequest,
    request: Request,
    *,
    spares: EvidenceSparesSettings,
    enough: EvidenceEnoughSettings | None,
    connected: ConnectedBrowser | None = None,
    question: str | None = None,
) -> EvidenceRead:
    loop = asyncio.get_running_loop()
    # This page-only call includes the queue wait. /v1/evidence starts its read budget
    # when its search completes (evidence_answer.py).
    received: float = getattr(request.state, "received", None) or loop.time()
    read_set = _NamedReadSet if connected is not None else ReadSet
    reads = read_set(
        engine,
        body.urls,
        pages=body.pages,
        table_query=question,
        deadline=received + body.wait_s - REPLY_S,
        prefer_until=received + settings.evidence.prefer_render_s,
        spares=spares,
        enough=enough,
        after_public=_NamedPages(connected) if connected is not None else None,
        named=body.named,
    )
    context = copy_context()
    context.run(named_pdf_query.set, question is not None)
    reading = asyncio.create_task(reads.read(), context=context)
    gone = asyncio.ensure_future(_disconnected(request))
    try:
        await asyncio.wait({reading, gone}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        gone.cancel()
        if not reading.done():
            # The caller went away (or this request was cancelled): stop every read.
            reading.cancel()
            await asyncio.wait({reading})
    elapsed_ms = int((loop.time() - received) * 1000)
    if reading.cancelled():
        request.state.log_fields = {"tier": "evidence", "status": "cancelled"}
        return EvidenceRead(pages=(), elapsed_ms=elapsed_ms)
    pages = reading.result()
    request.state.log_fields = {**_log_fields(pages, reads.unwinding()), **reads.counts()}
    loop.call_later(CHECK_AFTER_S, _check, reads)
    return EvidenceRead(pages=tuple(map(_page, pages)), elapsed_ms=elapsed_ms)


def _spares(request: Request, gate: PolicyGate) -> EvidenceSparesSettings:
    """The call's spares; none for a client that quotes only the first five readings."""
    if request.headers.get(SPARES_HEADER) == "1":
        return gate.settings.evidence_spares
    return EvidenceSparesSettings(extra=0)


def _enough(request: Request, gate: PolicyGate) -> EvidenceEnoughSettings | None:
    """When the call has read enough; None (`pages` readings) for a client that has not
    asked for an earlier reply."""
    if request.headers.get(ENOUGH_HEADER) == "1":
        return gate.settings.evidence_enough
    return None


async def _disconnected(request: Request) -> None:
    """Returns when the caller's connection closes; the body was read before the handler."""
    while (await request.receive())["type"] != "http.disconnect":
        pass


def _page(read: PageRead) -> EvidencePage:
    return EvidencePage(
        url=read.url,
        document=read.document,
        copy_of=read.copy_of,
        read_ms=None if read.read_s is None else int(read.read_s * 1000),
    )


def _log_fields(pages: tuple[PageRead, ...], unwinding: int) -> dict[str, object]:
    documents = [page.document for page in pages if page.document is not None]
    read = [document for document in documents if document.ok]
    return {
        "tier": "evidence",
        "status": "ok" if read else "error",
        "words": sum(document.stats.words for document in read),
        "cached": bool(documents) and all(document.cached for document in documents),
        "pages": len(documents),
        "pages_read": len(read),
        "stand_ins": sum(d.meta.get("html_source") == SOURCE for d in read),
        "copies": sum(page.copy_of is not None for page in pages),
        "unwinding": unwinding,
    }


def _check(reads: ReadSet) -> None:
    if left := reads.unwinding():
        log.warning({"operation": "diagnostic", "event": "evidence_work_left", "count": left})
