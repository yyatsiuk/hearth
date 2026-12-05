"""Read an eligible open or archived copy within the original deadline."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from urllib.parse import urlsplit

from hearth.config import Settings
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.fetch import FetchContext, no_browser
from hearth.engine.archive import routes
from hearth.engine.direct.client import DirectClient
from hearth.engine.direct.public_html_http import refused_public_http
from hearth.engine.ladder.public import PublicLadder
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.ports import Admission, Gatekeeper
from hearth.reading.request_budget import request_deadline
from hearth.request_context import copies_allowed, copy_host_scope, current_job

log = logging.getLogger(__name__)
# Time kept back from a copy route so the original result can still be returned.
RECOVERY_MARGIN_S = 0.5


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

    async def read(
        self, url: str, options: ScrapeOptions, deadline: float, failed: ScrapeResult
    ) -> ScrapeResult:
        """Read an open or archived copy instead; any failure of the route keeps `failed`."""
        settings = self.settings.recovery
        # A crawl mirrors the live site and an eval measures the reader: copies mislead both.
        # A deep search reads pages only to order them, within seconds, and marks them.
        if (
            current_job.get() in {"crawl", "eval"}
            or not copies_allowed.get()
            or not routes.eligible(failed.document, settings)
        ):
            return failed
        admission = await self.gate.allows(url)
        # A host rule against second attempts or fallbacks covers copies from elsewhere too.
        if not (admission.allowed and admission.retry_on_block and admission.fallback):
            return failed
        if not await self._may_disclose(url, failed.document):
            return failed
        # One budget: a copy is read inside the read's own deadline, and not started when
        # too little of it is left (docs/DESIGN.md section 5, One budget).
        ends = request_deadline(deadline) - RECOVERY_MARGIN_S
        if ends - time.monotonic() < settings.min_time_s:
            return replace(failed, document=routes.skipped(failed.document))
        context = FetchContext(
            url, self.direct, self.gate, no_browser, self.settings, ends, self.endpoints
        )

        async def lookup(endpoint: str) -> bytes:
            return (await context.fetch(endpoint)).body

        async def read(copy_url: str) -> Document:
            verdict = await self.gate.allows(copy_url)
            if not verdict.allowed:
                raise PermissionError(verdict.reason or "Denied by policy")
            return (await self.public.read(copy_url, options, ends, False)).document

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
                async with asyncio.timeout_at(ends):
                    found = await routes.recover(url, failed.document, lookup, read, settings)
        except TimeoutError:
            log.info("No copy was read before the deadline")
            return failed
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
