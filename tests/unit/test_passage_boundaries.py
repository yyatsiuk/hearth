"""Passage boundaries keep a field's value and a table's qualification in view."""

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.select import select
from hearth.answers.passages.sentences import prose_parts
from hearth.answers.passages.table_captions import flattened_table


def test_list_wrapped_spec_heading_keeps_its_first_value() -> None:
    page = (
        "# Measurements\n\n- ## Cabinet\n\n  - - ### Weight with tray\n\n"
        "      Approx. 3.7 kilograms\n    - ### Capacity\n\n      11 litres\n\n"
        "## Other tests\n\n" + "The door closed without a sound. " * 50
    )
    text = select(page, "weight with tray kilograms capacity", 160).text
    assert "### Weight with tray\n\n      Approx. 3.7 kilograms" in text
    capacity = select(page, "capacity", 120).text
    assert "### Capacity\n\n      11 litres" in capacity


@pytest.mark.parametrize(
    ("text", "limit"),
    [
        ("Measurements were approx. five units apart from the gauge.", 26),
        ("The timing (one vs. three) persisted after reboot.", 20),
        ("The timing [one (or two words) and three] persisted.", 25),
    ],
)
def test_prose_cuts_outside_comparisons_and_after_the_expansion(text: str, limit: int) -> None:
    parts = list(prose_parts(text, limit))
    assert " ".join(part for _, part in parts) == text
    for start, part in parts:
        assert text[start : start + len(part)] == part
        assert not part.endswith(("approx.", "vs."))
        assert part.count("(") == part.count(")")
        assert part.count("[") == part.count("]")


def test_abbreviation_in_intro_does_not_separate_its_value_from_example() -> None:
    page = "The dial showed approx. four units:\n\n```\nread_dial()\n```"
    assert blocks(page, 500)[0].text == "The dial showed approx. four units:"


def test_selected_table_keeps_its_caption_and_keyed_footnotes() -> None:
    source = (
        "# Observations\n\n### BOX 2. Operating notes\n\n"
        + "Warm up first. " * 40
        + "\n\n**TABLE. Recorded measurements**\n\n"
        "| Sample | Voltage |\n| --- | --- |\n| Quartz† | 100 |\n| Flint | 50 |\n\n"
        "† Measured after cooling.\n\nAn unrelated paragraph follows."
    )
    text = select(source, "quartz voltage", 250).text
    assert "**TABLE. Recorded measurements**" in text
    assert "Quartz† | 100" in text and "† Measured after cooling." in text
    assert "unrelated" not in text


def test_named_list_item_ends_at_unindented_sibling_text() -> None:
    source = (
        "# API\n\n- ### spinWheel\n\n  Parameters: a turn.\n\n"
        "This paragraph is outside the list.\n\n- ### setClock\n\n  Parameters: an hour."
    )
    result = select(source, "spinWheel signature parameters", 300)
    assert "Parameters: a turn." in result.text and "outside the list" not in result.text


def test_selected_section_skips_an_empty_subheading_at_its_end() -> None:
    page = (
        "# Manual\n\n## Bench procedure\n\nCalibrate the fixture.\n\n### Spare parts\n\n"
        "## Other procedure\n\nTighten the bolts."
    )
    text = select(page, "bench procedure", 300).text
    assert "Calibrate the fixture." in text and "Spare parts" not in text


def test_a_projected_row_keeps_its_markdown_footnote_definition() -> None:
    page = (
        "## Measurements\n\n| Stone | Voltage |\n| --- | --- |\n| Quartz[^1] | 100 |\n"
        + "| Granite | 80 |\n" * 50
        + "\n[^1]: Cooled first."
    )
    text = select(page, "quartz voltage", 150).text
    assert "Quartz[^1]" in text and "[^1]: Cooled first." in text


def test_query_matching_only_a_table_caption_also_keeps_its_notes() -> None:
    page = (
        "## Results\n\n" + "Results were collected daily. " * 30 + "\n\n"
        "Table 2: Recorded intents\n\n| Set | Goal |\n| --- | --- |\n| Aster† | reuse |\n\n"
        "† Values were aggregated.\n\n## Other\n\n" + "Other topics. " * 80
    )
    text = select(page, "intents", 270).text
    assert "Aster†" in text and "† Values were aggregated." in text


def test_matching_table_caption_keeps_the_flattened_table_under_it() -> None:
    cells = " ".join(f"{n} {n}.5 {n}.7 {n}.6 0.0{n}" for n in range(1, 8))
    page = (
        "## Results\n\n" + "Results were collected daily. " * 30 + "\n\n"
        "Table 2: Recorded quartz\n\n"
        f"Lab A B Mean SD {cells} N: 7 Mean: 4.25\n\n"
        "| Box | Mean |\n| --- | --- |\n| 1 | 9.125 |\n\n"
        "## Other\n\n" + "Other topics. " * 80
    )
    text = select(page, "quartz", 700).text
    assert "Mean: 4.25" in text and "9.125" in text
    assert "Other topics" not in text


def test_a_paragraph_with_a_few_numbers_is_not_a_flattened_table() -> None:
    prose = "The crew counted 12 birds on day 3 and 14 birds on day 4, then went home early."
    assert not flattened_table(prose)
    assert flattened_table("Lab A B 1 2.5 2.7 2.6 0.01 2 3.5 3.7 3.6 0.02 N: 2 Mean: 3.1")


def test_a_paragraph_pointing_to_a_table_brings_the_table_under_it() -> None:
    cells = " ".join(f"{n} {n}.5 {n}.7 {n}.6 0.0{n}" for n in range(1, 8))
    page = (
        "## Results\n\n" + "Results were collected daily. " * 30 + "\n\n"
        "The quartz assay readings from both teams are listed in Table 2.\n\n"
        "Table 2: Recorded values\n\n"
        f"Lab A B Mean SD {cells} N: 7 Mean: 4.25\n\n"
        "## Other\n\n" + "Other topics. " * 80
    )
    text = select(page, "quartz assay readings", 700).text
    assert "Table 2: Recorded values" in text and "Mean: 4.25" in text
