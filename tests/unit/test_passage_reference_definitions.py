"""A reference's authored definition competes with other passages about the same name."""

import pytest

from hearth.answers.passages.select import select
from tests.unit.test_evidence_section_quotes import quote


@pytest.mark.parametrize("name", ["Dial.turn", "lathe.Dial.turn"])
def test_scoped_method_keeps_its_definition_in_both_readers(name: str) -> None:
    owner, _, method = name.rpartition(".")
    text = (
        f"# Manual\n\n## `class {owner}(size)`\n\n### `{method}(distance)`\n\n"
        "La limite est huit tours.\n\n## `class Drum(size)`\n\n### `turn(distance)`"
        "\n\nUne limite différente.\n\n## Ordre\n\n"
        + "Que renvoie un cycle et dans quel ordre ? "
        * 36
    )
    question = f"Que renvoie {name} et dans quel ordre ?"
    for output in (select(text, question, 600).text, quote(question, text, named=False)):
        assert "La limite est huit tours." in output
        assert "Une limite différente." not in output


def test_ask_for_the_definition_instead_of_the_index_entry() -> None:
    text = (
        "**Bulletin:**\n\n42\n\n# Workshop manual\n\n## 5.2.310 Amber Light\n\n"
        "The amber light indicates a jammed wheel.\n\n## 5.3.Blue Light\n\n"
        "The blue light shows normal operation.\n\n## Index\n\n"
        "| Value | Description | Section |\n| --- | --- | --- |\n| 310 | Amber Light | 5.2 |"
        "\n\n" + "Keep the indicator visible. " * 70
    )
    question = "What does 310 Amber Light mean according to Bulletin 42?"
    assert "The amber light indicates a jammed wheel." in quote(question, text, named=False)
    assert "The amber light indicates a jammed wheel." in select(text, question, 220).text


def test_common_method_under_a_named_family_applies_to_its_printed_types() -> None:
    text = (
        "# Library\n\n## Spindle types — `drum`, `wheel`\n\n### Common spindle operations"
        "\n\n#### `spindle.speed()`\n\nLa vitesse maximale est huit."
        "\n\n## Rotor types — `fan`\n\n### `rotor.speed()`\n\nLa vitesse est vingt."
        "\n\n## Mesures\n\n" + "Quelle vitesse est admissible avec cet outil ? " * 35
    )
    result = quote("Quelle vitesse est admissible avec wheel.speed ?", text, named=False)
    assert "La vitesse maximale est huit." in result
    assert "La vitesse est vingt." not in result


@pytest.mark.parametrize(
    ("question", "text", "answer"),
    [
        (
            "What do I do when Widget.start times out?",
            "## Widget.start()\n\nStart the session.\n\n## When Widget.start times out"
            "\n\nWhen the request times out, wait four seconds.",
            "wait four seconds",
        ),
        (
            "What is the maximum value of Wait-Interval?",
            "## Wait-Interval\n\nThis field controls retries.\n\n## Limits"
            "\n\nThe maximum value of Wait-Interval is thirty seconds.",
            "thirty seconds",
        ),
    ],
)
def test_a_property_in_a_separate_section_can_beat_the_definition(
    question: str, text: str, answer: str
) -> None:
    text += "\n\n## Other information\n\n" + "Additional requirements may apply. " * 60
    assert answer in select(text, question, 240).text
    assert answer in quote(question, text, named=False)
