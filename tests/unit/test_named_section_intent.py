"""A question can mention a setting without asking to read its reference entry."""

import pytest

from hearth.answers.passages.select import select


@pytest.mark.parametrize("label", ["Coating, lining and varnish", "Coating"])
def test_incidental_name_does_not_displace_an_answer_in_the_introduction(label: str) -> None:
    page = (
        "# Workshop manual\n\nTo polish brass using a coating, first rub the surface with wax."
        "\n\n## Finish options\n\n"
        f"**{label}**\n\nSets the surface finish.\n\n"
        "**Brush**\n\nSets the brush size.\n\n"
        "## Storage\n\n" + "Keep leftover material in a sealed tin. " * 40
    )
    text = select(page, "How do I polish brass with a coating?", 400).text
    assert "first rub the surface with wax" in text


def test_signature_request_keeps_the_method_over_a_pointer_that_echoes_the_query() -> None:
    item = "- ### restore\n\n  Parameters: a key.\n\n  Returns: an entry.\n\n  Throws: MissingKey."
    page = (
        "# Reference\n\nSee restore below for its signature, parameters and return type.\n\n"
        + item
        + "\n\n- ### reset\n\n  Parameters: a flag.\n\n## Appendix\n\n"
        + "Some other detail. " * 20
    )
    result = select(page, "restore signature parameters return type", 130)
    assert item in result.text


def test_words_beyond_the_visible_opening_do_not_win_a_procedural_question() -> None:
    page = (
        "# Workshop\n\nTo polish brass with a coating, first rub the surface with wax.\n\n"
        "## Finishes\n\n**Coating**\n\nSets the surface finish.\n\n"
        + "Unused inventory. " * 40
        + "\n\nThe shop stocks polish and brass.\n\n"
        + "\n\n".join(f"## Material {i}\n\nPolish and brass are sold in stores." for i in range(3))
    )
    assert (
        "first rub the surface with wax"
        in select(page, "How do I polish brass with a coating?", 120).text
    )


def test_show_is_a_direction_to_read_the_exact_title() -> None:
    page = (
        "# Handbook\n\nThe charts show reversible methods beside quick methods.\n\n"
        "## Reversible methods\n\nUndo the last operation.\n\n"
        "## Other methods\n\n" + "A method leaves a mark. " * 30
    )
    assert "Undo the last operation" in select(page, "Show reversible methods", 85).text


def test_partial_heading_does_not_drop_a_distinctive_fact_before_the_first_heading() -> None:
    page = (
        "Orchid register\n\n9,000\n\nAfter-hours reading\n\n"
        "# Orchid specifications\n\nThis register takes two cells.\n\n"
        "## Battery\n\nOne extra cell is included.\n\n"
        "## Wires\n\nInspect monthly.\n\n## Care\n\nKeep dry."
    )
    assert select(page, "What was the most recent after-hours quote for Orchid?", 1000).text == page
