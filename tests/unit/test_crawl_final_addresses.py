"""The crawl index names the page that was read, once, not the address it asked for."""

import json
from pathlib import Path

from hearth.crawl.run import CrawlContext, crawl_site
from hearth.models import CrawlOptions, CrawlResult, Document
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_crawl import ROOT, reader

OLD = ROOT + "docs/guide/api/"
NEW = ROOT + "docs/api/guide/"


def moved(asked: str, now: str, *, links: tuple[str, ...] = ()) -> Document:
    return page(asked, links=links).model_copy(update={"final_url": now})


async def crawl(engine: FakeEngine, tmp_path: Path, **options: int) -> CrawlResult:
    io = reader({})
    try:
        return await crawl_site(
            engine,
            ROOT,
            tmp_path / "site",
            CrawlOptions(**options),
            context=CrawlContext(reader=io, roots=(tmp_path,)),
        )
    finally:
        await io.close()


async def test_a_redirected_page_is_listed_at_the_address_that_was_read(tmp_path: Path) -> None:
    engine = FakeEngine({ROOT: page(ROOT, links=(OLD,)), OLD: moved(OLD, NEW)})
    result = await crawl(engine, tmp_path)
    assert [p.url for p in result.pages] == [ROOT, NEW]
    assert [p.requested for p in result.pages] == [None, OLD]
    assert [p.file for p in result.pages] == ["001-index.md", "002-docs-api-guide.md"]
    saved = json.loads((tmp_path / "site/index.json").read_text(encoding="utf-8"))
    assert [(p["url"], p["requested"]) for p in saved["pages"]] == [(ROOT, None), (NEW, OLD)]
    listing = (tmp_path / "site/index.md").read_text(encoding="utf-8")
    assert NEW in listing
    assert OLD not in listing


async def test_two_addresses_that_lead_to_one_page_list_it_once(tmp_path: Path) -> None:
    other = ROOT + "docs/guide/older/"
    engine = FakeEngine(
        {
            ROOT: page(ROOT, links=(OLD, other)),
            OLD: moved(OLD, NEW),
            other: moved(other, NEW),
        }
    )
    result = await crawl(engine, tmp_path)
    assert [p.url for p in result.pages] == [ROOT, NEW]
    assert [p.file for p in result.pages] == ["001-index.md", "002-docs-api-guide.md"]
    assert result.queued == 0 and result.done


async def test_an_address_and_its_target_listed_together_list_one_page(tmp_path: Path) -> None:
    engine = FakeEngine({ROOT: page(ROOT, links=(NEW, OLD)), NEW: page(NEW), OLD: moved(OLD, NEW)})
    result = await crawl(engine, tmp_path)
    assert [p.url for p in result.pages] == [ROOT, NEW]


async def test_a_later_level_does_not_list_a_page_that_an_earlier_one_read(tmp_path: Path) -> None:
    middle, other = ROOT + "middle/", ROOT + "docs/guide/older/"
    engine = FakeEngine(
        {
            ROOT: page(ROOT, links=(OLD, middle)),
            OLD: moved(OLD, NEW),
            middle: page(middle, links=(other, NEW)),
            other: moved(other, NEW),
            NEW: page(NEW),
        }
    )
    result = await crawl(engine, tmp_path)
    assert [p.url for p in result.pages] == [ROOT, NEW, middle]
    assert NEW not in engine.visited  # a link to the address already read is not read again
    assert [p.file for p in result.pages] == [
        "001-index.md",
        "002-docs-api-guide.md",
        "003-middle.md",
    ]


async def test_links_of_the_skipped_copy_are_not_followed_twice(tmp_path: Path) -> None:
    other, child = ROOT + "docs/guide/older/", ROOT + "child/"
    engine = FakeEngine(
        {
            ROOT: page(ROOT, links=(OLD, other)),
            OLD: moved(OLD, NEW, links=(child,)),
            other: moved(other, NEW, links=(child,)),
            child: page(child),
        }
    )
    result = await crawl(engine, tmp_path)
    assert [p.url for p in result.pages] == [ROOT, NEW, child]
    assert engine.visited.count(child) == 1


async def test_pages_that_did_not_redirect_and_failures_keep_their_address(tmp_path: Path) -> None:
    gone, plain = ROOT + "gone/", ROOT + "plain/"
    engine = FakeEngine({ROOT: page(ROOT, links=(gone, plain)), plain: page(plain)})
    result = await crawl(engine, tmp_path)
    assert [(p.url, p.requested) for p in result.pages] == [
        (ROOT, None),
        (gone, None),
        (plain, None),
    ]


async def test_a_failed_read_after_a_redirect_keeps_the_requested_address(tmp_path: Path) -> None:
    failed = page(OLD).model_copy(update={"final_url": NEW, "status": "not_found"})
    engine = FakeEngine({ROOT: page(ROOT, links=(OLD,)), OLD: failed})
    result = await crawl(engine, tmp_path)
    assert [(p.url, p.status) for p in result.pages] == [(ROOT, "ok"), (OLD, "not_found")]


async def test_the_start_address_names_the_page_read(tmp_path: Path) -> None:
    start = ROOT + "docs/start"
    engine = FakeEngine({start: moved(start, ROOT + "docs/start/")})
    io = reader({})
    try:
        result = await crawl_site(
            engine, start, tmp_path / "site", context=CrawlContext(reader=io, roots=(tmp_path,))
        )
    finally:
        await io.close()
    assert [(p.url, p.requested) for p in result.pages] == [(ROOT + "docs/start/", start)]
