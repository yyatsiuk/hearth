"""Every part a question names gets a passage before a second one for any of them."""

from hearth.answers.passages.select import select


def test_each_day_the_question_names_keeps_its_section() -> None:
    # Each named day needs its own section even when the first is followed by many links.
    embed = "\n\n".join(f"[View post {n}](https://example.com/p/{n})" for n in range(20))
    page = (
        "# Holiday weekend events\n\n## Friday, Nov. 27\n\n**[Tree lighting.](https://e.com/t)**"
        " A free tree lighting downtown.\n\n- 5 p.m.\n\n- Free\n\n" + embed + "\n\n"
        "## Saturday, Nov. 28\n\n**[Lanterns at Dusk.](https://e.com/m)** Free admission "
        "and free photos all day.\n\n- 11 a.m. to 6 p.m.\n\n- Free\n\n" + embed + "\n\n"
        "## Sunday, Nov. 29\n\n**[Orchestra.](https://e.com/o)** A rock opera in two shows."
        "\n\n- 3 and 7:30 p.m.\n\n- Tickets start at $64\n\n" + embed
    )
    text = select(page, "free admission Saturday Nov. 28 Sunday Nov. 29", 1500).text
    assert "Lanterns at Dusk" in text and "Orchestra." in text
    assert "3 and 7:30 p.m." in text
