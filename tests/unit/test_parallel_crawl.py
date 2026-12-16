"""Observable ordering, limits and cleanup for concurrent site walks."""

import asyncio
from contextlib import suppress
from pathlib import Path

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.crawl.run import CrawlContext, SiteReader, crawl_site
from hearth.models import CrawlOptions, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.request_context import current_job
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_crawl import ROOT, reader


@pytest.mark.parametrize("slow_parent", ["a", "b"])
async def test_parallel_bfs_exact_limit_and_dedup_ignore_completion_order(
    tmp_path: Path, slow_parent: str
) -> None:
    a, b, a1, a2, b1 = (ROOT + suffix for suffix in ("a", "b", "a1", "a2", "b1"))

    class DelayedEngine(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url == ROOT + slow_parent:
                await asyncio.sleep(0.02)
            return await super().scrape(url, options)

    engine = DelayedEngine(
        {
            ROOT: page(ROOT, links=(a, b, a + "#duplicate")),
            a: page(a, links=(a1, a2, b)),
            b: page(b, links=(b1, a1)),
            a1: page(a1),
            a2: page(a2),
            b1: page(b1),
        }
    )
    io = reader({})
    try:
        result = await crawl_site(
            engine,
            ROOT,
            tmp_path,
            CrawlOptions(limit=5),
            context=CrawlContext(reader=io, roots=(tmp_path,)),
        )
        assert [item.url for item in result.pages] == [ROOT, a, b, a1, a2]
        assert [item.file for item in result.pages] == [
            "001-index.md",
            "002-a.md",
            "003-b.md",
            "004-a1.md",
            "005-a2.md",
        ]
        assert len(engine.visited) == 5
        assert b1 not in engine.visited
    finally:
        await io.close()


async def test_cancelled_crawl_awaits_all_active_scrapes(tmp_path: Path) -> None:
    siblings_started = asyncio.Event()
    never_finish = asyncio.Event()
    active: set[str] = set()
    cancelled: set[str] = set()
    links = tuple(ROOT + str(index) for index in range(3))

    class HangingEngine(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            if url == ROOT:
                return page(ROOT, links=links)
            active.add(url)
            if active == set(links):
                siblings_started.set()
            try:
                await never_finish.wait()
                return page(url)
            except asyncio.CancelledError:
                cancelled.add(url)
                raise
            finally:
                active.remove(url)

    io = reader({})
    task = asyncio.create_task(
        crawl_site(
            HangingEngine(), ROOT, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,))
        )
    )
    try:
        await asyncio.wait_for(siblings_started.wait(), 10)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not active
        assert cancelled == set(links)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await io.close()


async def test_crawl_scope_and_robots_delay_cover_redirect_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, final = "http://example.com/", "https://www.example.com/"
    scopes: list[str] = []
    delays: list[tuple[str, float]] = []
    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            )
        )
    )

    def record_delay(url: str, delay: float) -> None:
        scopes.append(current_job.get())
        delays.append((url, delay))

    def robots(request: httpx.Request) -> httpx.Response:
        scopes.append(current_job.get())
        delay = "1" if request.url.host == "example.com" else "2"
        return httpx.Response(200, text=f"User-agent: hearth\nCrawl-delay: {delay}")

    class ScopedEngine(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            scopes.append(current_job.get())
            return await super().scrape(url, options)

    engine = ScopedEngine(
        {
            original: page(original, links=(final + "guide",)).model_copy(
                update={"final_url": final}
            ),
            final + "guide": page(final + "guide"),
        }
    )
    monkeypatch.setattr(gate, "set_crawl_delay", record_delay)
    io = SiteReader(gate=gate, transport=httpx.MockTransport(robots))
    try:
        result = await crawl_site(
            engine, original, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,))
        )
        assert result.root == final
        assert scopes and all(scope == "crawl" for scope in scopes)
        assert current_job.get() == "scrape"
        assert delays == [(original, 1), (final, 2)]
        assert [item.url for item in result.pages] == [original, final + "guide"]
    finally:
        await io.close()
