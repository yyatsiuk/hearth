from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.page_map import page_map


def test_map_skips_controls_and_keeps_checkbox_items_and_prose_about_editing() -> None:
    page = (
        "# Manual\n\n[ ] 17 languages\n\nThe printed introduction.\n\n"
        "## Draft\n\n[edit](/manual?action=edit)\n[ ]\nThe draft is complete.\n\n"
        "## Review\n\n[編集](/change)\n\n[ ] Review the draft.\n\n"
        "## Index\n\n[Edit](/change) the entry to update its name."
    )
    outline = page_map(blocks(page, 500), 500)
    assert "17 languages" not in outline and "[編集]" not in outline
    assert "## Draft\n\nThe draft is complete." in outline
    assert "[ ] Review the draft." in outline
    assert "[Edit](/change) the entry" in outline


def test_edit_control_beside_a_real_link_keeps_the_link() -> None:
    page = "# Fare\n\n[編集](/edit)[Tickets](/fares)\n\nFooter.\n\n## Rates\n\nTwo coins."
    assert "# Fare\n\n[Tickets](/fares)" in page_map(blocks(page, 200), 200)


def test_ordinary_map_preserves_links_and_collapses_display_spacing() -> None:
    first = "Forms cite [the handbook](/forms) before giving " + "more detail " * 12
    page = f"# Forms\n\n{first}\n\n## Hours\n\nOpen  from   noon."
    outline = page_map(blocks(page, 500), 500)
    assert "Forms cite [the handbook](/forms)" in outline
    assert "Open from noon." in outline
