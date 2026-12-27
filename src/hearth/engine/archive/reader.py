"""Read an eligible open or archived copy within the original deadline."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Coroutine
from dataclasses import replace
from typing import Any
from urllib.parse import urlsplit

from hearth.cache.recovery import site_says_gone
from hearth.config import Settings
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.fetch import FetchContext, no_browser
from hearth.engine.archive import routes, wayback
from hearth.engine.archive.beside import CopyBeside, RecoveryEnd
from hearth.engine.direct.client import DirectClient
from hearth.engine.direct.public_html_http import refused_public_http
from hearth.engine.http_first.checks import CopyUnreachable
from hearth.engine.ladder.public import PublicLadder
from hearth.engine.ladder.signed_in import SignedIn
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.ports import Admission, Gatekeeper
from hearth.reading.request_budget import request_deadline
from hearth.request_context import (
    CopyWait,
    copies_allowed,
    copy_host_scope,
    copy_wait,
    current_job,
    standing_in,
    text_only_scope,
)

log = logging.getLogger(__name__)
# Time kept back from a copy route so the original result can still be returned.
RECOVERY_MARGIN_S = 0.5
# On a missing page whose copy its call did not wait for; for that reply only, never cached.
NOT_AWAITED = SignedIn(
    warning="copy_not_awaited",
    step="`scrape` of this address alone looks for an archived copy.",
)


class CopyReader:
    def __init__(
        self,
        *,
        settings: Settings,
        gate: Gatekeeper,
        direct: DirectClient,
        endpoints: EndpointCooldown,
        public: PublicLadder,
    ) -> None:
        self.settings = settings
        self.gate = gate
        self.direct = direct
        self.endpoints = endpoints
        self.public = public
        # Searches given up and still closing their connection or tab.
        self._ending: set[asyncio.Task[ScrapeResult]] = set()

    def reserve_for(self, failed: Document) -> float:
        """The time a copy route needs after the recovery browser, when one can follow.

        A refusal is certain and a copy is cheap: a Broadway Direct read spent its recovery's
        whole limit on a check that never cleared and had no time left for one (2026-11-26).
        """
        settings = self.settings.recovery
        if (
            current_job.get() in {"crawl", "eval"}
            or not copies_allowed.get()
            or not routes.eligible(failed, settings)
            or not routes.secret_free(failed.url)
        ):
            return 0.0
        return settings.min_time_s + RECOVERY_MARGIN_S

    def beside(
        self, url: str, options: ScrapeOptions, deadline: float, failed: ScrapeResult
    ) -> CopyBeside | None:
        """Begin the search of `read` while the recovery browser runs; None if it would not."""
        if standing_in.get() is not None or not routes.eligible(
            failed.document, self.settings.recovery
        ):
            return None

        async def search(ends: float, recovery: RecoveryEnd) -> ScrapeResult:
            if not await self._may_look(url, failed.document):
                return failed
            return await self._search(url, options, ends, failed, recovery)

        return CopyBeside(search, deadline, failed)

    def leave(self, task: asyncio.Task[ScrapeResult]) -> None:
        """Give up a search nobody waits for; its connection closes behind the reply."""
        if not task.done():
            task.cancel()
            self._ending.add(task)
            task.add_done_callback(self._ending.discard)
        elif not task.cancelled() and (error := task.exception()) is not None:
            log.info("A search for a copy failed (%s)", type(error).__name__)

    async def _may_look(self, url: str, failed: Document) -> bool:
        # A crawl mirrors the live site and an eval measures the reader: copies mislead both.
        # A deep search reads pages only to order them, within seconds, and marks them.
        if (
            current_job.get() in {"crawl", "eval"}
            or not copies_allowed.get()
            or not routes.eligible(failed, self.settings.recovery)
        ):
            return False
        admission = await self.gate.allows(url)
        # A host rule against second attempts or fallbacks covers copies from elsewhere too.
        if not (admission.allowed and admission.retry_on_block and admission.fallback):
            return False
        return await self._may_disclose(url, failed)

    async def after_recovery(
        self,
        beside: CopyBeside,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        failed: ScrapeResult,
    ) -> ScrapeResult:
        """The result of the search begun by `beside`, or a new one for another verdict."""
        if not beside.answers_for(failed.document):
            return await self.read(url, options, deadline, failed)
        # Asked again: the rules may have changed while the recovery ran.
        if not await self._may_look(url, failed.document):
            return failed
        return await beside.after(failed)

    async def read(
        self, url: str, options: ScrapeOptions, deadline: float, failed: ScrapeResult
    ) -> ScrapeResult:
        """Read an open or archived copy instead; any failure of the route keeps `failed`."""
        if not await self._may_look(url, failed.document):
            return failed
        gone = site_says_gone(failed.document)
        # The site has answered, so the other pages of the call do not wait for a copy. In
        # `evidence` one of about 90 missing pages came back as one, no answer rested on it,
        # and each held its call 6 s at the median (2026-12-23).
        if gone and standing_in.get() is not None:
            return replace(failed, note=NOT_AWAITED)
        # A refused page in `evidence`: about 185 such reads brought 2 copies, both of one page,
        # and no answer held a figure found only in them (2026-12-23). Its reply stays as it is.
        refused = standing_in.get() is not None and routes.only_a_copy_answers(failed.document)
        if (gone or refused) and (wait := copy_wait.get()) is not None:
            left = replace(failed, note=NOT_AWAITED) if gone else failed
            return await self._while_wanted(
                wait, self._search(url, options, deadline, failed), left
            )
        return await self._search(url, options, deadline, failed)

    async def _while_wanted(
        self, wait: CopyWait, search: Coroutine[Any, Any, ScrapeResult], left: ScrapeResult
    ) -> ScrapeResult:
        """The search's result, or `left` once its call waits for nothing but such searches."""
        task = asyncio.create_task(search)
        with wait.searching() as unwanted:
            leave = asyncio.create_task(unwanted.wait())
            try:
                await asyncio.wait({task, leave}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                leave.cancel()
                self.leave(task)
        return task.result() if task.done() else left

    async def _search(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        failed: ScrapeResult,
        recovery: RecoveryEnd | None = None,
    ) -> ScrapeResult:
        settings = self.settings.recovery
        # One budget: a copy is read inside the read's own deadline, and not started when
        # too little of it is left (docs/DESIGN.md section 5, One budget).
        ends = request_deadline(deadline) - RECOVERY_MARGIN_S
        if ends - time.monotonic() < settings.min_time_s:
            return replace(failed, document=routes.skipped(failed.document))
        context = FetchContext(
            url, self.direct, self.gate, no_browser, self.settings, ends, self.endpoints
        )
        limit = asyncio.timeout_at(ends)

        lookup_s = () if recovery is None else (routes.LOOKUP_BESIDE_S,)
        unanswered = False

        async def lookup(endpoint: str) -> bytes:
            nonlocal unanswered
            try:
                return (await context.fetch(endpoint)).body
            except BaseException as error:  # a lookup's own limit cancels it
                # Once the recovery is over, a search begun only then would have met the same.
                if recovery is not None and not recovery.reached:
                    unanswered |= routes.unanswered(endpoint, error)
                raise

        async def read(copy_url: str) -> Document:
            nonlocal unanswered
            verdict = await self.gate.allows(copy_url)
            if not verdict.allowed:
                raise PermissionError(verdict.reason or "Denied by policy")
            stored = wayback.snapshot_of(copy_url) is not None  # else an open copy of a paper
            # The archive answers for its own HTML in one request. Chrome also asks it for every
            # script and image of the copy, waits for them, and many come back as errors.
            if stored:
                try:
                    plain = await self.public.http_first.stored_copy(copy_url, options, ends)
                except CopyUnreachable:
                    if recovery is not None and not recovery.reached:
                        unanswered = True
                        raise
                    log.info("An archived copy goes to the browser: no answer over plain HTTP")
                    plain = None
                if plain is not None:
                    return plain
            left = ends
            if recovery is not None:
                # The clock stops for this wait: the recovery may have queued for its place.
                limit.reschedule(None)
                left = await recovery.wait() - RECOVERY_MARGIN_S
                limit.reschedule(left)
            with text_only_scope(stored and not (options.include_images or options.screenshots)):
                return (await self.public.read(copy_url, options, left, False)).document

        refused_urls = (
            (url, failed.document.final_url) if refused_public_http(failed.document) else ()
        )
        excluded_hosts = frozenset(
            host.rstrip(".").removeprefix("www.")
            for origin in refused_urls
            if (host := urlsplit(origin).hostname)
        )
        try:
            with copy_host_scope(excluded_hosts):
                async with limit:
                    found = await routes.recover(
                        url, failed.document, lookup, read, settings, *lookup_s
                    )
        except TimeoutError:
            log.info("No copy was read before the deadline")
            return failed
        if found is None and unanswered and recovery is not None:
            # The archive refuses every connection for a while after many requests, or is slow.
            # By the end of the recovery it may answer, as it could when it was first asked then.
            return await self._search(url, options, await recovery.wait(), failed)
        # The copy's snapshot cannot replay as the original page, so no artifacts travel.
        return failed if found is None else ScrapeResult(found)

    async def _may_disclose(self, url: str, failed: Document) -> bool:
        """Whether `url` may be sent to OpenAlex or the Internet Archive.

        The same rule as the paid fallback: only public addresses, judged by the production
        gate (a test double without that judgement never discloses). A host that no longer
        resolves cannot be shown public, so its name must be one the public web could hold.
        """
        if not routes.secret_free(url):
            return False
        judge = getattr(self.gate, "allows_fallback", None)
        if judge is None:
            return False
        if routes.gone_by_dns(failed):
            return routes.public_name(urlsplit(url).hostname or "")
        # A redirect target can impose a stricter disclosure policy than the requested URL.
        if (
            refused_public_http(failed)
            and failed.final_url != url
            and (
                not routes.secret_free(failed.final_url)
                or not (await judge(failed.final_url)).allowed
            )
        ):
            return False
        verdict: Admission = await judge(url)
        return verdict.allowed
