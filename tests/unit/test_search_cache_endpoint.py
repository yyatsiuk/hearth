"""A cached listing belongs to the search service that answered it."""

from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import SearchSettings
from hearth.models import SearchOptions, SearchResponse, SearchResult
from hearth.search.client import SearxngClient
from hearth.search.health import status as search_status

QUERY = "cobalt transport"
OPTIONS = SearchOptions(max_results=1, engines="one")
ALPHA, BETA = "http://alpha.example:8081", "http://beta.example:8081"


def service(asked: list[str]) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        host = request.url.host.split(".")[0]
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": f"https://{host}.test/guide", "title": QUERY, "engines": ["one"]}
                ]
            },
        )

    return httpx.MockTransport(answer)


def client(url: str, cache: SQLiteCache, asked: list[str]) -> SearxngClient:
    settings = SearchSettings(searxng_url=url, min_interval_s=0)
    return SearxngClient(settings, cache=cache, transport=service(asked))


async def test_changing_the_search_service_does_not_serve_the_old_services_listing(
    tmp_path: Path,
) -> None:
    cache, asked = SQLiteCache(tmp_path / "cache.db"), []
    try:
        old = client(ALPHA, cache, asked)
        try:
            first = await old.search(QUERY, OPTIONS)
            assert not first.cached and first.results[0].url == "https://alpha.test/guide"
            assert (await old.search(QUERY, OPTIONS)).cached
        finally:
            await old.close()
        new = client(BETA, cache, asked)
        try:
            moved = await new.search(QUERY, OPTIONS)
            assert not moved.cached and moved.results[0].url == "https://beta.test/guide"
            assert (await new.search(QUERY, OPTIONS)).cached
        finally:
            await new.close()
        assert asked == ["alpha.example", "beta.example"]
        # Going back finds the listing its own service left.
        back = client(ALPHA, cache, asked)
        try:
            again = await back.search(QUERY, OPTIONS)
            assert again.cached and again.results[0].url == "https://alpha.test/guide"
        finally:
            await back.close()
    finally:
        await cache.close()


async def test_the_same_service_written_another_way_shares_its_listings(tmp_path: Path) -> None:
    cache, asked = SQLiteCache(tmp_path / "cache.db"), []
    try:
        plain, slash = client(ALPHA, cache, asked), client(ALPHA.upper() + "/", cache, asked)
        try:
            await plain.search(QUERY, OPTIONS)
            assert (await slash.search(QUERY, OPTIONS)).cached
        finally:
            await plain.close()
            await slash.close()
        assert asked == ["alpha.example"]
    finally:
        await cache.close()


@pytest.mark.parametrize(("stored", "asked"), [(ALPHA, BETA), (ALPHA, None), (None, ALPHA)])
async def test_a_listing_is_kept_for_the_endpoint_it_was_stored_for(
    tmp_path: Path, stored: str | None, asked: str | None
) -> None:
    cache = SQLiteCache(tmp_path / "cache.db")
    listing = SearchResponse(query=QUERY, results=(SearchResult(url="https://a.test", title="a"),))
    try:
        await cache.put_search(QUERY, OPTIONS, listing, status_of=search_status, endpoint=stored)
        assert await cache.get_search(QUERY, OPTIONS, endpoint=stored)
        assert await cache.get_search(QUERY, OPTIONS, endpoint=asked) is None
    finally:
        await cache.close()
