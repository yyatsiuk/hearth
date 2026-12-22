"""A list a question asks about is shown whole, or the asked part of it, before other blocks."""

from hearth.answers.passages.select import select

# Paragraphs that match the questions well enough to take the reply's room.
_PROSE = "\n\n".join(
    f"Paragraph {n}: the harbour clubs and their regatta titles are discussed at length, "
    "with the most repeated champions, the followers each crew account gathered and the "
    "agency that keeps the records of every season."
    for n in range(30)
)


def _link(text: str) -> str:
    return f"[{text}](https://example.com/wiki/{text.replace(' ', '_')}_(harbour_club))"


def _champions(remark: str = "") -> str:
    rows = "\n".join(
        f"| {_link(f'Crew {chr(65 + n)}')} | {9 - n % 8} | {_link(f'Harbour {n}')} "
        f"| {remark if n == 3 else ''} |"
        for n in range(24)
    )
    return (
        "## Repeat champions\n\n| Crew | Titles | Home | Remark |\n| --- | --- | --- | --- |\n"
        + rows
    )


def _page(*sections: str) -> str:
    return "# Regatta\n\n" + _PROSE + "\n\n" + "\n\n".join(sections)


def _crews(text: str) -> int:
    return sum(f"Crew {chr(65 + n)}" in text for n in range(24))


def test_a_list_that_fits_as_plain_text_is_shown_before_other_blocks() -> None:
    source = _page(_champions())

    excerpt = select(source, "repeat champions with the most titles", 2400)

    assert _crews(excerpt.text) == 24, excerpt.text
    assert "All 24 rows shown" in excerpt.text and len(excerpt.text) <= 2400


def test_a_word_of_one_description_cell_does_not_name_a_row() -> None:
    source = _page(_champions(remark="sailing agency crew"))

    excerpt = select(source, "repeat champions titles by agency", 2400)

    assert _crews(excerpt.text) == 24, excerpt.text


def test_one_heading_word_leaves_a_description_cell_able_to_name_a_row() -> None:
    source = "# Regatta\n\n" + _champions(remark="sailing agency crew")

    text = select(source, "titles agency", 2400).text

    assert "Crew D" in text and "All 24 rows shown" not in text


def test_one_named_row_of_the_list_does_not_bring_the_whole_list() -> None:
    source = _page(_champions())

    text = select(source, "titles of Crew D", 2400).text

    assert "Crew D" in text and "All 24 rows shown" not in text


_KINDS = ("Sculling", "Sailing", "Rowing", "Canoe", "Kayak", "Paddle", "Yawl", "Skiff")


def _winners() -> str:
    rows = "\n".join(
        f"| {year} | {kind} | {_link(f'Skipper {year} {kind}')} | {_link(f'Boat {year} {kind}')} |"
        for year in range(2009, 2027)
        for kind in _KINDS
    )
    return "## Winners\n\n| Year | Class | Skipper | Boat |\n| --- | --- | --- | --- |\n" + rows


def test_a_class_the_question_names_gets_all_its_rows() -> None:
    excerpt = select(_page(_winners()), "Kayak winners by year", 2400)

    assert all(f"Skipper {year} Kayak" in excerpt.text for year in range(2009, 2027)), excerpt.text
    assert "Skipper 2015 Rowing" not in excerpt.text and len(excerpt.text) <= 2400
    assert excerpt.omitted_rows == 18 * 7


def test_a_table_with_no_row_of_the_asked_class_is_counted_as_left_out() -> None:
    juniors = "\n".join(
        f"| {year} | {kind} | {_link(f'Junior {year} {kind}')} | {_link(f'Hull {year}')} |"
        for year in range(2009, 2027)
        for kind in ("Dinghy", "Cutter", "Ketch")
    )
    columns = "| Year | Class | Skipper | Boat |\n| --- | --- | --- | --- |\n"

    excerpt = select(
        _page(_winners(), "## Junior winners\n\n" + columns + juniors), "Kayak winners", 2400
    )

    assert "All 18 rows with Kayak shown" in excerpt.text, excerpt.text
    assert excerpt.omitted_rows == 18 * 7 + 18 * 3


def test_two_years_the_question_names_get_all_their_rows() -> None:
    excerpt = select(_page(_winners()), "2026 2025 winners", 2400)

    for year in (2025, 2026):
        assert all(f"Skipper {year} {kind}" in excerpt.text for kind in _KINDS), excerpt.text
    assert "Skipper 2020 Kayak" not in excerpt.text and len(excerpt.text) <= 2400


def test_a_class_and_a_year_keep_the_rows_that_have_both() -> None:
    excerpt = select(_page(_winners()), "Kayak winner 2019", 2400)

    assert "Skipper 2019 Kayak" in excerpt.text
    assert "All 18 rows" not in excerpt.text and "All 8 rows" not in excerpt.text


def test_a_part_that_cannot_fit_is_left_as_it_was() -> None:
    excerpt = select(_page(_winners()), "Kayak winners by year", 500)

    assert len(excerpt.text) <= 500 and "with Kayak shown" not in excerpt.text


def test_a_list_does_not_take_the_rows_of_a_list_the_words_fit_as_well() -> None:
    halves = [
        f"## Repeat champions, {half}\n\n| Crew | Titles | {half} quay |\n| --- | --- | --- |\n"
        + "\n".join(f"| {_link(f'{half} {n}')} | {n} | {_link(f'Quay {n}')} |" for n in range(24))
        for half in ("north", "south")
    ]

    text = select(_page(*halves), "repeat champions with titles between 7 and 9", 2400).text

    assert "All 24 rows shown" in text and "south 0]" in text, text


def test_a_fact_box_is_not_a_list_to_complete() -> None:
    facts = "\n".join(f"| Field {n} | {_link(f'Value {n}')} |" for n in range(20))
    box = "## Spring regatta\n\n| Fact | Value 3 |\n| --- | --- |\n" + facts

    text = select(_page(box), "who won the first spring regatta, Value 7", 2400).text

    assert "rows shown" not in text
