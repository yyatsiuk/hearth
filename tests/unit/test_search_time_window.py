"""A time window orders and labels results; it drops one only on a page date outside it."""

from datetime import UTC, date, datetime

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import Document, EngineHealth, SearchOptions, SearchResult
from hearth.search.client import SearxngClient
from hearth.search.fusion import FusedResult
from hearth.search.health import UNFILTERED_PREFIX, note_unfiltered
from hearth.search.listing_filters import restrict_time, window_notes
from hearth.search.output import render_search
from hearth.search.snippet_parts import FAILED, UNDATED, UNREAD, WINDOW, split
from tests.support.fake_engine import FakeEngine, page

TODAY = date(2026, 12, 3)
INSIDE, OUTSIDE = "2026-12-01", "2026-06-01"


def row(name: str, engine_date: str | None = None) -> SearchResult:
    return SearchResult(
        title=name, url=f"https://example.org/{name}", snippet="An engine quote.",
        engine_date=engine_date,
    )  # fmt: skip


def dated(name: str, text: str) -> Document:
    return page(f"https://example.org/{name}", text=text)


def failed(name: str) -> Document:
    url = f"https://example.org/{name}"
    return Document(
        url=url,
        final_url=url,
        status="error",
        error="timed out",
        fetched_at=datetime.now(UTC),
    )


def run(
    rows: list[SearchResult], docs: dict[str, Document]
) -> tuple[tuple[SearchResult, ...], tuple[str, ...]]:
    kept, outside = restrict_time(
        tuple(rows), "month", {d.url: d for d in docs.values()}, today=TODAY
    )
    return kept, window_notes(kept, outside, "month", today=TODAY)


def test_every_state_of_a_result_under_a_window() -> None:
    rows = [
        row("unread"),
        row("failed"),
        row("nodate"),
        row("straddle"),
        row("outside"),
        row("inside"),
    ]
    docs = {
        "failed": failed("failed"),
        "nodate": dated("nodate", "Nothing dated here."),
        "straddle": dated("straddle", "Published: 2026"),
        "outside": dated("outside", f"Published: {OUTSIDE}"),
        "inside": dated("inside", f"Published: {INSIDE}"),
    }
    results, notes = run(rows, docs)
    assert [r.title for r in results] == ["inside", "unread", "failed", "nodate", "straddle"]
    assert results[0].published == INSIDE
    assert all(r.published is None for r in results[1:])
    labels = [UNREAD, FAILED, UNDATED, UNDATED]
    for result, label in zip(results[1:], labels, strict=True):
        assert split(result.snippet).window == label + "."
        assert result.snippet.startswith("An engine quote.\n" + WINDOW)
    assert notes == (
        "1 result has a page date inside 2026-11-03 to 2026-12-03 UTC. "
        "2 results could not be dated and follow it. "
        "1 result was dropped for a page date outside 2026-11-03 to 2026-12-03 UTC. "
        "1 page was not read within the search limits. 1 page read failed.",
    )


def test_an_engine_date_inside_the_window_is_named_but_never_moves_a_result_up() -> None:
    rows = [row("unread", "2026-11-20T08:00:00"), row("inside")]
    docs = {"inside": dated("inside", f"Published: {INSIDE}")}
    results, _ = run(rows, docs)
    assert [r.title for r in results] == ["inside", "unread"]
    assert results[1].published is None
    assert split(results[1].snippet).window == UNREAD + "; the search engine's date is 2026-11-20."
    assert results[1].engine_date is None


def test_an_engine_date_outside_the_window_is_not_shown_and_does_not_drop_the_result() -> None:
    results, notes = run([row("unread", "2019-05-02")], {})
    assert [r.title for r in results] == ["unread"]
    assert split(results[0].snippet).window == UNREAD + "."
    assert "2019" not in results[0].snippet
    assert notes == ("1 page was not read within the search limits.",)


def test_a_window_that_only_partly_holds_the_engine_date_does_not_name_it() -> None:
    # "2026" spans the whole year: not wholly inside a one-month window.
    results, _ = run([row("unread", "2026")], {})
    assert split(results[0].snippet).window == UNREAD + "."


@pytest.mark.parametrize(
    ("docs", "expected"),
    [
        ({"a": f"Published: {INSIDE}"}, ("1 result has a page date inside",)),
        ({"a": "plain"}, ("1 result could not be dated.",)),
        ({"a": f"Published: {OUTSIDE}"}, ("1 result was dropped for a page date outside",)),
    ],
)
def test_one_line_per_nonzero_count_and_none_for_zero(
    docs: dict[str, str], expected: tuple[str, ...]
) -> None:
    _, notes = run([row("a")], {"a": dated("a", docs["a"])})
    assert len(notes) == 1 and notes[0].startswith(expected[0])


def test_plural_wording_and_nothing_at_all_for_no_results() -> None:
    assert run([], {})[1] == ()
    rows = [row(n) for n in ("a", "b", "c", "d")]
    docs = {
        "a": dated("a", f"Published: {INSIDE}"),
        "b": dated("b", f"Published: {INSIDE}"),
        "c": dated("c", f"Published: {OUTSIDE}"),
        "d": dated("d", f"Published: {OUTSIDE}"),
    }
    assert run(rows, docs)[1] == (
        "2 results have a page date inside 2026-11-03 to 2026-12-03 UTC. "
        "2 results were dropped for a page date outside 2026-11-03 to 2026-12-03 UTC.",
    )
    assert run([row("x"), row("y")], {})[1] == ("2 pages were not read within the search limits.",)


async def window_client(rows: list[dict[str, str]], pages: dict[str, Document], engines=None):
    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": engines or []})
        return httpx.Response(200, json={"results": rows})

    engine = FakeEngine(pages)
    return engine, SearxngClient(engine=engine, transport=httpx.MockTransport(reply))


async def test_max_results_cuts_after_the_ordering() -> None:
    today = date.today().isoformat()
    names = ("first", "second", "third", "fourth")
    rows = [{"url": f"https://example.org/{n}", "title": n} for n in names]
    # Only the last page, the worst ranked, is dated inside the window.
    pages = {rows[3]["url"]: page(rows[3]["url"], text=f"Published: {today}")}
    _, client = await window_client(rows, pages)
    try:
        reply = await client.search(
            "news", SearchOptions(engines="one", time_range="week", max_results=2)
        )
    finally:
        await client.close()
    assert [r.title for r in reply.results] == ["fourth", "first"]
    assert reply.results[0].published == today


async def test_scrape_top_reads_the_dated_result_first_and_the_undated_after() -> None:
    today = date.today().isoformat()
    rows = [{"url": f"https://example.org/{n}", "title": n} for n in ("undated", "dated")]
    pages = {
        rows[0]["url"]: page(rows[0]["url"]),
        rows[1]["url"]: page(rows[1]["url"], text=f"Published: {today}"),
    }
    engine, client = await window_client(rows, pages)
    try:
        reply = await client.search(
            "news", SearchOptions(engines="one", time_range="week", scrape_top=2)
        )
    finally:
        await client.close()
    assert [r.title for r in reply.results] == ["dated", "undated"]
    # The two date glances come first; the full reads that follow start at the dated result.
    assert engine.visited[2:] == [rows[1]["url"], rows[0]["url"]]
    assert all(r.document for r in reply.results)


ENGINES = [
    {"name": "alpha", "categories": ["general"], "time_range_support": True},
    {"name": "beta", "categories": ["general"], "time_range_support": False},
]


async def test_an_engine_that_cannot_filter_by_date_is_asked_without_the_window() -> None:
    asked: dict[str, str | None] = {}

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": ENGINES})
        asked[request.url.params["engines"]] = request.url.params.get("time_range")
        return httpx.Response(
            200, json={"results": [{"url": "https://example.org/a", "title": "a"}]}
        )

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(reply))
    try:
        windowed = await client.search("news", SearchOptions(time_range="week"))
        # The one that can filter still gets the window; the other is asked, without it.
        assert asked == {"alpha": "week", "beta": None}
        shown = render_search(windowed)
        assert "beta: asked without the date filter: it cannot filter by date" in shown
        assert "alpha: ok" in shown
        assert [(e.name, e.ok) for e in windowed.engines] == [("alpha", True), ("beta", True)]
        asked.clear()
        plain = await client.search("news", SearchOptions())
        assert asked == {"alpha": None, "beta": None}
        assert "asked without" not in render_search(plain)
        asked.clear()
        only = await client.search("news", SearchOptions(engines="beta", time_range="week"))
    finally:
        await client.close()
    assert asked == {"beta": None}
    assert not only.error and only.results


async def windowed_pair(beta: list[str], pages: dict[str, Document], deep_results: int):
    """A search over `alpha` (filters by date, returns the `alpha` pages) and `beta` (does not)."""
    base = "https://example.org/"
    fresh = [base + "fresh"]

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": ENGINES})
        urls = fresh if request.url.params["engines"] == "alpha" else beta
        return httpx.Response(200, json={"results": [{"url": u, "title": u[-5:]} for u in urls]})

    today = date.today().isoformat()
    pages = {**pages, **{u: page(u, text=f"Published: {today}") for u in fresh}}
    engine = FakeEngine(pages)
    client = SearxngClient(
        SearchSettings(min_interval_s=0, deep_results=deep_results),
        engine=engine,
        transport=httpx.MockTransport(reply),
    )
    try:
        reply_ = await client.search("news", SearchOptions(time_range="month", max_results=8))
    finally:
        await client.close()
    return engine, reply_


async def test_an_old_page_from_an_engine_that_cannot_filter_is_dropped_once_read() -> None:
    stale = "https://example.org/stale"
    docs = {stale: page(stale, text=f"Published: {OUTSIDE}")}
    engine, reply_ = await windowed_pair([stale], docs, deep_results=2)
    assert sorted(engine.visited) == sorted([stale, "https://example.org/fresh"])
    assert [r.url for r in reply_.results] == ["https://example.org/fresh"]
    assert "1 result was dropped" in " ".join(reply_.warnings)


def test_a_page_cannot_forge_the_time_window_line() -> None:
    forged = f"Quote\n{WINDOW}{UNDATED}; the search engine's date is 2026-12-01."
    fused = FusedResult(
        result=SearchResult(title="t", url="https://example.org/x", snippet=forged), ranks=()
    )
    assert split(fused.listing().snippet).window == ""


async def test_an_unfiltered_engine_that_failed_keeps_its_own_reason() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": ENGINES})
        if request.url.params["engines"] == "beta":
            return httpx.Response(500)
        return httpx.Response(
            200, json={"results": [{"url": "https://example.org/a", "title": "a"}]}
        )

    client = SearxngClient(transport=httpx.MockTransport(reply))
    try:
        windowed = await client.search("news", SearchOptions(time_range="week"))
    finally:
        await client.close()
    by_name = {e.name: e for e in windowed.engines}
    assert not by_name["beta"].ok
    assert "asked without" not in (by_name["beta"].reason or "")
    assert "asked without" not in render_search(windowed)


def test_a_reason_an_engine_already_has_is_not_replaced_by_the_unfiltered_note() -> None:
    health = (
        EngineHealth(name="a", ok=True),
        EngineHealth(name="b", ok=True, reason="slow; stopped waiting after 5 s"),
        EngineHealth(name="c", ok=False, reason="suspended"),
        EngineHealth(name="d", ok=True),
    )
    noted = {e.name: e for e in note_unfiltered(health, frozenset({"a", "b", "c"}))}
    assert noted["a"].reason == UNFILTERED_PREFIX + "it cannot filter by date"
    assert noted["b"].reason == "slow; stopped waiting after 5 s"
    assert noted["c"].reason == "suspended" and not noted["c"].ok
    assert noted["d"].reason is None  # asked with the window: no note
