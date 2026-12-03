"""Passage boundaries keep a field's value and a table's qualification in view."""

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.select import select
from hearth.answers.passages.sentences import prose_parts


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
