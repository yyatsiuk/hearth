"""A result's subject period is independent of when its page was published."""

from datetime import date

from hearth.models import SearchResponse, SearchResult
from hearth.search.fusion import FusedResult
from hearth.search.ranker import rank
from hearth.search_output import render_search
from hearth.temporal import listing_dates, requested_period


def _result(year: int, published: str) -> FusedResult:
    return FusedResult(
        SearchResult(
            url=f"https://example.org/tax-year-{year}",
            title=f"Tax year {year} income brackets",
            published=published,
        ),
        (("engine", 1),),
    )


def test_the_requested_tax_year_beats_the_newest_release() -> None:
    future = _result(2027, "2026-11-05")
    older = _result(2025, "2024-10-15")
    current = _result(2026, "2025-10-17")
    assert rank(
        "tax year 2026 income brackets", (future, older, current), ("engine",), frozenset()
    ) == (
        current,
        future,
        older,
    )


def test_result_keeps_publication_date_and_labels_the_older_subject_period() -> None:
    response = SearchResponse(
        query="tax year 2026 income brackets",
        results=(_result(2025, "2024-10-15").result, _result(2026, "2025-10-17").result),
    )
    reply = render_search(response)
    assert "Date: 2024-10-15 · Period: 2025 · Period ended before 2026" in reply
    assert "Date: 2025-10-17 · Period: 2026" in reply
    assert reply.count("Period ended") == 1


def test_publication_dates_break_ties_in_an_explicit_week_without_assuming_expiry() -> None:
    today = date(2026, 11, 26)
    ask = requested_period("park closures this week", today=today)
    hit = SearchResult(
        url="https://example.org/closures", title="Park closures", published="2026-11-20"
    )
    period, dated = listing_dates(hit)
    assert ask and period is None and dated
    assert ask.note(dated) == "Date before 2026-11-23"


def test_an_undated_or_irrelevant_listing_keeps_its_position() -> None:
    current = _result(2026, "2025-10-17")
    older = _result(2025, "2024-10-15")
    undated = FusedResult(
        SearchResult(url="https://example.com/brackets", title="Income tax brackets"),
        (("engine", 1),),
    )
    irrelevant = FusedResult(
        SearchResult(url="https://example.com/2026/art", title="2026 art exhibition"),
        (("engine", 4),),
    )
    assert rank(
        "tax year 2026 income brackets",
        (undated, older, irrelevant, current),
        ("engine",),
        frozenset(),
    ) == (undated, current, irrelevant, older)


def test_only_a_listing_date_cannot_move_a_current_value_page() -> None:
    def item(url: str, title: str, snippet: str = "", date: str | None = None) -> FusedResult:
        return FusedResult(
            SearchResult(
                url="https://rates.example/" + url, title=title, snippet=snippet, published=date
            ),
            (("one", 1),),
        )

    first = item("rate", "Reserve bank interest rate", "Jul 30, 2025 · Our current decision")
    also = item("table", "Reserve bank interest rate table", date="2025-12-10")
    old = item("old", "Reserve bank interest rate 2024")
    newer = item("new", "Reserve bank interest rate 2025")
    assert rank(
        "latest reserve bank interest rate", (first, old, also, newer), ("one",), frozenset()
    ) == (first, newer, also, old)
