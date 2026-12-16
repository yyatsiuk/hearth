"""`map` reads the site's sitemaps while the start page is read, not after it."""

import asyncio

import httpx

from hearth import request_context
from hearth.crawl.site_map import map_report
from hearth.crawl.site_reader import SiteReader
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import RequestBudget, current_budget
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_sitemaps import ROOT, reader_for, urlset


class GatedPage(FakeEngine):
    """A page read whose main document goes through the reader's gate, as Chrome's does."""

    def __init__(self, pages: dict[str, Document], io: SiteReader) -> None:
        super().__init__(pages)
        self.io = io

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        assert isinstance(self.io.gate, PolicyGate)
        async with self.io.gate.slot(url):
            pass
        if report := request_context.map_landing.get():
            report(url, url)
        return await super().scrape(url, options)


async def test_sitemaps_are_read_while_the_start_page_loads() -> None:
    sitemap_read = asyncio.Event()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            sitemap_read.set()
            return httpx.Response(200, content=urlset("docs/a", "docs/b"))
        return httpx.Response(404)

    class SlowPage(GatedPage):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            document = await super().scrape(url, options)
            # Before, discovery waited for the page: this wait would never end.
            await asyncio.wait_for(sitemap_read.wait(), 10)
            return document

    asked = ROOT + "docs/"
    io = reader_for(handle)
    try:
        engine = SlowPage({asked: page(asked, links=(ROOT + "docs/linked",))}, io)
        report = await map_report(engine, asked, reader=io)
    finally:
        await io.close()
    # The page's own link is listed: its read did not time out waiting for the sitemap.
    assert report.urls == (ROOT + "docs/a", ROOT + "docs/b", ROOT + "docs/linked")


async def test_directory_sitemap_is_read_before_the_page_finishes() -> None:
    directory_read = asyncio.Event()
    asked = ROOT + "docs/"

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/docs/sitemap.xml":
            assert current_budget.get() is None
            directory_read.set()
            return httpx.Response(200, content=urlset("docs/listed"))
        return httpx.Response(404)

    class SlowPage(GatedPage):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            async with RequestBudget(10, exclude_queue=False):
                document = await super().scrape(url, options)
            await asyncio.wait_for(directory_read.wait(), 10)
            return document

    io = reader_for(handle)
    try:
        engine = SlowPage({asked: page(asked, links=(ROOT + "docs/late",))}, io)
        report = await map_report(engine, asked, reader=io)
        assert report.urls == (ROOT + "docs/listed", ROOT + "docs/late")
    finally:
        await io.close()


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


async def test_early_discovery_waits_for_the_page_and_never_follows_robots_away() -> None:
    asked = "https://old.example/latest/"
    final = "https://new.example/docs/v/latest/start/"
    seen: list[str] = []
    page_done = asyncio.Event()

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{'after' if page_done.is_set() else 'during'} {request.url}")
        if request.url.host == "old.example":
            return httpx.Response(
                301, headers={"Location": f"https://new.example{request.url.path}"}
            )
        return httpx.Response(404)

    class Moved(GatedPage):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            document = await super().scrape(url, options)
            await asyncio.sleep(0.3)  # the page loads while early discovery runs
            page_done.set()
            return document

    io = reader_for(handle)
    try:
        start = page(asked).model_copy(update={"final_url": final})
        await map_report(Moved({asked: start}, io), asked, reader=io)
    finally:
        await io.close()
    # Early: robots.txt on the asked host only, its redirect not followed, then given up.
    assert seen[0] == "during https://old.example/robots.txt"
    assert not any(line.startswith("during https://new.example") for line in seen)
    assert "after https://new.example/robots.txt" in seen


async def test_a_page_answered_without_a_request_is_read_first() -> None:
    seen: list[str] = []
    page_done = asyncio.Event()

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{'after' if page_done.is_set() else 'during'} {request.url.path}")
        return httpx.Response(404)

    class Cached(FakeEngine):  # no request reaches the gate, as for a cached page
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            document = await super().scrape(url, options)
            await asyncio.sleep(0.2)  # time in which an early robots.txt request would start
            page_done.set()
            return document

    asked = ROOT + "docs/"
    io = reader_for(handle)
    try:
        await map_report(Cached({asked: page(asked)}), asked, reader=io)
    finally:
        await io.close()
    assert seen and all(line.startswith("after") for line in seen)
