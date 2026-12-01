"""A question can identify a whole section, an item, or one value in a list."""

from hearth.passage_blocks import blocks
from hearth.passage_history import History, remember
from hearth.passage_quantity_item import quantity_item
from hearth.passages import select, selection


def test_distinctive_heading_leads_and_keeps_its_entire_subtree() -> None:
    page = (
        "# Manual\n\n## Fast methods\n\nMethods can be quick.\n\n"
        "## Reversible methods\n\nUndo the last operation.\n\n"
        "### Exception\n\nA reset discards the log.\n\n"
        "## Slow methods\n\n" + "Methods take a while. " * 60
    )
    text = select(page, "reversible methods", 400).text
    assert "Undo the last operation." in text and "A reset discards the log." in text
    assert "Fast methods" not in text and "Slow methods" not in text


def test_only_common_query_words_leave_multiple_sections_eligible() -> None:
    page = (
        "# Guide\n\n## Methods\n\nMethods use wax.\n\n"
        "## More\n\nMethods use string.\n\n" + "Extra stuff. " * 80
    )
    text = select(page, "methods", 120).text
    assert "wax" in text and "string" in text


def test_named_list_heading_gets_its_whole_item_before_other_items() -> None:
    others = "  - ### plantSeed\n\n    Parameters: a seed.\n\n    Return type: integer.\n\n"
    item = (
        "  - ### pickFruit\n\n    Parameters: the tree.\n\n"
        "    **Returns:**\n\n    The first ripe apple.\n\n    **Throws:**\n\n    EmptyBasket."
    )
    page = "# Operations\n\n" + others * 12 + item + "\n\n" + others
    text = select(page, "pickFruit signature parameters return type", 300).text
    assert item in text and "plantSeed" not in text


def test_descriptions_carry_their_terms_even_when_only_a_later_paragraph_matches() -> None:
    page = (
        "# Supplies\n\n**Cable**\n\nSeveral colors are sold.\n\n"
        + "Unused. " * 100
        + "\n\nThe sleeve uses amber wax.\n\n**Mount**\n\nBlack powder coat."
    )
    text = select(page, "amber wax", 120).text
    assert "The sleeve uses amber wax." in text
    assert "**Cable**" in text and text.index("**Cable**") < text.index("amber wax")
    assert "**Mount**" not in text


def test_lone_term_is_kept_even_when_the_next_heading_ends_its_description() -> None:
    page = "# Tools\n\n**Brush**\n\nEach kit contains one brush.\n\n" + "Other text. " * 100
    page += "\n\nIts bristles are sable.\n\n## Floor\n\nSome dust."
    text = select(page, "sable", 85).text
    assert "**Brush**" in text and "Its bristles are sable." in text


def test_quantity_from_named_models_feature_list_survives_a_full_question() -> None:
    page = (
        "# Devices\n\n## Board comparison\n\n"
        + "The display board comparison is listed for Dune 3 Z. " * 15
        + "\n\n## Dune 3 wired\n\nDune 3 features:\n\n- 10 grams of copper wire.\n\n"
        "## Dune 3 slim\n\nDune 3 Z has the following features:\n\n"
        "- 6 grams of copper wire.\n\n## Recycle copper wire\n\n"
        "Remove old copper wire for Dune 3 Z. "
    )
    excerpt = select(
        page, "In the board comparison, how much copper wire is listed for Dune 3 Z?", 130
    )
    assert "a price" not in excerpt.absent
    text = excerpt.text
    assert "6 grams of copper wire." in text and "## Dune 3 slim" in text
    assert not quantity_item(blocks(page, 130), "How much copper wire is listed for Dune 3 X?")


def test_named_section_charges_skipped_words_after_a_previous_read() -> None:
    page = (
        "# Guide\n\n## Reversible methods\n\nSave a copy of the old value.\n\nYes."
        "\n\nRestore the copy when needed.\n\n## Other methods\n\n" + "Unrelated. " * 45
    )
    seen: History = {}
    remember(seen, blocks("Yes.", 100), "https://example.org/previous")
    result = selection(page, "reversible methods", 98, seen=seen)
    assert len(result.excerpt.text) <= 98
    assert "Save a copy" in result.excerpt.text


def test_a_lowercase_item_name_can_identify_a_method() -> None:
    return_line = "Throws: BadToken."
    page = (
        "# API\n\n- ### reverse\n\n  Parameters: a sequence.\n\n  Returns: the indices."
        f"\n\n  {return_line}\n\n- ### shuffle\n\n  Parameters: a seed.\n\n  Returns: an index."
        "\n\n## Types\n\nReturn type examples.\n\n" + "Extra information. " * 40
    )
    text = select(page, "reverse signature parameters return type", 180).text
    assert return_line in text and "## Types" not in text


def test_asking_for_a_whole_section_keeps_the_prose_beside_its_table() -> None:
    page = (
        "# Guide\n\n## Steel methods\n\n"
        + "These methods are heavy. " * 45
        + "\n\n## Elastic methods\n\nKeep this opening.\n\n"
        "| Material | Size |\n| --- | --- |\n| Silk | 8 m |\n\nKeep the tail, too."
        "\n\n## Copper methods\n\nOther methods are heavy."
    )
    text = select(page, "elastic methods", 250).text
    assert "Keep this opening." in text and "Keep the tail, too." in text and "8 m" in text
