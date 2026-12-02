"""Focused question words, exact spellings and scoped comparisons."""

import pytest

from hearth.passage_blocks import assemble, blocks
from hearth.passage_comparison import compared_sections
from hearth.passage_literal import absent_terms, asked_terms
from hearth.passage_number_formats import number_format_answer
from hearth.passage_ranking import _matcher, rank


@pytest.mark.parametrize(
    "forms",
    [
        ("unload", "unloads", "unloaded", "unloading"),
        ("classify", "classifies", "classified", "classifying"),
        ("rotate", "rotates", "rotated", "rotating"),
        ("stop", "stops", "stopped", "stopping"),
        ("brush", "brushes", "brushed", "brushing"),
    ],
)
def test_ordinary_inflections_match_in_both_directions(forms: tuple[str, ...]) -> None:
    for asked in forms:
        match = _matcher(asked, focused=True)
        for printed in forms:
            assert match(printed).terms == {asked}
            assert not absent_terms(printed, asked_terms(asked))


@pytest.mark.parametrize(
    ("asked", "other"),
    [
        ("Vellum", "vellums"),
        ("cart_name", "cart_names"),
        ("data.limit", "data.limit.extra"),
        ("data.limit", "old.data.limit"),
        ("-rate", "rates"),
        ("--brush", "--brushes"),
        ("12e4", "12e4s"),
        ("hope", "hopping"),
        ("hop", "hoping"),
        ("`brush`", "brushes"),
        ("loadValve", "loadvalves"),
    ],
)
def test_named_and_differently_spelled_terms_stay_distinct(asked: str, other: str) -> None:
    assert not _matcher(asked, focused=True)(other).terms
    if asked.startswith("-") or "." in asked or "_" in asked:
        assert absent_terms(other, asked_terms(asked)) == (asked,)


def test_compared_entries_read_the_qualifier_in_each_section() -> None:
    page = blocks(
        "## Open trays\n\nThese trays can be mounted at any angle.\n\n"
        "The limit for a tray on a slope is twelve pieces.\n\n"
        "## Sealed trays\n\nThese trays include a fitted cover.\n\n"
        "The limit on a slope is eight.\n\n## Loaders\n\nNo limit is published.",
        3000,
    )
    content = assemble(
        compared_sections(page, "What is the limit on a slope for open trays versus sealed trays?")
    )[0]
    assert "twelve pieces" in content and "eight" in content and "fitted cover" not in content
    assert not compared_sections(page, "What is the limit for open trays versus boxes?")


def test_an_input_notation_identifies_its_option_and_its_own_warning() -> None:
    page = blocks(
        "## Encoded input\n\nFor hexadecimal values enable `--radix`.\n\n"
        "## --radix\n\nThe parser processes each byte individually.\n\n"
        "Caution: this requires more memory.\n\n"
        "## --radix-output\n\nWarning: this drops the first byte.",
        3000,
    )
    content = assemble(
        number_format_answer(page, "Which mode parses inputs like 0xAF, and what is the overhead?")
    )[0]
    assert "enable `--radix`" in content and "requires more memory" in content
    assert "drops the first" not in content
    assert not number_format_answer(page, "What is the current value of register 0xAF?")
    assert not number_format_answer(page, "Which mode parses inputs like 0b11?")


def test_a_dated_subject_does_not_borrow_an_action_from_another_record() -> None:
    page = blocks(
        "## First survey\n\nThe 1982 survey investigated seasonal nesting.\n\n"
        "## Second survey\n\nThe survey measuring nesting took place in 1998.",
        3000,
    )
    query = "Which 1982 survey measured seasonal nesting?"

    def chosen(question: str) -> set[str]:
        ranked, _ = rank(page, question, 3000, {}, focused=True)
        return {page[i].text for candidate in ranked for i in candidate.unit.indices}

    assert chosen(query) == {page[0].text}
    assert chosen("Which 1982 survey measured nesting, and what changed in 1998?") == {
        page[0].text,
        page[1].text,
    }
