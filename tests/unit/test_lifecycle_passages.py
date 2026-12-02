"""Opposite events are two parts of one question only for the same subject."""

import pytest

from hearth.passage_blocks import blocks
from hearth.passage_lifecycle import lifecycle_passages
from hearth.passages import select

_GUIDE = (
    "# Mill\n\n## Operation\n\n### Opening the chamber\n\n"
    "Opening the chamber withdraws the lower pin.\n\n"
    "For example:\n\n```\nrotate --lower\n```"
    "\n\n### Chamber closure\n\nClosing the chamber engages the upper pin."
)
_EXTRA = "\n\n## Supplies\n\n" + "Store extra spindles in a dry tin. " * 100


def test_question_with_opposite_events_gets_both_statements() -> None:
    text = select(_GUIDE + _EXTRA, "What happens when the chamber starts and stops?", 30000).text
    assert "withdraws the lower pin" in text and "engages the upper pin" in text
    assert "rotate --lower" not in text


@pytest.mark.parametrize(
    ("source", "query"),
    [
        (_GUIDE, "What happens when the hopper starts and stops?"),
        (
            _GUIDE.replace("Chamber closure", "Hopper closure"),
            "When does the chamber open and close?",
        ),
        (_GUIDE, "How does the chamber open?"),
        (
            _GUIDE.replace("### Chamber closure", "## Other mill\n\n### Chamber closure"),
            "When does the chamber open and close?",
        ),
    ],
)
def test_unrelated_events_and_single_event_questions_use_normal_ranking(
    source: str, query: str
) -> None:
    assert not lifecycle_passages(blocks(source, 30000), query, 30000)


def test_a_different_name_needs_a_printed_connection_and_an_independent_detail() -> None:
    source = (
        "## Tool states\n\n### Request creation\n\n"
        "Running `wind` starts a new request on the spool."
        "\n\n### Request destruction\n\n"
        "At the end of a request, the spool loses tension."
    )
    read = blocks(source, 30000)
    assert (
        len(lifecycle_passages(read, "When wind starts and stops, how is tension affected?", 30000))
        == 2
    )
    assert not lifecycle_passages(read, "What color is a coil when wind starts and stops?", 30000)
