"""A tight reply still distinguishes release references, subscripts and printed units."""

from hearth.answers.passages.select import select


def test_cross_referenced_version_does_not_displace_the_release_that_fixed_it() -> None:
    fix = "Fixed the packet reassembly regression introduced in 4.2.0."
    text = (
        "## 4.2.0\n\nPacket maintenance changed how reassembly works.\n\n"
        f"## 4.3.0\n\n{fix}\n\n## 4.4.0\n\n" + "Routine cleanup. " * 44
    )
    reply = select(
        text, "Which release fixed the packet reassembly regression introduced in 4.2.0?", 95
    )
    assert "## 4.3.0" in reply.text and fix in reply.text


def test_greek_parameter_matches_its_printed_subscript() -> None:
    answer = "The coefficient is β<sub>2</sub> = 47."
    text = "## Trial\n\nOrdinary notes.\n\n" * 30 + "## Decay\n\n" + answer
    reply = select(text, "β_2", 130)
    assert reply.matched and not reply.absent
    assert answer in reply.text


def test_inch_width_is_selected_among_questions_and_other_dimensions() -> None:
    answer = "The bench is 12 inch wide."
    text = "\n\n".join(
        f"## Entry {i}\n\nWhich sizes are available and how many inches wide is the bench?"
        for i in range(6)
    )
    text += "\n\n## Length\n\nThe bench is 40 inches long.\n\n## Width\n\n" + answer
    assert answer in select(text, "How many inches wide is the bench?", 100).text
