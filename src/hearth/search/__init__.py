"""SearXNG search, honest health reporting and optional engine-backed page reads."""

import asyncio
import logging
import time
from collections.abc import Callable

import httpx
from pydantic import ValidationError

from hearth.cache import SQLiteCache
from hearth.config import SearchSettings
from hearth.daemon.http import BoundedTransport
from hearth.models import EngineHealth, SearchOptions, SearchResponse
from hearth.ports import ScrapeEngine
from hearth.search.parsing import ConfigPayload, SearchPayload, normalize_results, routed_options

logger = logging.getLogger(__name__)
BATCH_TIMEOUT_S = 110.0


class SearxngClient:
    def __init__(
        self,
        settings: SearchSettings | None = None,
        *,
        engine: ScrapeEngine | None = None,
        cache: SQLiteCache | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings or SearchSettings()
        self._engine, self._cache, self._clock = engine, cache, clock
        self._http = httpx.AsyncClient(
            base_url=self.settings.searxng_url.rstrip("/"),
            timeout=self.settings.timeout_s,
            headers={"X-Forwarded-For": "127.0.0.1"},
            transport=BoundedTransport(transport or httpx.AsyncHTTPTransport(trust_env=False)),
            follow_redirects=False,
            trust_env=False,
        )
        self._config: ConfigPayload | None = None
        self._config_at = float("-inf")
        self._config_lock = asyncio.Lock()
        self._query_lock = asyncio.Lock()
        self._query_slots = asyncio.Semaphore(2)
        self._last_query = float("-inf")

    async def close(self) -> None:
        await self._http.aclose()

    async def enabled_engines(
        self, categories: str | None = None, *, fresh: bool = False
    ) -> tuple[str, ...]:
        async with self._config_lock:
            if fresh or self._config is None or self._clock() - self._config_at >= 600:
                async with self._query_slots:
                    response = await self._http.get("/config")
                response.raise_for_status()
                self._config = ConfigPayload.model_validate(response.json())
                self._config_at = self._clock()
        selected = set((categories or "general").split(","))
        return tuple(
            e.name
            for e in self._config.engines
            if e.enabled and not e.disabled and selected.intersection(e.categories)
        )

    async def search(
        self, query: str, options: SearchOptions | None = None, *, fresh: bool = False
    ) -> SearchResponse:
        options = routed_options(query, options or SearchOptions(), self.settings.cjk_engines)
        if self._cache and not fresh:
            cached = await self._cache.get_search(query, options)
            if cached is not None:
                return cached
        requested: tuple[str, ...] = ()
        warnings: tuple[str, ...] = ()
        try:
            if options.engines:
                requested = tuple(
                    dict.fromkeys(e.strip() for e in options.engines.split(",") if e.strip())
                )
            else:
                requested = await self.enabled_engines(options.categories)
            payload = await self._search_payload(query, options)
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            logger.warning(
                {
                    "operation": "diagnostic",
                    "event": "search_backend_failed",
                    "reason": type(exc).__name__,
                }
            )
            warning = (
                "Search backend connection failed. Start it with docker compose up -d "
                "in the hearth repository; check search.searxng_url."
                if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                else "Search backend returned an invalid or failed response "
                f"({type(exc).__name__}); "
                "check the backend response and engine health."
            )
            return SearchResponse(
                query=query,
                engines=tuple(
                    EngineHealth(name=name, ok=False, reason=type(exc).__name__)
                    for name in requested
                ),
                warnings=(warning,),
            )
        failed = dict(payload.unresponsive_engines)
        if not requested:
            warnings = ("Engine inventory is empty; search health is unknown.",)
        names = tuple(dict.fromkeys((*requested, *failed)))
        health = tuple(
            EngineHealth(name=name, ok=name not in failed, reason=failed.get(name))
            for name in names
        )
        results = normalize_results(payload, options.max_results, options.site)
        if options.scrape_top:
            if self._engine is None:
                warnings += ("scrape_top requires a configured scrape engine.",)
            else:
                tasks = [
                    asyncio.create_task(self._engine.scrape(r.url))
                    for r in results[: options.scrape_top]
                ]
                try:
                    documents = await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                results = tuple(
                    r.model_copy(update={"document": documents[i]}) if i < len(documents) else r
                    for i, r in enumerate(results)
                )
        response = SearchResponse(query=query, results=results, engines=health, warnings=warnings)
        if self._cache and not fresh:
            await self._cache.put_search(query, options, response)
        return response

    async def batch_search(
        self, queries: tuple[str, ...], options: SearchOptions | None = None
    ) -> tuple[SearchResponse, ...]:
        tasks = [
            asyncio.create_task(self._batch_item(index, query, options))
            for index, query in enumerate(queries)
        ]
        try:
            done, pending = await asyncio.wait(tasks, timeout=BATCH_TIMEOUT_S)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            return tuple(
                task.result()
                if task in done
                else SearchResponse(query=query, warnings=("Batch search timed out.",))
                for query, task in zip(queries, tasks, strict=True)
            )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _batch_item(
        self, index: int, query: str, options: SearchOptions | None
    ) -> SearchResponse:
        try:
            return await self.search(query, options)
        except Exception as exc:
            # Keep query text and exception details out of daemon logs.
            logger.error(
                {
                    "operation": "search",
                    "event": "batch_item_failed",
                    "index": index,
                    "reason": type(exc).__name__,
                }
            )
            return SearchResponse(
                query=query,
                warnings=(f"Search query failed ({type(exc).__name__}); check daemon logs.",),
            )

    async def _search_payload(self, query: str, options: SearchOptions) -> SearchPayload:
        params = {
            "format": "json",
            "q": f"site:{options.site} {query}" if options.site else query,
            "pageno": "1",
        }
        optional = {
            "language": options.lang,
            "time_range": options.time_range,
            "categories": options.categories,
            "engines": options.engines,
        }
        params.update({name: value for name, value in optional.items() if value is not None})
        # Slots and start spacing are shared by all callers of the daemon-owned client.
        async with self._query_slots:
            async with self._query_lock:
                delay = self.settings.min_interval_s - (self._clock() - self._last_query)
                if delay > 0:
                    await asyncio.sleep(delay)
                self._last_query = self._clock()
            response = await self._http.get("/search", params=params)
        response.raise_for_status()
        return SearchPayload.model_validate(response.json())
