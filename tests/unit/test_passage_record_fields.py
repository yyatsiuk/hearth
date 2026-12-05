"""The field named by a query distinguishes tables that share the same row labels."""

from hearth.answers.passages.select import select

TABLES = (
    "# Survey\n\n## Inventory\n\n"
    "| Model | Stores |\n| --- | --- |\n| Vireo | 4 |\n| Lark | 3 |\n\n"
    "## Calibration\n\n"
    "| Model | [Cycle time](/cycle) (ms) | Diameter |\n| --- | --- | --- |\n"
    "| **Vireo** <br>*Series B* | 12.75 | 64 |\n| Lark | 7.25 | 40 |"
)
RECORDS = (
    "\n\n## Models\n\n### Lark\n\nService manual\n\nThe small drive turns slowly.\n\n"
    "### Vireo\n\nService manual\n\nCycle time depends on the escapement. "
    "The service panel opens with a square key."
)
ROW = "| **Vireo** <br>*Series B* | 12.75 | 64 |"


def test_field_with_units_distinguishes_tables_using_the_same_key() -> None:
    source = TABLES + "\n\n## Inspection\n\nTechnicians inspect the Vireo cycle time annually."
    excerpt = select(source, "cycle time of Vireo", 155)
    assert "[Cycle time](/cycle) (ms)" in excerpt.text and ROW in excerpt.text
    assert "| Vireo | 4 |" not in excerpt.text


def test_named_record_with_the_same_field_words_yields_to_the_cell() -> None:
    excerpt = select(TABLES + RECORDS, "cycle time of Vireo", 260)
    assert "[Cycle time](/cycle) (ms)" in excerpt.text and ROW in excerpt.text
    assert "escapement" not in excerpt.text


def test_record_still_answers_a_qualified_request_or_an_empty_cell() -> None:
    source = TABLES + RECORDS
    query = "How does the service panel on Vireo open?"
    assert "square key" in select(source, query, 260).text
    empty = source.replace("| 12.75 |", "|  |")
    assert "escapement" in select(empty, "cycle time of Vireo", 260).text


def test_named_cell_and_field_beat_a_section_about_the_field_alone() -> None:
    rows = "".join(f"| {i} | Crew {i} | 1 |\n" for i in range(1, 16))
    source = (
        "# Annual trials\n\n## Results\n\n| Rank | Crew | Copper |\n| --- | --- | --- |\n"
        + rows
        + "| 16 | Reedport | 7 |\n\n## Badges\n\nEvent guide\n\n"
        "At the spring trials crews win copper badges. The number of badges varies annually.\n\n"
        "## Awards\n\nEvent guide\n\nAwards were made in the same workshop."
    )
    excerpt = select(source, "How many copper badges did Reedport win in the spring trials?", 170)
    assert "| Rank | Crew | Copper |" in excerpt.text and "| 16 | Reedport | 7 |" in excerpt.text
    assert "workshop" not in excerpt.text


def test_an_explanation_keeps_its_answer_beside_a_table_lookup() -> None:
    source = (
        TABLES
        + "\n\n## Revision\n\nVireo's cycle time changed because the larger motor warms up slowly."
        "\n\n## History\n\nThe devices were manufactured elsewhere."
    )
    assert "larger motor" in select(source, "Why did Vireo cycle time change?", 160).text


def test_an_empty_cell_cannot_tie_a_populated_field() -> None:
    table = "| Model | Test cycle |\n| --- | --- |\n| Vireo | {} |"
    source = "## Archive\n\n" + table.format("") + "\n\n## Results\n\n" + table.format("12")
    answer = select(source, "test cycle of Vireo", 85)
    assert "| Vireo | 12 |" in answer.text


def test_equal_cells_do_not_displace_a_record_that_explains_the_difference() -> None:
    source = (
        TABLES + "\n\n## Second calibration\n\n"
        "| Model | Cycle time (ms) |\n| --- | --- |\n| Vireo | 18.5 |" + RECORDS
    )
    assert "escapement" in select(source, "cycle time of Vireo", 260).text


def test_all_requested_fields_must_keep_their_header_within_budget() -> None:
    # The label and digits alone fit; the full row with its field names does not.
    excerpt = select(TABLES + RECORDS, "cycle time of Vireo", 68)
    assert len(excerpt.text) <= 68 and ROW not in excerpt.text


def test_a_qualified_reading_can_state_the_value_using_different_words() -> None:
    source = (
        TABLES + "\n\n## Revisions\n\nBefore the upgrade, Vireo needed 42 ms for every cycle."
        "\n\n## Maintenance\n\nInstructions were published separately."
    )
    query = "What was the cycle time of Vireo before the upgrade?"
    assert "42 ms" in select(source, query, 155).text


def test_one_adjective_in_an_unrelated_measurement_does_not_answer_a_lookup() -> None:
    source = TABLES + RECORDS.replace(
        "Cycle time depends on the escapement.",
        "Cycle gears run slowly.\n\nThe casing has low mean density.",
    )
    query = "mean speed and cycle time of Vireo in the table"
    assert ROW in select(source, query, 260).text
