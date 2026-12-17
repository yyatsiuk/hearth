"""A reply that would hold only headings and label lines continues into what follows them."""

from hearth.answers.passages.select import select

_NOISE = "Subscribe to the newsletter for weekly updates from the box office. " * 120


def _chart(rows: int = 30) -> str:
    header = "| Rank | Release | Gross |\n| --- | --- | --- |\n"
    body = "\n".join(f"| {n} | Film number {n} | ${100 - n},000 |" for n in range(1, rows + 1))
    return (
        "# Weekend 4\n\n#### January 27-29, 1995\n\nWeekend Chart\n\n#### Key\n\n"
        f"{header}{body}\n\n## About\n\n{_NOISE}"
    )


def test_a_date_heading_alone_brings_the_chart_below_it() -> None:
    text = select(_chart(), "number one film weekend January 27-29 1995", 4600).text
    assert "| 1 | Film number 1 | $99,000 |" in text
    assert "| Rank | Release | Gross |" in text
    # A modest continuation, not the page.
    assert len(text) <= 2000 and "Subscribe" not in text


def test_a_chart_continuation_stops_at_the_end_of_a_short_table() -> None:
    text = select(_chart(3), "number one film weekend January 27-29 1995", 4600).text
    assert "Film number 3" in text and "Subscribe" not in text


def test_a_fact_lookup_with_its_value_stays_short() -> None:
    fact = "The bridge was completed in 1932 and spans 503 metres."
    page = f"# Bridge\n\n## Facts\n\n{fact}\n\n{_NOISE}"
    assert select(page, "when was the bridge completed", 4600).text.endswith("503 metres.")
    assert len(select(page, "when was the bridge completed", 4600).text) < 200


def test_an_answer_of_a_few_words_does_not_bring_the_next_section() -> None:
    book = "# The Old Harbour\n\n## Author\n\nJane Doe\n\n## Reviews\n\nOne reader found it slow."
    page = f"{book}\n\n{_NOISE}"
    text = select(page, "author", 4600).text
    assert text.endswith("Jane Doe")


def test_an_empty_section_is_not_answered_with_the_next_one() -> None:
    for after in (
        "We deliver on weekdays in the valley.",
        "| Day | Fee |\n| --- | --- |\n| Monday | $4 |",
    ):
        page = f"# Shop\n\n## Opening hours\n\n## Delivery\n\n{after}\n\n{_NOISE}"
        text = select(page, "opening hours", 4600).text
        assert "## Opening hours" in text or after not in text
