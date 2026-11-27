"""Every part a question names gets a passage before a second one for any of them."""

from hearth.passages import select


def test_each_day_the_question_names_keeps_its_section() -> None:
    # seattlerefined.com, 2026-11-26: a question naming Saturday and Sunday got the
    # Saturday section, and the Sunday section was skipped.
    embed = "\n\n".join(f"[View post {n}](https://example.com/p/{n})" for n in range(20))
    page = (
        "# Holiday weekend events\n\n## Friday, Nov. 27\n\n**[Tree lighting.](https://e.com/t)**"
        " A free tree lighting downtown.\n\n- 5 p.m.\n\n- Free\n\n" + embed + "\n\n"
        "## Saturday, Nov. 28\n\n**[Magic in the Market.](https://e.com/m)** Free admission "
        "and free photos all day.\n\n- 11 a.m. to 6 p.m.\n\n- Free\n\n" + embed + "\n\n"
        "## Sunday, Nov. 29\n\n**[Orchestra.](https://e.com/o)** A rock opera in two shows."
        "\n\n- 3 and 7:30 p.m.\n\n- Tickets start at $64\n\n" + embed
    )
    text = select(page, "[private text removed]", 1500).text
    assert "Magic in the Market" in text and "Orchestra." in text
    assert "3 and 7:30 p.m." in text
