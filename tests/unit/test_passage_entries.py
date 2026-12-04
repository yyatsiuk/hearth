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


def _glossary(*, note: bool) -> str:
    seal = f"**Seal**\n\n{_SEAL_DEFINITION}"
    guard = f"**Guard**\n\n{_SEAL_DEFINITION}"
    if note:
        seal += "\n\nNote\n\nCompare both copies."
        guard = "**Guard**\n\nA marker for incomplete writes.\n\nNote\n\nInspect the last field."
    return "\n\n".join(("## Terms", seal, guard))


def _record_manual(*, note: bool, first_row: bool = False) -> str:
    tag = "| Tag | One letter. |"
    rows = (_SEAL_ROW, tag) if first_row else (tag, _SEAL_ROW)
    table = "\n".join(("| Field | Description |", "| --- | --- |", *rows))
    return "\n\n".join(("# Handbook", "## Record layout", table, _glossary(note=note)))


@pytest.mark.parametrize(
    ("note", "first_row"),
    [(True, False), (False, False), (True, True)],
    ids=["note", "no-note", "first-row"],
)
def test_named_entry_precedes_its_table_answer(note: bool, first_row: bool) -> None:
    page = _record_manual(note=note, first_row=first_row)
    text = select(page, "How many bytes long is the seal of a record?", 300).text
    opening = f"# Handbook\n\n## Terms\n\n**Seal**\n\n{_SEAL_DEFINITION}"
    if note:
        opening += "\n\nNote\n\nCompare both copies."
    assert text.startswith(opening)
    assert _SEAL_ROW in text[len(opening) :]


def test_definition_question_keeps_only_the_named_entry() -> None:
    page = _record_manual(note=False)
    text = select(page, "What is the Seal check value?", 500).text
    assert text == f"# Handbook\n\n## Terms\n\n**Seal**\n\n{_SEAL_DEFINITION}"


def test_named_table_row_beats_another_field_that_mentions_its_name() -> None:
    length = "| Length | The number of bytes in a record, excluding the seal. |"
    page = _record_manual(note=True).replace("| Tag | One letter. |", length)
    text = select(page, "What is the number of bytes in the seal of a record?", 500).text
    assert _SEAL_ROW in text and length not in text


def test_ranking_can_quote_the_answer_beyond_a_named_entry_opening() -> None:
    answer = "The seal of a record is four bytes long."
    page = _record_manual(note=True).replace(
        "Compare both copies.", "Compare both copies. " * 15 + answer
    )
    text = select(page, "How many bytes long is the seal of a record?", 200).text
    assert text.startswith(f"# Handbook\n\n## Terms\n\n**Seal**\n\n{_SEAL_DEFINITION}\n\nNote")
    assert answer in text and len(text) <= 200


def test_named_entry_precedes_a_fitting_part_of_a_fence() -> None:
    glossary = "# Handbook\n\n" + _glossary(note=True) + "\n\n"
    answer = "The seal of a record is four bytes long."
    page = glossary + "## Format\n\n```\n" + "Padding for a field.\n\n" * 22 + answer + "\n```"
    text = select(page, "How many bytes long is the seal of a record?", 300).text
    assert text.startswith(f"# Handbook\n\n## Terms\n\n**Seal**\n\n{_SEAL_DEFINITION}")
    assert answer in text and len(text) <= 300


_LARCH = "## Sites\n\n### Larch\n\nAddress: 18 Oak Road\n\nHours: 9-5\n\nPhone: 101"
_DIRECTORY = _LARCH + "\n\n### Elm\n\nAddress: 35 Elm Road\n\nHours: 10-6\n\nPhone: 202"


def test_office_visit_sentence_omits_unrelated_prose_even_when_the_paragraph_fits() -> None:
    visit = "Visitors to the Larch office should bring a pass."
    unrelated = "The west wing will be repainted in winter."
    page = f"{_DIRECTORY}\n\n## Visitors\n\n{visit} {unrelated}"
    text = select(page, "Where is the Larch office?", 900).text
    assert text.startswith(_LARCH) and visit in text and unrelated not in text


@pytest.mark.parametrize("mentions", [1, 3])
def test_office_leads_and_only_one_mention_supplies_the_family_noun(mentions: int) -> None:
    notes = (
        "Bring a pass to the Larch office.",
        "Buses serve the Larch office.",
        "The Larch office has a ramp.",
    )[:mentions]
    page = "\n\n".join(f"## Notice {i}\n\n{note}" for i, note in enumerate(notes))
    text = select(page + "\n\n" + _DIRECTORY, "Where is the Larch office?", 900).text
    assert text.startswith(_LARCH)
    assert sum(note in text[len(_LARCH) :] for note in notes) == 1


def test_purpose_question_retains_the_definition_and_adds_the_purpose() -> None:
    glossary = "# Handbook\n\n" + _glossary(note=False)
    statement = "The seal serves this purpose during transit."
    page = "## Usage\n\n" + statement + "\n\n" + glossary
    text = select(page, "What is the purpose of the seal?", 500).text
    assert text.startswith(f"# Handbook\n\n## Terms\n\n**Seal**\n\n{_SEAL_DEFINITION}")
    assert statement in text


def test_office_alone_when_nothing_can_add_a_missing_word() -> None:
    note = "## Visitors\n\n" + "The Larch office accepts visitors with a pass. " * 3
    page = note + "\n\n" + _DIRECTORY
    for query, limit in (
        ("Larch phone", 900),  # The record covers the question.
        ("Larch fax", 900),  # The missing word never occurs.
        ("Larch office", len(_LARCH) + 5),  # The record fits, the mention does not.
    ):
        assert select(page, query, limit).text == _LARCH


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


def test_supplement_counts_the_heading_and_keeps_the_subject_with_its_answer() -> None:
    notice = "The Larch team handles deliveries. Use the transit desk for crates."
    page = (
        "## Freight\n\n" + notice + "\n\n## Travel\n\nShip freight through Larch.\n\n" + _DIRECTORY
    )
    text = select(page, "Larch transit freight", 500).text
    assert text.startswith(_LARCH)
    assert notice in text and "## Travel" not in text


def test_a_missing_field_belongs_to_its_own_table_row_or_record() -> None:
    table = "## Contacts\n\n| Site | Method |\n| --- | --- |\n| Larch | Phone |\n| Elm | Fax: 907 |"
    page = _DIRECTORY + "\n\n" + table
    assert select(page, "Larch fax", 500).text == _LARCH
    south = _DIRECTORY.replace("## Sites", "## South").replace("Hours: 9-5", "Fax: 907")
    north = _DIRECTORY.replace("## Sites", "## North")
    assert "Fax: 907" not in select(north + "\n\n" + south, "North Larch fax", 500).text


def test_a_heading_identifies_its_value_and_an_entry_owns_its_late_field() -> None:
    page = _DIRECTORY + "\n\n## Larch fax\n\n555-1234"
    assert "555-1234" in select(page, "Larch fax", 500).text
    continuation = "\n\n" + "Read the visitor handbook. " * 20 + "Fax: 303."
    page = _DIRECTORY.replace("Phone: 101", "Phone: 101" + continuation)
    text = select(page, "Larch fax", 140).text
    assert text.startswith(_LARCH) and "Fax: 303." in text


def test_an_informative_sentence_beats_a_bare_mention_in_the_same_passage() -> None:
    detail = "The Larch office offers visitor parking across the street from the entrance."
    page = "## Travel\n\nLarch office. " + detail + "\n\n" + _DIRECTORY
    text = select(page, "Larch office", 500).text
    assert detail in text and "Larch office. " not in text


def test_duplicate_bold_names_keep_the_owner_named_in_the_question() -> None:
    records = (
        "**Larch**\n\nAddress: Oak Road\n\nPhone: 101\n\n**Elm**\n\nAddress: Elm Road\n\nPhone: 202"
    )
    south = records.replace("Phone: 101", "Larch fax: 303")
    page = f"## North offices\n\n{records}\n\n## South offices\n\n{south}"
    text = select(page, "North Larch fax", 500).text
    assert "Phone: 101" in text and "Larch fax: 303" not in text
