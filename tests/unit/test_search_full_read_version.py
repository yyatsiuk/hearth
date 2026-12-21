"""A full read replacing a glance leaves one version: the verdict, passage and body agree."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import DocStats, Document, ScrapeOptions, SearchOptions, SearchResponse
from hearth.request_context import glancing
from hearth.search.client import SearxngClient
from hearth.search.snippet_parts import UNDATED, split
from tests.support.fake_engine import FakeEngine, page

TODAY = datetime.now(UTC).date()
YESTERDAY = TODAY - timedelta(days=1)
OLD = "2019-01-09"
QUERY = "Luna ferry price"


def story(url: str, day: str | None, fee: str) -> Document:
    dateline = f"Published: {day}\n\n" if day else ""
    text = (
        f"# Luna ferry news\n\n{dateline}"
        f"The Luna ferry price is now {fee} per adult for a crossing between the two islands. "
        "Every passenger should arrive at least thirty minutes before departure so that the "
        "crew can load bicycles on board. Reservations for holiday weekends open in the "
        "middle of the previous month. A return ticket costs twice the single crossing fare."
    )
    return page(url, text=text).model_copy(update={"stats": DocStats(words=60)})


class Moving(FakeEngine):
    """Each URL answers a date glance with one version and the full read with another."""

    def __init__(self, versions: dict[str, tuple[Document, Document]]) -> None:
        super().__init__()
        self.versions = versions
        self.reads: list[tuple[str, str]] = []
        self.paid: list[bool | None] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        kind = "glance" if glancing.get() else "full"
        self.reads.append((kind, url))
        if kind == "full":
            self.paid.append(options.fallback if options else None)
        self.visited.append(url)
        glance, full = self.versions[url]
        return glance if kind == "glance" else full

    def full_reads(self) -> list[str]:
        return [url for kind, url in self.reads if kind == "full"]


def stable(url: str, day: str = str(TODAY), fee: str = "$15") -> tuple[Document, Document]:
    doc = story(url, day, fee)
    return doc, doc


def moved(url: str, then: tuple[str | None, str], now: tuple[str | None, str]):
    return story(url, *then), story(url, *now)


def link(name: str) -> str:
    return f"https://example.org/{name}"


async def search(engine: Moving, names: list[str], query: str = QUERY, **options: object):
    rows = [{"url": link(n), "title": "Luna ferry news"} for n in names]
    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        engine=engine,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": rows})),
    )
    try:
        return await client.search(
            query,
            SearchOptions.model_validate({"engines": "one", "time_range": "week", **options}),
        )
    finally:
        await client.close()


def shown(reply: SearchResponse) -> str:
    """Everything a reader sees of the results: snippet, date and attached body."""
    return " ".join(
        f"{r.snippet} {r.published or ''} {r.document.markdown if r.document else ''}"
        for r in reply.results
    )


@pytest.mark.parametrize("deep", [False, True])
async def test_a_full_read_outside_the_window_drops_the_result_and_its_passage(deep: bool) -> None:
    moving, steady = link("moving"), link("steady")
    engine = Moving(
        {
            moving: moved(moving, (str(TODAY), "$15"), (OLD, "$40")),
            steady: stable(steady, str(YESTERDAY), "$18"),
        }
    )
    reply = await search(engine, ["moving", "steady"], deep=deep, scrape_top=1, max_results=1)
    assert [r.url for r in reply.results] == [steady]
    # The backfilled result is read in full, as the top result is asked to be.
    assert reply.results[0].document is not None
    assert engine.full_reads() == [moving, steady]
    assert "$15" not in shown(reply) and "$40" not in shown(reply)
    span = f"{TODAY - timedelta(days=7)} to {TODAY} UTC"
    assert reply.warnings == (
        f"1 result has a page date inside {span}. "
        f"1 result was dropped for a page date outside {span}.",
    )


@pytest.mark.parametrize("deep", [False, True])
async def test_a_full_read_inside_the_window_replaces_the_date_and_the_passage(deep: bool) -> None:
    address = link("moving")
    engine = Moving({address: moved(address, (str(TODAY), "$15"), (str(YESTERDAY), "$40"))})
    reply = await search(engine, ["moving"], deep=deep, scrape_top=1)
    (result,) = reply.results
    assert result.published == str(YESTERDAY)
    assert result.document is not None and "$40" in result.document.markdown
    assert "$15" not in result.snippet
    if deep:
        assert "$40" in split(result.snippet).passage
        assert result.page is not None and result.page.status == "ok"
    assert any("1 result has a page date inside" in w for w in reply.warnings)


@pytest.mark.parametrize("deep", [False, True])
async def test_a_full_read_without_a_date_withholds_the_inside_claim(deep: bool) -> None:
    moving, steady = link("moving"), link("steady")
    engine = Moving(
        {
            moving: moved(moving, (str(TODAY), "$15"), (None, "$40")),
            steady: stable(steady, str(YESTERDAY), "$18"),
        }
    )
    reply = await search(engine, ["moving", "steady"], deep=deep, scrape_top=2)
    # The confirmed page now comes first; the one that lost its date follows with a label.
    assert [r.url for r in reply.results] == [steady, moving]
    late = reply.results[1]
    assert late.published is None
    assert split(late.snippet).window == UNDATED + "."
    assert "$15" not in late.snippet
    if deep:
        assert "$40" in split(late.snippet).passage
    text = " ".join(reply.warnings)
    assert "1 result has a page date inside" in text
    assert "1 result could not be dated and follows it." in text


async def test_a_page_that_reads_the_same_twice_is_not_read_again() -> None:
    address = link("steady")
    engine = Moving({address: stable(address)})
    reply = await search(engine, ["steady"], deep=True, scrape_top=1)
    assert engine.reads == [("glance", address), ("full", address)]
    assert [r.published for r in reply.results] == [str(TODAY)]
    assert "$15" in split(reply.results[0].snippet).passage


async def test_a_deep_search_without_a_window_drops_a_stale_passage_too() -> None:
    address = link("moving")
    engine = Moving({address: moved(address, (str(TODAY), "$15"), (OLD, "$40"))})
    reply = await search(engine, ["moving"], deep=True, scrape_top=1, time_range=None)
    (result,) = reply.results
    assert "$40" in split(result.snippet).passage and "$15" not in result.snippet
    assert engine.full_reads() == [address]


async def test_a_failed_full_read_keeps_what_the_glance_confirmed() -> None:
    address = link("moving")
    glance = story(address, str(TODAY), "$15")
    failed = glance.model_copy(update={"status": "error", "error": "timed out", "markdown": ""})
    engine = Moving({address: (glance, failed)})
    reply = await search(engine, ["moving"], deep=True, scrape_top=1)
    assert [r.published for r in reply.results] == [str(TODAY)]
    assert engine.full_reads() == [address]


async def test_replacements_cannot_spend_another_paid_read_or_bypass_the_date_check() -> None:
    names = ["a", "b", "c", "d", "e"]
    engine = Moving({link(n): moved(link(n), (str(TODAY), "$15"), (OLD, "$40")) for n in names})
    reply = await search(engine, names, scrape_top=1, max_results=1, fallback=True)
    assert engine.full_reads() == [link("a"), link("b")]
    assert engine.paid == [True, False]
    (result,) = reply.results
    assert result.url == link("c") and result.document is None
    assert "$40" not in shown(reply)
    text = " ".join(reply.warnings)
    assert "2 results were dropped for a page date outside" in text
    assert "full read" in text


async def test_comparison_rows_get_the_same_treatment() -> None:
    moving, steady = link("moving"), link("steady")
    engine = Moving(
        {
            moving: moved(moving, (str(TODAY), "$15"), (OLD, "$40")),
            steady: stable(steady, str(YESTERDAY), "$18"),
        }
    )
    reply = await search(
        engine,
        ["moving", "steady"],
        "Compare the Luna ferry price of Red, Green and Blue",
        deep=True,
        scrape_top=1,
        max_results=1,
    )
    assert [r.url for r in reply.results] == [steady]
    assert reply.results[0].document is not None
    assert "$15" not in shown(reply) and "$40" not in shown(reply)
    assert any("1 result was dropped for a page date outside" in w for w in reply.warnings)
    assert engine.full_reads() == [moving, steady]
