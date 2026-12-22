"""A response that says `Cache-Control: no-store` is read for the call that asked and kept nowhere.

RFC 9111 section 5.2.2.5. hearth's cache is a private cache, so `private` does not stop it, and
`no-cache` and `max-age=0` ask for revalidation, which hearth answers with its own lifetimes and
`fresh` (docs/DESIGN.md section 5): only `no-store` is honoured.

These are the rules for what is kept on disk, so the engine here holds no page open in memory
(test_open_pages.py).
"""

from pathlib import Path

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import CacheSettings, Settings
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.models import ScrapeOptions
from hearth.reading.focus import focused
from tests.support.engine_defaults import SchemeGate

TEXT = "https://example.org/version.txt"
CSV = "https://example.org/scores.csv"


class Site:
    def __init__(self, cache_control: str | None) -> None:
        self.requests = 0
        self.cache_control = cache_control

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        csv = request.url.path.endswith(".csv")
        headers = {"content-type": "text/csv" if csv else "text/plain"}
        if self.cache_control is not None:
            headers["cache-control"] = self.cache_control
        body = (
            f"City,Score,Year\nDenver,{self.requests},2025\nBoston,50,2025\n"
            if csv
            else f"The current version number is {self.requests}."
        )
        return httpx.Response(200, text=body, headers=headers)


def engine_for(site: Site, path: Path) -> Engine:
    gate = SchemeGate()
    return Engine(
        Settings(cache=CacheSettings(open_page_s=0)),
        cache=SQLiteCache(path / "cache.db"),
        gate=gate,
        direct=DirectClient(gate, transport=httpx.MockTransport(site)),
    )


async def numbers(engine: Engine, url: str, plan: tuple[bool, ...]) -> list[str]:
    options = ScrapeOptions(fallback=False)
    return [
        (await engine.scrape(url, options.model_copy(update={"fresh": fresh}))).markdown
        for fresh in plan
    ]


@pytest.mark.parametrize("directive", ["no-store", "No-Store, max-age=600", "private, no-store"])
async def test_a_text_file_marked_no_store_is_read_again_every_time(
    tmp_path: Path, directive: str
) -> None:
    site = Site(directive)
    async with engine_for(site, tmp_path) as engine:
        read = [await engine.scrape(TEXT, ScrapeOptions(fallback=False)) for _ in range(3)]
    assert [document.cached for document in read] == [False, False, False]
    assert [document.markdown[-2] for document in read] == ["1", "2", "3"]
    assert site.requests == 3


async def test_a_no_store_text_file_does_not_survive_a_restart(tmp_path: Path) -> None:
    site = Site("no-store")
    async with engine_for(site, tmp_path) as engine:
        assert not (await engine.scrape(TEXT, ScrapeOptions(fallback=False))).cached
    async with engine_for(site, tmp_path) as restarted:
        again = await restarted.scrape(TEXT, ScrapeOptions(fallback=False))
    assert not again.cached and again.markdown.endswith("2.")


@pytest.mark.parametrize("directive", [None, "private", "no-cache", "max-age=0", "must-revalidate"])
async def test_the_other_directives_do_not_stop_hearth_from_keeping_a_read(
    tmp_path: Path, directive: str | None
) -> None:
    site = Site(directive)
    async with engine_for(site, tmp_path) as engine:
        first = await engine.scrape(TEXT, ScrapeOptions(fallback=False))
        second = await engine.scrape(TEXT, ScrapeOptions(fallback=False))
    assert not first.cached and second.cached and second.markdown == first.markdown
    assert site.requests == 1


async def test_a_fresh_no_store_read_drops_the_copy_kept_before_the_server_said_so(
    tmp_path: Path,
) -> None:
    site = Site(None)
    async with engine_for(site, tmp_path) as engine:
        assert (await engine.scrape(TEXT, ScrapeOptions(fallback=False))).markdown.endswith("1.")
        site.cache_control = "no-store"
        fresh = await engine.scrape(TEXT, ScrapeOptions(fallback=False, fresh=True))
        later = await engine.scrape(TEXT, ScrapeOptions(fallback=False))
    assert fresh.markdown.endswith("2.") and later.markdown.endswith("3.") and not later.cached


@pytest.mark.parametrize("query", [None, "Denver score"])
async def test_a_csv_marked_no_store_is_downloaded_again_every_time(
    tmp_path: Path, query: str | None
) -> None:
    site = Site("no-store")
    async with engine_for(site, tmp_path) as engine:
        read = []
        for fresh in (False, False, True, False):
            options = ScrapeOptions(fallback=False, fresh=fresh)
            if query:
                with focused(query, 1000):
                    read.append(await engine.scrape(CSV, options))
            else:
                read.append(await engine.scrape(CSV, options))
    assert not any(document.cached for document in read)
    assert site.requests == 4
    for number, document in enumerate(read, start=1):
        assert (
            f"Denver | {number} |" in document.markdown or f"Denver,{number}," in document.markdown
        )


@pytest.mark.parametrize("query", [None, "Denver score"])
async def test_a_csv_without_the_directive_is_still_kept(tmp_path: Path, query: str | None) -> None:
    site = Site(None)
    async with engine_for(site, tmp_path) as engine:
        for _ in range(3):
            if query:
                with focused(query, 1000):
                    await engine.scrape(CSV, ScrapeOptions(fallback=False))
            else:
                await engine.scrape(CSV, ScrapeOptions(fallback=False))
    assert site.requests == 1
