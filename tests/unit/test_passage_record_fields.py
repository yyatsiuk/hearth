"""The field named by a query distinguishes tables that share the same row labels."""

import pytest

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


def _record_and_legacy_row(subject: str, field: str, legacy: int, prose: str) -> str:
    return (
        f"# Survey\n\n## Models\n\n### {subject}\n\nService manual\n\n{prose}\n\n"
        "### Lark\n\nService manual\n\nInspection notes for the other model.\n\n"
        f"## Legacy units\n\n| Model | {field} |\n| --- | --- |\n| {subject} | {legacy} |\n"
        "| Lark | 28 |\n\n## Upkeep\n\n"
        "The service panel opens with a square key. Spare parts are in the workshop."
    )


@pytest.mark.parametrize(
    ("subject", "field", "legacy", "prose"),
    [
        ("Vireo", "Cycle time", 99, "The current Vireo has a cycle time of 12.75 ms."),
        (
            "Vireo",
            "Cycle time",
            99,
            "After the redesign, Vireo cycle time was measured at 12.75 ms.",
        ),
        ("Vireo", "Cycle time", 99, "The Vireo cycle time is 12.75 milliseconds."),
        ("Vessel 3", "Boiling point", 90, "The boiling point of Vessel 3 contents is 78 degrees."),
        ("Vireo", "Capacity", 48, "Vireo capacity is five thousand milliamp-hours."),
        ("Vireo", "Capacity", 48, "The capacity is seventeen."),
        ("Vireo", "Capacity", 48, "Vireo capacity is 17."),
        ("Vireo", "Cycle time", 99, "The cycle time is 18 ms for Vireo."),
        ("Vireo", "Cycle time", 99, "For Vireo, the cycle time is 18 ms."),
        ("Vireo", "Cycle time", 99, "**Vireo** cycle time is **18 ms**."),
        ("Vireo", "Cycle time", 99, "Vireo has a 12.75 ms cycle time."),
    ],
)
def test_a_stated_measurement_keeps_the_chosen_record(
    subject: str, field: str, legacy: int, prose: str
) -> None:
    source = _record_and_legacy_row(subject, field, legacy, prose)
    answer = select(source, f"{field.lower()} of {subject}", 260)
    assert answer.text == f"# Survey\n\n## Models\n\n### {subject}\n\nService manual\n\n{prose}"


@pytest.mark.parametrize(
    "prose",
    [
        "The cycle time depends on the casing. Service takes 15 minutes.",
        "Vireo cycle time depends on a motor with 15 poles.",
        "Unlike Vireo, Lark's cycle time is 15 ms.",
        "The cycle time of Vireo Prime is 15 milliseconds.",
        "Vireo cycle time is one of the values we have not measured.",
        "The cycle time is 15 ms for Lark.",
        "The cycle time is 15 ms for Vireo Prime.",
        "Vireo cycle time is unknown, but its idle time is 15 ms.",
    ],
)
def test_a_number_for_another_subject_or_property_cannot_suppress_the_row(prose: str) -> None:
    source = _record_and_legacy_row("Vireo", "Cycle time", 99, prose)
    assert "| Vireo | 99 |" in select(source, "cycle time of Vireo", 260).text


@pytest.mark.parametrize("both_measured", [False, True])
def test_separate_statements_must_supply_each_requested_measurement(both_measured: bool) -> None:
    second = "The diameter is forty." if both_measured else "The diameter depends on the casing."
    measurements = "Vireo cycle time is 18 ms.\n\n" + second
    source = TABLES + RECORDS.replace(
        "Cycle time depends on the escapement. The service panel opens with a square key.",
        measurements,
    )
    answer = select(source, "cycle time and diameter of Vireo", 260)
    if both_measured:
        assert measurements in answer.text
    else:
        assert ROW in answer.text
