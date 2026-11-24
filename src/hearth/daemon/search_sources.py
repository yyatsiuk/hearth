"""Add optional publisher records to the same search used by search and evidence."""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime

import httpx

from hearth.engine.adapters import official, official_sec
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.fetch import FetchContext
from hearth.engine.adapters.official_sec_query import FilingQuery, filing_query
from hearth.engine.adapters.official_urls import target
from hearth.engine.direct import DirectClient, RawResource
from hearth.evidence_official import with_companion, with_primary
from hearth.models import SearchOptions, SearchResponse, SearchResult
from hearth.policy import PolicyGate
from hearth.search.parsing import on_site

log = logging.getLogger(__name__)
# How long a finished search waits for the filing. The lookup is two or three paced reads of
# one host: cold it took 0.5, 1.3, 1.6, 1.8, 1.9, 1.9 and 2.2 s (2026-11-24, seven issuers and
# periods). At 0.85 s the filing lost the race whenever the engines answered within about a
# second or from cache, so the same query listed it on one call and not on the next.
_GRACE_S = 2.5
_LOOKUP_S = 4.0
# The same windows the engines apply to a time filter, to the day.
_WINDOW_DAYS = {"day": 1, "week": 7, "month": 31, "year": 366}


def _today() -> date:
    return datetime.now(UTC).date()


async def _no_browser(url: str) -> RawResource:
    raise ValueError("Search publisher lookups read only native data endpoints")


class SearchSources:
    def __init__(
        self,
        gate: PolicyGate,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        today: Callable[[], date] = _today,
    ) -> None:
        self._gate = gate
        self._today = today
        self._direct = DirectClient(gate, transport=transport)
        self._cooldown = EndpointCooldown()
        self._confirmed: dict[
            tuple[official_sec.FilingMatches, int, int | None], tuple[float, SearchResult]
        ] = {}
        self._lookups: set[asyncio.Task[SearchResult | None]] = set()

    async def close(self) -> None:
        pending = tuple(self._lookups)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self._direct.close()

    async def __call__(
        self, query: str, options: SearchOptions, search: Awaitable[SearchResponse]
    ) -> SearchResponse:
        # Preserve filters, including engine syntax such as an inline site restriction.
        if options.lang or options.categories or re.search(r"\b\w+:", query):
            return await search
        filing = filing_query(query)
        if filing is None:
            return with_companion(await search, options, primary=True)
        if options.site and not on_site(filing.issuer_url, options.site):
            return await search

        lookup = asyncio.create_task(self._filing(filing))
        self._lookups.add(lookup)
        lookup.add_done_callback(self._lookups.discard)
        try:
            response = await search
            done, _ = await asyncio.wait({lookup}, timeout=_GRACE_S)
            source = lookup.result() if done else None
            if source is None or not self._in_range(source, options):
                return response
            return with_primary(response, options, source)
        finally:
            if not lookup.done():
                lookup.cancel()

    def _in_range(self, source: SearchResult, options: SearchOptions) -> bool:
        """A time filter admits the record only when it was filed inside the window."""
        if options.time_range is None:
            return True
        try:
            filed = date.fromisoformat(source.published or "")
        except ValueError:
            return False
        return 0 <= (self._today() - filed).days <= _WINDOW_DAYS[options.time_range]

    async def _filing(self, query: FilingQuery) -> SearchResult | None:
        url = query.issuer_url
        record = target(url)
        if record is None or record.kind not in {"issuer", "sec"}:
            return None
        ctx = FetchContext(
            url,
            self._direct,
            self._gate,
            _no_browser,
            self._gate.settings,
            time.monotonic() + _LOOKUP_S,
            self._cooldown,
        )
        try:
            async with asyncio.timeout(_LOOKUP_S):
                if not (await self._gate.allows(url)).allowed:
                    return None
                if await official.read(ctx, record) != "official":
                    return None
                source = await self._from_submissions(ctx, query)
                if source is not None and (await self._gate.allows(source.url)).allowed:
                    return source
        except Exception as exc:
            log.info("Search filing lookup unavailable: %s", type(exc).__name__)
        return None

    async def _from_submissions(self, ctx: FetchContext, query: FilingQuery) -> SearchResult | None:
        raw = ctx.resources[-1]
        issuer = target(raw.url)
        if issuer is None or issuer.kind != "sec":
            return None
        directory = ctx.resources[0].body if len(ctx.resources) == 2 else None
        matches = await asyncio.to_thread(
            official_sec.filing_matches, query, issuer, raw.body, directory
        )
        if matches is None:
            return None
        if matches.labels is None:
            return matches.result(query, None)

        # The issuer and submissions are fresh. Reuse a successful FY check only
        # while every candidate accession, form, date and document still agrees.
        key = (matches, query.year, query.quarter)
        if (cached := self._confirmed.get(key)) and time.monotonic() < cached[0]:
            return cached[1]
        if await official.read(ctx, matches.labels) != "official":
            return None
        source = await asyncio.to_thread(matches.result, query, ctx.resources[-1].body)
        if source is not None:
            if len(self._confirmed) >= 64:
                self._confirmed.pop(next(iter(self._confirmed)))
            expires = time.monotonic() + self._gate.settings.cache.ttl_search_s
            self._confirmed[key] = (expires, source)
        return source
