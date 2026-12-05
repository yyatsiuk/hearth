"""The publication and revision dates must agree before a window makes a decision."""

from datetime import UTC, date, datetime

import pytest

from hearth.models import SearchResult
from hearth.search.fusion import FusedResult
from hearth.search.listing_filters import restrict_time, window_notes
from hearth.search.snippet_parts import split
from tests.support.fake_engine import page

DAY = date(2026, 12, 4)
URL = "https://example.org/story"


@pytest.mark.parametrize(
    ("published", "updated"),
    [("2014-02-01", "2026-12-03"), ("2026-12-03", "2026-12-05")],
)
def test_mixed_dates_are_shown_after_confirmed_without_confirmation(
    published: str, updated: str
) -> None:
    other = URL + "-recent"
    docs = {
        URL: page(URL, text="Published: " + published).model_copy(
            update={
                "fetched_at": datetime(2026, 12, 6, tzinfo=UTC),
                "meta": {"modified_time": updated},
            }
        ),
        other: page(other, text="Updated: 2026-12-02"),
    }
    rows = tuple(SearchResult(url=u, title="News", snippet="Quote") for u in docs)
    rows = (rows[0].model_copy(update={"published": published}), rows[1])
    kept, outside = restrict_time(rows, "week", docs, today=DAY)
    assert [r.url for r in kept] == [other, URL]
    assert outside == 0 and kept[1].published is None
    label = f"published {published}, updated {updated}."
    assert kept[1].snippet == "Quote\nTime window: " + label
    assert split(kept[1].snippet).window == label
    assert "1 result has a page date inside" in window_notes(kept, outside, "week", today=DAY)[0]
    assert (
        "1 result has conflicting page dates." in window_notes(kept, outside, "week", today=DAY)[0]
    )
    forged = FusedResult(kept[1], ranks=()).listing()
    assert not split(forged.snippet).window


@pytest.mark.parametrize(
    ("published", "updated", "state"),
    [
        ("2026-11-01", "2026-11-26", "outside"),
        ("2026-11-27", "2026-12-04", "inside"),
        ("2026-11", "2026-12-04", "uncertain"),
        ("2026-11-01", "2026-12", "uncertain"),
    ],
)
def test_only_unanimous_whole_periods_decide(published: str, updated: str, state: str) -> None:
    doc = page(URL, text=f"Published: {published}\nUpdated: {updated}")
    kept, dropped = restrict_time(
        (SearchResult(url=URL, title="News"),), "week", {URL: doc}, today=DAY
    )
    assert dropped == int(state == "outside")
    if kept:
        assert kept[0].published == (published if state == "inside" else None)
        assert bool(split(kept[0].snippet).window) == (state == "uncertain")


def test_deep_result_keeps_known_publication_year_when_precision_is_insufficient() -> None:
    row = SearchResult(url=URL, title="News", published="2026")
    kept, outside = restrict_time(
        (row,), "week", {URL: page(URL, text="Published: 2026")}, today=DAY
    )
    assert not outside and kept[0].published == "2026"
    assert "date not confirmed" in split(kept[0].snippet).window


def test_modified_metadata_can_veto_a_drop_even_when_a_later_event_is_mentioned() -> None:
    doc = page(
        URL, text="Published: 2026-11-10\n\nLaunch planned for December 3, 2026."
    ).model_copy(
        update={
            "meta": {"modified_time": "2026-11-30"},
            "fetched_at": datetime(2026, 12, 4, tzinfo=UTC),
        }
    )
    kept, dropped = restrict_time(
        (SearchResult(title="News", url=URL),), "week", {URL: doc}, today=DAY
    )
    assert not dropped
    assert split(kept[0].snippet).window == "published 2026-11-10, modified 2026-11-30."


def test_conflicting_revision_metadata_never_overrides_the_stated_date() -> None:
    doc = page(URL, text="Updated: 2026-11-10").model_copy(
        update={"meta": {"modified_time": "2026-11-30"}}
    )
    kept, dropped = restrict_time(
        (SearchResult(title="News", url=URL),), "week", {URL: doc}, today=DAY
    )
    assert not dropped
    assert split(kept[0].snippet).window == "updated 2026-11-10, modified 2026-11-30."
    assert window_notes(kept, 0, "week", today=DAY) == ("1 result has conflicting page dates.",)
