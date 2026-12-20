"""A crawl or map of a single-page app lists and reads each client-side route once.

A link `app.html#/north` and a link `app.html#/south` name two pages the script draws from one
document (`text.urls.route_fragment`); a plain anchor (`app.html#install`) names the document.
"""

from pathlib import Path

import httpx

from hearth.crawl.run import CrawlContext, crawl_site
from hearth.crawl.site_map import map_report
from hearth.crawl.site_reader import normal_links, site_url
from hearth.models import CrawlOptions
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_crawl import ROOT, reader
from tests.unit.test_sitemaps import reader_for

APP = ROOT + "app.html"
NORTH, SOUTH, HASHBANG = APP + "#/north", APP + "#/south", APP + "#!/east"


def test_discovered_links_keep_a_route_and_drop_a_plain_anchor() -> None:
    links = (NORTH, SOUTH, HASHBANG, APP + "#install", APP, NORTH, APP + "?utm_source=x#/north")
    assert normal_links(ROOT, links) == (NORTH, SOUTH, HASHBANG, APP)
    assert site_url(ROOT, "app.html#/north", keep_route=True) == NORTH
    assert site_url(ROOT, "#/north", keep_route=True) == ROOT + "#/north"
    assert site_url(ROOT, "https://elsewhere.example/app.html#/north", keep_route=True) is None
    # A network address never carries a fragment.
    assert site_url(ROOT, "app.html#/north") == APP


async def test_each_route_is_read_and_listed_as_the_page_it_is(tmp_path: Path) -> None:
    engine = FakeEngine(
        {
            ROOT: page(ROOT, links=(NORTH, SOUTH, APP + "#install", APP)),
            NORTH: page(NORTH, text="North festival date is March 12."),
            SOUTH: page(SOUTH, text="South festival date is April 19."),
            APP: page(APP, text="Choose a region to see the calendar."),
        }
    )
    io = reader({})
    try:
        result = await crawl_site(
            engine,
            ROOT,
            tmp_path / "site",
            CrawlOptions(),
            context=CrawlContext(reader=io, roots=(tmp_path,)),
        )
    finally:
        await io.close()
    assert [p.url for p in result.pages] == [ROOT, NORTH, SOUTH, APP]
    assert sorted(engine.visited) == sorted([ROOT, NORTH, SOUTH, APP])
    assert [p.requested for p in result.pages] == [None, None, None, None]
    text = {
        p.url: (tmp_path / "site" / (p.file or "")).read_text(encoding="utf-8")
        for p in result.pages
    }
    assert "March 12" in text[NORTH] and "April 19" in text[SOUTH]


async def test_a_map_lists_every_route_of_the_start_page() -> None:
    io = reader_for(lambda request: httpx.Response(404))
    try:
        engine = FakeEngine({ROOT: page(ROOT, links=(NORTH, SOUTH, APP + "#install", APP))})
        report = await map_report(engine, ROOT, reader=io)
    finally:
        await io.close()
    assert report.urls == (NORTH, SOUTH, APP)
