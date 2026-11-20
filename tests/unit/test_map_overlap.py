"""`map` reads the site's sitemaps while the start page is read, not after it."""

import asyncio

import httpx

from hearth.models import Document, ScrapeOptions
from hearth.site_map import map_report
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_sitemaps import ROOT, reader_for, urlset


async def test_sitemaps_are_read_while_the_start_page_loads() -> None:
    sitemap_read = asyncio.Event()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            sitemap_read.set()
            return httpx.Response(200, content=urlset("docs/a", "docs/b"))
        return httpx.Response(404)

    class SlowPage(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            # Before, discovery waited for the page: this wait would never end.
            await asyncio.wait_for(sitemap_read.wait(), 2)
            return await super().scrape(url, options)

    asked = ROOT + "docs/"
    io = reader_for(handle)
    try:
        engine = SlowPage({asked: page(asked, links=(ROOT + "docs/linked",))})
        report = await map_report(engine, asked, reader=io)
    finally:
        await io.close()
    # The page's own link is listed: its read did not time out waiting for the sitemap.
    assert report.urls == (ROOT + "docs/a", ROOT + "docs/b", ROOT + "docs/linked")


async def test_a_start_page_on_another_site_drops_the_early_work() -> None:
    asked = "https://old.example/latest/"
    final = "https://new.example/docs/v/latest/start/"
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.host}{request.url.path}")
        if request.url.host == "old.example" and request.url.path == "/sitemap.xml":
            return httpx.Response(
                200, content=b"<urlset><url><loc>https://old.example/x</loc></url></urlset>"
            )
        if request.url.host == "new.example" and request.url.path == "/sitemap.xml":
            body = "<urlset><url><loc>https://new.example/docs/v/latest/api/</loc></url></urlset>"
            return httpx.Response(200, content=body.encode())
        return httpx.Response(404)

    start = page(asked).model_copy(update={"final_url": final})
    io = reader_for(handle)
    try:
        report = await map_report(FakeEngine({asked: start}), asked, reader=io)
    finally:
        await io.close()
    assert report.scope == "/docs/v/latest/"
    assert report.urls == ("https://new.example/docs/v/latest/api/",)
    assert "new.example/robots.txt" in seen and "new.example/sitemap.xml" in seen


async def test_a_start_page_outside_the_asked_folder_rediscovers_for_where_it_landed() -> None:
    asked, final = ROOT + "docs/", ROOT + "manual/start/"
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/manual/start/sitemap.xml":
            return httpx.Response(200, content=urlset("manual/start/a"))
        return httpx.Response(404)

    start = page(asked).model_copy(update={"final_url": final})
    io = reader_for(handle)
    try:
        report = await map_report(FakeEngine({asked: start}), asked, reader=io)
    finally:
        await io.close()
    assert report.scope == "/manual/start/"
    assert report.urls == (ROOT + "manual/start/a",)
    assert "/docs/sitemap.xml" not in seen  # the asked folder's probes were never made
