"""A table the question names by its subject is kept, with the line that dates it."""

from hearth.answers.passages.select import select

_PROSE = "\n\n".join(
    f"Paragraph {n}: the expense ratio and the total return of a fund change over time, "
    "and past total return is no guarantee of future average annual results."
    for n in range(12)
)


def test_tables_named_by_their_heading_are_kept_with_their_as_of_line() -> None:
    # Both the prose and the tables mention returns and expenses. The values and dates
    # appear together under the table headings.
    years = "\n".join(f"| {2025 - n} | {n}.10% | {n}.20% |" for n in range(15))
    page = (
        f"# QZV Fund\n\n## Overview\n\n{_PROSE}\n\n## Performance and fees\n\n### Total returns"
        "\n\n*as of 10/31/2026*\n\nAverage annual\n\n|  | 1-yr | 10-yr |\n| --- | --- | --- |\n"
        "| QZV (NAV) | 12.07% | 15.40% |\n\n*as of 12/31/2025*\n\n| Year | Capital | Income |\n"
        f"| --- | --- | --- |\n{years}\n\n### Expense ratio\n\n| QZV | 0.03% |\n| --- | --- |\n\n"
        f"## Literature\n\n{_PROSE}"
    )
    query = "expense ratio; 10 year average annual total return as of; top ten holdings"
    text = select(page, query, 1500).text
    assert "*as of 10/31/2026*" in text and "| QZV (NAV) | 12.07% | 15.40% |" in text
    assert "| QZV | 0.03% |" in text


def test_the_latest_year_table_under_a_named_subject_is_kept() -> None:
    # federalreserve.gov open market page, 2026-11-26: the target range table was cut and
    # paragraphs mentioning the range were shown.
    prose = "\n\n".join(
        f"Note {n}: the FOMC set the target range for the federal funds rate and adjusted "
        "the rate paid on reserve balances to keep the federal funds rate in the range."
        for n in range(10)
    )
    tables = "\n\n".join(
        f"#### {year}\n\n| Date | Increase | Decrease | Level (%) |\n| --- | --- | --- | --- |\n"
        f"| September {n + 10} | 25 | 0 | {level} |"
        for n, (year, level) in enumerate((("2026", "3.75-4.00"), ("2025", "3.50-3.75")))
    )
    page = (
        f"# Open Market Operations\n\n{prose}\n\n#### FOMC's target federal funds rate or "
        f"range, change (basis points) and level\n\n{tables}\n\n#### Notes\n\n{prose}"
    )
    text = select(page, "December 8-9 2026; target range for the federal funds rate", 1500).text
    assert "FOMC's target federal funds rate or range" in text and "3.75-4.00" in text
