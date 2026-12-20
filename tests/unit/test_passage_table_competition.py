"""An incidental row label must leave room for passages answering the question."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.passages.history import History, remember
from hearth.answers.passages.select import select, selection
from hearth.engine.content import content_units
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page


def test_incidental_row_yields_to_benchmark_passage() -> None:
    question = "Cobalt wide 37.2 61.9 Fennel Ochre"
    result = "Cobalt (wide) scored 37.2 and 61.9, ahead of Fennel and Ochre."
    source = (
        "## Case sizes\n\n| Case | Capacity |\n| --- | --- |\n"
        "| Narrow | 8 |\n| Wide | 12 |\n\n"
        + "Spare parts are stored in the workshop.\n\n" * 8
        + f"## Trial results\n\n{result}"
    )

    excerpt = select(source, question, 120)

    assert result in excerpt.text
    assert len(excerpt.text) <= 120


def test_incidental_row_yields_to_evidence_across_passages() -> None:
    first = "Marigold reached the southern ridge."
    second = "Juniper reported the hinge intact."
    source = (
        "## Color codes\n\n| Code | Count |\n| --- | --- |\n| Amber | 12 |\n| Gray | 15 |\n\n"
        + "The inspection takes place on a regular schedule.\n\n" * 8
        + f"## Traverse\n\n{first}\n\n## Repair\n\n{second}"
    )

    excerpt = select(source, "Amber Marigold Juniper", 230)

    assert first in excerpt.text and second in excerpt.text
    assert len(excerpt.text) <= 230


def test_two_word_query_can_identify_a_stronger_passage() -> None:
    note = "Amber cracking starts when the resin cools."
    source = (
        "| Color | Shelves |\n| --- | --- |\n| Amber | 10 |\n| Gray | 12 |\n\n"
        + "The remaining samples are being cataloged.\n\n" * 5
        + note
    )

    assert note in select(source, "amber cracking", 100).text


@pytest.mark.parametrize(
    ("table", "query"),
    [
        ("| Form | Charge |\n| --- | --- |\n| 351 | $40 |", "351 hinge receipt replacement"),
        (
            "## Repair log\n\n| Code | Charge |\n| --- | --- |\n| P | $40 |",
            "repair log hinge receipt replacement",
        ),
        (
            "| Item | 15 months |\n| --- | --- |\n| P | $40 |",
            "15 months hinge receipt replacement",
        ),
    ],
)
def test_table_yields_when_specific_details_are_elsewhere(table: str, query: str) -> None:
    passage = "Request a replacement hinge using the original receipt."
    source = table + "\n\n## Warranty\n\n" + passage

    assert passage in select(source, query, 150).text


def test_section_heading_corroborates_a_body_match() -> None:
    source = (
        "| Pigment | Count |\n| --- | --- |\n| Sienna | 4 |\n| Slate | 5 |\n\n"
        "## Early flaking\n\nSienna loses adhesion after just one coat."
    )

    assert "loses adhesion" in select(source, "sienna early flaking", 100).text


def test_focus_competes_with_citable_rows_in_an_oversized_table() -> None:
    source = (
        "| Pigment | Count |\n| --- | --- |\n| Sienna | 4 |\n| Slate | 5 |\n\n"
        "## Pigment trials\n\n| Specimen | Result |\n| --- | --- |\n"
        + "| Control | No damage |\n" * 100
        + "| Foil | Sienna showed cracking after the frost cycle. |"
    )
    query = "sienna cracking frost cycle"
    url = "https://example.com/pigments"
    doc = page(url, text=source)
    response = SearchResponse(query=query, results=(SearchResult(url=url, title="Pigments"),))

    answer = render(response, (doc,), query, 1000)

    assert "| Foil | Sienna showed cracking after the frost cycle. |" in answer
    assert len(answer) <= 1000

    history: History = {}
    picked = selection(source, query, 1000, seen=history)
    row = "| Foil | Sienna showed cracking after the frost cycle. |"
    assert "| Specimen | Result |\n| --- | --- |\n" + row in picked.excerpt.text
    assert len(picked.excerpt.text) <= 1000
    selected = next(block for block in picked.visible if block.text == row)
    assert selected.start == source.index(row)
    assert selected.word_start == content_units(source[: selected.start])
    remember(history, picked.visible, url)
    again = selection(source, query, 1000, seen=history)
    assert row not in again.excerpt.text and url in again.earlier


@pytest.mark.parametrize("query", ["amber pigment cracking", "amber pigment cracking humidity"])
def test_stronger_passage_can_add_one_more_term(query: str) -> None:
    result = "Amber pigment cracking starts when the resin cools."
    source = (
        "## Pigment tests\n\n| Pigment | Count |\n| --- | --- |\n| Amber | 4 |\n\n"
        f"## Results\n\n{result}"
    )

    assert result in select(source, query, 120).text


def test_omitted_rows_point_to_the_real_table_section() -> None:
    source = (
        "# Notes\n\n## Colors\n\n| Color | Count |\n| --- | --- |\n| Sienna | 4 |\n\n"
        "## Trials\n\n| Sample | Result |\n| --- | --- |\n"
        + "".join(f"| {i} | Sienna showed cracking after frost. |\n" for i in range(8))
    )
    selected = selection(
        source, "Sienna cracking frost", 135, names={1: "Notes", 2: "Colors", 3: "Trials"}
    )

    assert "showed cracking after frost" in selected.excerpt.text
    assert "Trials" in selected.excerpt.more
    assert selected.excerpt.more_sections == 1
    assert len(selected.excerpt.text) <= 135


@pytest.mark.parametrize("limit", [80, 100, 135])
@pytest.mark.parametrize(
    ("label", "field", "value", "subject"),
    [("AB-37", "Fee", "$40", "renewal fee"), ("Maple", "Fare", "$12", "adult fare")],
)
def test_a_table_reference_cannot_replace_the_requested_value(
    label: str, field: str, value: str, subject: str, limit: int
) -> None:
    source = (
        f"## Charges\n\n| Item | {field} |\n| --- | --- |\n| {label} | {value} |\n| Elm | $14 |\n\n"
        + "This revision supersedes last month's edition.\n\n" * 4
        + f"## Notes\n\nThe {subject} for {label} is shown in the charges table."
    )
    excerpt = select(source, f"How much is the {subject} for {label}?", limit)

    assert f"| {label} | {value} |" in excerpt.text
    assert len(excerpt.text) <= limit


def test_note_with_a_table_reference_can_still_supply_an_exception() -> None:
    note = "The night fare for Maple is $9 during repairs. See the charges table."
    source = (
        "## Charges\n\n| Stop | Fare |\n| --- | --- |\n| Maple | $12 |\n| Elm | $14 |\n\n"
        + "Timetables are revised annually.\n\n" * 4
        + f"## Notes\n\n{note}"
    )
    assert note in select(source, "Maple night fare during repairs", 100).text


def test_a_glossary_entry_yields_to_the_passage_that_answers() -> None:
    # Four short lines in a row read as label, value, label, value. A list of
    # abbreviations has that shape, and two of its entries can name words of the question.
    answer = (
        "The clerk must set the holding period of a kiln permit determination, "
        "which may not be shorter than 30 days."
    )
    source = (
        "## Abbreviations\n\n"
        "HOLD Heritage Order Ledger Docket\n\nJRB Joint Review Board\n\n"
        "KPD Kiln Permit Determination\n\nLRA Ledger Review Act\n\n"
        + "The committee met on a regular schedule.\n\n" * 40
        + f"## Permits\n\n{answer}"
    )
    question = "What holding period does the HOLD rule set for a kiln permit determination?"

    excerpt = select(source, question, 600)

    assert answer in excerpt.text
    assert len(excerpt.text) <= 600


def test_a_requested_field_keeps_its_focused_answer() -> None:
    source = (
        "## Details\n\nWeight\n\n7.2 ounces\n\nBattery\n\n4,700 mAh\n\n"
        + "The case ships in recycled packaging.\n\n" * 40
        + "## Reviews\n\nOwners mention the weight and the battery in passing."
    )

    excerpt = select(source, "weight battery", 200)

    assert "7.2 ounces" in excerpt.text and "4,700 mAh" in excerpt.text
    assert "Owners mention" not in excerpt.text
