import asyncio
import gzip
import json
from pathlib import Path

import httpx
import pytest

from hearth.config import PolicySettings, Settings
from hearth.crawl.run import CrawlContext, SiteReader, crawl_site, map_site
from hearth.models import CrawlOptions
from hearth.policy.gate import PolicyGate
from tests.support.fake_engine import FakeEngine, page

ROOT = "https://docs.example/"


def reader(payloads: dict[str, bytes | str]) -> SiteReader:
    def transport(request: httpx.Request) -> httpx.Response:
        payload = payloads.get(request.url.path)
        return httpx.Response(404 if payload is None else 200, content=payload or b"")

    gate = PolicyGate(
        Settings(
            policy_defaults=PolicySettings(
                allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
            )
        )
    )
    return SiteReader(gate=gate, transport=httpx.MockTransport(transport))


async def test_map_sitemap_recursion_gzip_and_filter() -> None:
    engine = FakeEngine({ROOT: page(ROOT, links=(ROOT + "linked", "https://evil.example/out"))})
    io = reader(
        {
            "/robots.txt": "Sitemap: https://docs.example/custom.xml",
            "/sitemap.xml": "<sitemapindex><sitemap><loc>https://docs.example/child.xml.gz</loc></sitemap><sitemap><loc>https://evil.example/leak.xml</loc></sitemap></sitemapindex>",
            "/child.xml.gz": gzip.compress(
                b"<urlset><url><loc>https://docs.example/Guide</loc></url></urlset>"
            ),
            "/custom.xml": "<sitemapindex><sitemap><loc>https://docs.example/sitemap.xml</loc></sitemap></sitemapindex>",
        }
    )
    try:
        urls = await map_site(engine, ROOT, None, 500, reader=io)
        assert urls == (ROOT + "Guide", ROOT + "linked")
        assert await map_site(engine, ROOT, "guide", 1, reader=io) == (ROOT + "Guide",)
    finally:
        await io.close()


@pytest.mark.slow
async def test_crawl_breadth_depth_limit_robots_and_slug_collisions(tmp_path: Path) -> None:
    a, b, blocked, child = (ROOT + p for p in ("a/x", "b/x", "private", "deep"))
    engine = FakeEngine(
        {
            ROOT: page(ROOT, links=(a, b, blocked)),
            a: page(a, links=(child,)),
            b: page(b),
            child: page(child),
            blocked: page(blocked),
        }
    )
    io = reader({"/robots.txt": "User-agent: *\nDisallow: /private\n"})
    progress = []
    try:
        result = await crawl_site(
            engine,
            ROOT,
            tmp_path / "site",
            CrawlOptions(max_depth=1),
            context=CrawlContext(reader=io, roots=(tmp_path,), progress=progress.append),
        )
        assert result.done and engine.visited == [ROOT, a, b]
        assert len({p.file for p in result.pages}) == 3
        assert all(
            await asyncio.gather(
                *(asyncio.to_thread(Path(result.out_dir, p.file).is_file) for p in result.pages)
            )
        )
        index = json.loads(await asyncio.to_thread((tmp_path / "site/index.json").read_text))
        assert len(index["pages"]) == 3 and (tmp_path / "site/index.md").is_file()
        assert progress[-1].done
        limited = await crawl_site(
            engine,
            ROOT,
            tmp_path / "limited",
            CrawlOptions(limit=1),
            context=CrawlContext(reader=io, roots=(tmp_path,)),
        )
        assert len(limited.pages) == 1
    finally:
        await io.close()


async def test_globs_and_failed_pages_not_written(tmp_path: Path) -> None:
    engine = FakeEngine({ROOT: page(ROOT, links=(ROOT + "yes", ROOT + "no", ROOT + "yes-skip"))})
    io = reader({})
    try:
        result = await crawl_site(
            engine,
            ROOT,
            tmp_path,
            CrawlOptions(include=("/yes*",), exclude=("*skip",)),
            context=CrawlContext(reader=io, roots=(tmp_path,)),
        )
        assert engine.visited == [ROOT, ROOT + "yes"]
        assert result.pages[-1].status == "not_found" and result.pages[-1].file is None
    finally:
        await io.close()


async def test_discovery_does_not_follow_off_site_redirect() -> None:
    seen: list[str] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/secrets"})

    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    io = SiteReader(gate=gate, transport=httpx.MockTransport(transport))
    try:
        assert (await io.fetch(ROOT + "robots.txt", ROOT)).status == 0
        assert seen == [ROOT + "robots.txt"]
    finally:
        await io.close()


async def test_unavailable_robots_fails_closed(tmp_path: Path) -> None:
    engine = FakeEngine({ROOT: page(ROOT)})
    gate = PolicyGate(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
    io = SiteReader(gate=gate, transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    try:
        result = await crawl_site(
            engine, ROOT, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,))
        )
        assert result.done and not engine.visited
        assert len(result.pages) == 1 and result.pages[0].status == "error"
        assert "robots.txt" in result.pages[0].title and "503" in result.pages[0].title
    finally:
        await io.close()


async def test_wildcard_robots_query_exclusion_and_end_anchor(tmp_path: Path) -> None:
    links = (ROOT + "search?q=anything", ROOT + "private", ROOT + "private/allowed")
    engine = FakeEngine({ROOT: page(ROOT, links=links), **{url: page(url) for url in links}})
    io = reader({"/robots.txt": "User-agent: *\nDisallow: /*?\nDisallow: /private$\n"})
    try:
        await crawl_site(engine, ROOT, tmp_path, context=CrawlContext(reader=io, roots=(tmp_path,)))
        assert engine.visited == [ROOT, ROOT + "private/allowed"]
    finally:
        await io.close()
