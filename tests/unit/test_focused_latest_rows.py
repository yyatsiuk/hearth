"""A latest question gets the newest rows of a dated table, or the row a date names."""

from calendar import month_abbr
from datetime import UTC, date, datetime, timedelta

import pytest

from hearth.answers.passages import select as passages
from hearth.answers.passages.row_dates import row_date
from hearth.answers.passages.select import select
from hearth.document_output import render_document
from hearth.models import Document


def _weekly_page() -> str:
    """EIA's weekly gasoline page in small: one line per month, oldest first, then release
    lines (eia.gov EMM_EPMR_PTE_NUS_DPG, 2026-11-30)."""
    rows, weeks, day = [], [], date(2024, 6, 3)
    while day <= date(2026, 11, 23):
        weeks.append(f"{day:%m/%d} {3 + (day.toordinal() % 97) / 100:.3f}")
        nxt = day + timedelta(days=7)
        if nxt.month != day.month:
            rows.append(f"{day.year}-{month_abbr[day.month]} " + " ".join(weeks))
            weeks = []
        day = nxt
    rows.append(f"{day.year}-{month_abbr[day.month]} " + " ".join(weeks))
    return (
        "# Petroleum & Other Liquids\n\n- [Overview](https://example.gov/petroleum/)\n\n"
        "This series is available through the open data API and can be downloaded.\n\n"
        "Weekly Regular Retail Gasoline Prices (Dollars per Gallon)\n\n"
        "Year-Month Week 1 Week 2 Week 3 Week 4 Week 5\n\n"
        "End Date Value End Date Value End Date Value End Date Value End Date Value\n\n"
        + "\n\n".join(r for r in rows if r.split()[1:])
        + "\n\n---\n\n\\- = No Data Reported; -- = Not Applicable.\n\n"
        "Release Date: 11/24/2026\n\nNext Release Date: 12/1/2026\n\nReferring Pages:\n\n"
        "- [Retail Prices for Regular Gasoline](https://example.gov/pet/a.htm)\n"
    )


def _rates_page() -> str:
    """A Markdown table of weekly rates, newest first, and its update line."""
    rows = "\n".join(
        f"| {date(2026, 11, 26) - timedelta(weeks=n):%Y-%m-%d} | {6.21 + n / 50:.2f} |"
        for n in range(40)
    )
    survey = "The survey asks lenders each week about the loans they offer. " * 6
    return (
        "# Mortgage rates\n\nOur weekly survey shows the average 30-year fixed rate.\n\n"
        f"## 30-year fixed rate history\n\n| Week ending | Rate (%) |\n| --- | --- |\n{rows}\n\n"
        f"Last updated: November 26, 2026\n\n## About the survey\n\n{survey}\n"
    )


def _doc(markdown: str) -> Document:
    return Document(
        url="https://example.gov/prices",
        final_url="https://example.gov/prices",
        status="ok",
        content_type="html",
        tier="browser",
        markdown=markdown,
        fetched_at=datetime(2026, 11, 30, tzinfo=UTC),
    )


def _without_pick(monkeypatch: pytest.MonkeyPatch, page: str, query: str, budget: int) -> str:
    with monkeypatch.context() as patch:
        patch.setattr(passages, "dated_pick", lambda *_: None)
        return select(page, query, budget).text


@pytest.mark.parametrize("budget", [1500, 30_000])
def test_a_latest_question_gets_the_newest_rows_and_the_release_lines(budget: int) -> None:
    # eia.gov, 2026-11-30: the reply was the page from its top, 1990 first, and said the
    # page did not contain a price; the answer was the last row.
    page = _weekly_page()
    excerpt = select(page, "latest week regular gasoline price", budget)
    text = excerpt.text
    assert "2026-Nov 11/02" in text and "11/23 " in text and "2026-Jun 06/01" in text
    assert "2026-May" not in text and "2024-Jun" not in text
    assert "Weekly Regular Retail Gasoline Prices (Dollars per Gallon)" in text
    assert "End Date Value" in text
    assert "Release Date: 11/24/2026" in text and "Next Release Date: 12/1/2026" in text
    assert "Referring Pages" not in text and "Overview" not in text
    assert excerpt.note == "These are the newest 6 of 30 dated rows; the table runs oldest first."
    assert excerpt.absent == "" and excerpt.omitted_rows == 24
    reply = render_document(_doc(page), budget, query="latest week regular gasoline price")
    assert "does not contain" not in reply and "24 table rows omitted." in reply


def test_a_newest_first_table_shows_its_first_rows() -> None:
    page = _rates_page()
    excerpt = select(page, "latest 30-year fixed rate", 1500)
    assert "| Week ending | Rate (%) |" in excerpt.text
    assert "| 2026-11-26 | 6.21 |" in excerpt.text and "| 2026-10-22 | 6.31 |" in excerpt.text
    assert "2026-10-15" not in excerpt.text and "Last updated: November 26, 2026" in excerpt.text
    assert excerpt.note.endswith("the table runs newest first.")
    # A small budget keeps the newest row and drops the rows before it first.
    small = select(page, "most recent 30-year fixed rate", 230).text
    assert "| 2026-11-26 | 6.21 |" in small and len(small) <= 230


def test_a_question_without_latest_words_reads_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    for page, query in (
        (_weekly_page(), "regular gasoline price weekly"),
        (_weekly_page(), "2026-Nov 2026-Oct"),
        (_rates_page(), "30-year fixed rate"),
        (_rates_page(), "rate on 2026-10-29"),  # a date the page prints: the row keys' case
    ):
        for budget in (1500, 30_000):
            excerpt = select(page, query, budget)
            assert excerpt.note == ""
            assert excerpt.text == _without_pick(monkeypatch, page, query, budget)
    # As before, ranked lines that name the question's words, not the newest rows.
    plain = select(_weekly_page(), "regular gasoline price weekly", 1500).text
    assert "Weekly Regular Retail Gasoline Prices" in plain and "2026-Nov" not in plain


def test_a_named_date_gets_the_row_that_prints_it_in_another_form() -> None:
    # The EIA table writes the week of 10/19/2026 as "10/19" in its "2026-Oct" row.
    query = "regular gasoline price in the week of 10/19/2026"
    excerpt = select(_weekly_page(), query, 1500)
    assert "2026-Oct 10/05" in excerpt.text and "10/19 " in excerpt.text
    assert "2026-Nov" not in excerpt.text and "End Date Value" in excerpt.text
    assert excerpt.absent == "" and excerpt.note == "The row holding 10/19/2026, of 30 dated rows."
    # A date no row prints is still stated absent.
    missing = select(_weekly_page(), "regular gasoline price on 10/20/2026", 1500)
    assert '"10/20/2026"' in missing.absent and missing.note == ""


def test_what_is_not_a_dated_table(monkeypatch: pytest.MonkeyPatch) -> None:
    filler = "\n\n".join(f"Paragraph {n} about the city's budget process." for n in range(40))
    prose = (
        "# City budget\n\nOn November 3, 2026, the council met.\n\nThe latest proposal came "
        f"on November 10, 2026.\n\nResidents spoke on November 17, 2026.\n\n{filler}"
    )
    few = "| Date | Rate |\n| --- | --- |\n| 2026-11-03 | 6.1 |\n| 2026-11-10 | 6.2 |"
    shuffled = "| Date | Rate (%) |\n| --- | --- |\n" + "\n".join(
        f"| 2026-{m:02d}-01 | 6.{m} |" for m in (3, 1, 7, 2, 9, 4, 12, 5, 11, 6, 10, 8)
    )
    changes = "| Date | Change |\n| --- | --- |\n" + "\n".join(
        f"| 2026-{m:02d}-01 | Fixed a typo in the footer |" for m in range(12, 0, -1)
    )
    for page, query in (
        (prose, "latest proposal"),  # a few dates in prose
        (f"# Rates\n\n{few}\n\n{filler}", "latest rate"),  # too few rows
        (f"# Rates\n\n{shuffled}\n\n{filler}", "latest rate"),  # not in date order
        (f"# Rates\n\n{_rates_page()}", "latest October 2026 rate"),  # a named period
        # The table is not about the question: a changelog for a policy question.
        (f"# Returns\n\n{filler}\n\n## Changelog\n\n{changes}", "current return policy"),
    ):
        excerpt = select(page, query, 1500)
        assert excerpt.note == ""
        assert excerpt.text == _without_pick(monkeypatch, page, query, 1500)


@pytest.mark.parametrize(
    ("row", "key"),
    [
        ("2026-Nov 11/02 4.153", (2026, 11, 0)),
        ("| 2026-11-23 | 3.6 |", None),  # a table row's date is read from its first cell
        ("23/11/2026 3.6", (2026, 11, 23)),
        ("- **Nov 23, 2026** Rates fell", (2026, 11, 23)),
        ("Q3 2026 4.3", (2026, 9, 0)),
        ("2025-26 3.1", None),  # a fiscal year span
        ("Release Date: 11/24/2026", None),
        ("2026-11-23", None),  # a date alone is not a row
    ],
)
def test_the_date_a_row_opens_with(row: str, key: tuple[int, int, int] | None) -> None:
    assert row_date(row) == key
