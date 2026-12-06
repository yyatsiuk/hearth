"""A table lookup must preserve an answer already present or insufficiently specified."""

from hearth.answers.passages.select import select


def test_visible_row_preserves_the_record_notes_already_selected_with_it() -> None:
    source = (
        "# Catalogue\n\n## Models\n\n### Lark\n\nService manual\n\nThe small drive turns slowly."
        "\n\n### Vireo\n\nService manual\n\nThe spring must cool between runs.\n\n"
        "| Device | Cycle time (ms) |\n| --- | --- |\n| Vireo | 12 |\n| Lark | 9 |"
    )
    reply = select(source, "cycle time of Vireo", 150).text
    assert "| Device | Cycle time (ms) |" in reply and "| Vireo | 12 |" in reply
    assert "The spring must cool between runs." in reply


def test_one_subject_word_cannot_also_identify_a_requested_column() -> None:
    source = (
        "# Alloy guide\n\n## Copper\n\nProperties\n\nCopper is a reddish metal used in wiring.\n\n"
        "| Alloy | Copper (%) |\n| --- | --- |\n| Copper | 99 |\n| Brass | 60 |\n\n"
        "## Field notes\n\nWeathering changes the color of the metal."
    )
    reply = select(source, "What is copper?", 120).text
    assert "Copper is a reddish metal used in wiring." in reply


def test_numeric_rank_cannot_identify_a_crew_for_another_column() -> None:
    source = (
        "# Trials\n\n## Copper\n\nCopper 7 is the award for the final qualifying round.\n\n"
        "## Results\n\n| Crew | Rank | Copper |\n| --- | --- | --- |\n"
        "| Elms | 7 | 21 |\n| Oaks | 5 | 12 |"
    )
    reply = select(source, "Copper 7", 110).text
    assert "Copper 7 is the award for the final qualifying round." in reply
    assert "| Elms | 7 | 21 |" not in reply
