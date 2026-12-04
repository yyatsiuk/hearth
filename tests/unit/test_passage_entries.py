import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.entries import option_entries
from hearth.answers.passages.select import select


def test_named_offices_keep_their_fields_on_both_sides_of_the_page_budget() -> None:
    page = (
        "# Directory\n\n### The Address Hall\n\n- Counter\n\nPhone: 77\n\n"
        "### Larch\n\n- Counter\n\nPhone: 18\n\n[Directions](https://example.org/18)\n\n"
        "### Elm\n\n- Counter\n\nPhone: 30"
    )
    for limit in (125, 500):
        text = select(page, "Larch address phone 12345", limit).text
        assert text == (
            "# Directory\n\n### Larch\n\n- Counter\n\nPhone: 18\n\n[Directions](https://example.org/18)"
        )
    text = select(page, "Larch and Elm phone", 500).text
    assert "### Larch" in text and "### Elm" in text and "The Address Hall" not in text


def test_entry_labels_can_name_short_values_and_hyphenated_line_names() -> None:
    page = "# Routes\n\n**Line 2-Green**\n\nFirst: 07:00\n\n**Line 1-Blue**\n\nFirst: 05:30"
    text = select(page, "Line 1 Blue first departure", 300).text
    assert "Line 1-Blue" in text and "05:30" in text and "07:00" not in text


_SEAL_DEFINITION = "A check value for transmission errors."
_SEAL_ROW = "| Seal | A four-byte value for each record. |"


def _record_manual(*, note: bool, first_row: bool = False) -> str:
    seal = f"**Seal**\n\n{_SEAL_DEFINITION}"
    guard = f"**Guard**\n\n{_SEAL_DEFINITION}"
    if note:
        seal += "\n\nNote\n\nCompare both copies."
        guard = "**Guard**\n\nA marker for incomplete writes.\n\nNote\n\nInspect the last field."
    tag = "| Tag | One letter. |"
    rows = (_SEAL_ROW, tag) if first_row else (tag, _SEAL_ROW)
    table = "\n".join(("| Field | Description |", "| --- | --- |", *rows))
    return "\n\n".join(("# Handbook", "## Terms", seal, guard, "## Record layout", table))


@pytest.mark.parametrize(
    ("note", "first_row"),
    [(True, False), (False, False), (True, True)],
    ids=["note", "no-note", "first-row"],
)
def test_named_entry_leaves_room_for_a_fact_elsewhere(note: bool, first_row: bool) -> None:
    page = _record_manual(note=note, first_row=first_row)
    assert _SEAL_ROW in select(page, "How many bytes long is the seal of a record?", 300).text


def test_definition_question_keeps_only_the_named_entry() -> None:
    page = _record_manual(note=False)
    text = select(page, "What is the Seal check value?", 500).text
    assert text == f"# Handbook\n\n## Terms\n\n**Seal**\n\n{_SEAL_DEFINITION}"


def test_ranking_can_quote_the_answer_beyond_a_named_entry_opening() -> None:
    answer = "The seal of a record is four bytes long."
    page = _record_manual(note=True).replace(
        "Compare both copies.", "Compare both copies. " * 15 + answer
    )
    assert answer in select(page, "How many bytes long is the seal of a record?", 200).text


def test_named_entry_can_yield_to_a_fitting_part_of_a_fence() -> None:
    glossary = _record_manual(note=True).partition("## Record layout")[0]
    answer = "The seal of a record is four bytes long."
    page = glossary + "## Format\n\n```\n" + "Padding for a field.\n\n" * 22 + answer + "\n```"
    assert answer in select(page, "How many bytes long is the seal of a record?", 200).text


def test_month_names_under_different_years_keep_the_requested_year() -> None:
    page = (
        "# Public meetings\n\n## 2025 calendar\n\n**November**\n\nRoom: Annex\n\n"
        "**December**\n\nRoom: Annex\n\nDays 9-10\n\n## 2026 calendar\n\n"
        "**November**\n\nDates pending\n\n**December**\n\nDays 8-9"
    )
    for limit in (125, 500):
        text = select(page, "December 8-9 2026", limit).text
        assert "## 2026 calendar" in text and "Days 8-9" in text
        assert "2025 calendar" not in text and "November" not in text and "9-10" not in text


def test_ordinary_chapter_named_incidentally_does_not_hide_an_answer() -> None:
    page = (
        "# Workshop\n\n## Rope\n\nSoft twine is sold by length.\n\n[Learn more](https://example.org/rope)\n\n"
        "## Fixtures\n\nFit the rope to the spindle with a clamp.\n\n[Learn more](https://example.org/fixtures)"
    )
    assert "with a clamp" in select(page, "how to fit the rope to the spindle", 300).text


def test_incidental_heading_elsewhere_does_not_hide_a_named_office() -> None:
    page = (
        "# Directory\n\n## Larch\n\nPhone: 101\n\n## Elm\n\nPhone: 202\n\n"
        "## Questions\n\n### Address\n\nWhy is my address required?\n\n"
        "### Status\n\nWhen does my order ship?"
    )
    text = select(page, "Larch address phone", 500).text
    assert "Phone: 101" in text and "Phone: 202" not in text and "Questions" not in text


def test_document_links_beat_an_introduction_and_keep_their_addresses() -> None:
    page = (
        "# Plate A-7\n\n## Download instructions\n\nDownload a PDF viewer for plate A-7.\n\n"
        "## Plates and downloads\n\n"
        "[Plate A-7 (PDF)](https://example.org/plate.pdf)\n\n"
        "[Instructions for plate A-7 (PDF)](https://example.org/notes.pdf)\n\n"
        "## Dates\n\nNew this year."
    )
    text = select(page, "Plate A-7 PDF download instructions", 450).text
    assert text.startswith("# Plate A-7\n\n## Plates and downloads")
    assert "plate.pdf)" in text and "notes.pdf)" in text and "PDF viewer" not in text
    # Only the URL names the requested document.
    other = page.replace("Plate A-7 (PDF)", "News").replace(
        "Instructions for plate A-7 (PDF)", "Fees"
    )
    assert "PDF viewer" in select(other, "Plate A-7 PDF download instructions", 450).text


def test_a_named_price_can_be_the_first_row_in_a_table_without_column_labels() -> None:
    page = (
        "# Park\n\n## Tickets\n\n| Day admission | 18 €† |\n| --- | --- |\n"
        "| Night admission | 12 € |\n\n† Includes trail access.\n\n"
        "## Questions\n\nBuy a day admission ticket online."
    )
    result = select(page, "ticket price day admission", 800)
    assert not result.absent and "† Includes trail access." in result.text
    text = result.text
    assert "## Tickets" in text and "| Day admission | 18 €† |" in text
    assert "Questions" not in text and "Night admission" not in text


def test_link_match_fits_even_after_a_long_section_introduction() -> None:
    docs = "## Forms and downloads\n\n"
    links = "[Form B-8 (PDF)](/form.pdf)\n\n[Instructions for form B-8 (PDF)](/notes.pdf)"
    page = (
        "# Handbook\n\n"
        + docs
        + ("A copy can be printed before the meeting. " * 10)
        + "\n\n"
        + links
    )
    text = select(page, "form B-8 PDF download instructions", 145).text
    assert len(text) <= 145 and "/notes.pdf)" in text and "/form.pdf)" in text


def test_a_compound_option_names_its_full_entry_including_subsections() -> None:
    page = (
        "# Kiln\n\n## Pump controls\n\n### `--heat`\n\nMode: flash\n\n"
        "### `--chill`\n\nMode: cool\n\n## Oven controls\n\n"
        "### `--heat-hold`\n\nRelease note 3.\n\nThe relay stays closed.\n\n"
        "#### Allowed values\n\n- slow\n- fast\n\n### `--off`\n\nStop the fan.\n\n## Notes\n\n"
        + "The pulse and heat controls are on the front. "
        * 50
    )
    for budget in (350, 30_000):
        excerpt = select(page, "Which values are allowed for --heat-hold?", budget)
        assert "The relay stays closed." in excerpt.text
        assert "- slow" in excerpt.text and "- fast" in excerpt.text
        assert "### `--heat-hold`" in excerpt.text


def test_option_fragments_and_duplicate_declarations_cannot_reserve_a_section() -> None:
    chapter = "### `RATE_MODE`\n\nThe transport uses a fixed rate."
    source = "# Index\n\n## Copper\n\n" + chapter + "\n\n## Fiber\n\nSee the table."
    page = blocks(source, 1000)
    assert option_entries(page, "When should I enable RATE_MODE?")
    assert not option_entries(page, "When should I enable RATE_MODE_AUTO?")
    assert not option_entries(page, "When should I enable PRE-RATE_MODE?")
    for query in ("open bin/RATE_MODE", "set RATE_MODE+AUTO"):
        assert not option_entries(page, query)
    assert not option_entries(page, "When should I enable rate_mode?")
    assert not option_entries(blocks(source + "\n\n" + chapter, 1000), "RATE_MODE")
