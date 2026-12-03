"""A question can identify a whole section, an item, or one value in a list."""

from hearth.answers.passages.blocks import assemble, blocks
from hearth.answers.passages.definitions import with_terms
from hearth.answers.passages.history import History, remember
from hearth.answers.passages.quantity_item import quantity_item
from hearth.answers.passages.select import select, selection
from hearth.output.document import render_document
from tests.support.fake_engine import page as document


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
    text = select(page, "Cable amber wax", 120).text
    assert "The sleeve uses amber wax." in text
    assert "**Cable**" in text and text.index("**Cable**") < text.index("amber wax")
    assert "**Mount**" not in text


def test_a_fact_query_does_not_turn_an_unrequested_term_into_a_heading() -> None:
    page = "# Tools\n\n**Brush**\n\nEach kit contains one brush.\n\n" + "Other text. " * 100
    page += "\n\nIts bristles are sable.\n\n## Floor\n\nSome dust."
    text = select(page, "sable", 85).text
    assert "Its bristles are sable." in text and "**Brush**" not in text


def test_a_named_field_keeps_its_siblings_labelled_only_in_its_own_section() -> None:
    page = blocks(
        "## Ranges\n\n**`limit` (int)**\n\nIt caps the total.\n\n"
        "**`floor` (int)**\n\nIt sets the minimum.\n\n"
        "## Startup\n\n**Setup**\n\nIt runs before all checks.",
        500,
    )
    for question in ("What caps the total?", "How does --limit differ from total.limit?"):
        assert with_terms(page, question) is page
    scoped = with_terms(page, "Does limit affect the minimum?")
    assert assemble(scoped)[0] == assemble(page)[0]
    assert assemble([scoped[3]])[0] == "## Ranges\n\n**`floor` (int)**\n\nIt sets the minimum."
    assert assemble([scoped[-1]]) == assemble([page[-1]])


def test_a_glossary_term_can_match_even_when_its_definition_omits_its_name() -> None:
    answer = "A shuttle returns through the same loops in the opposite direction."
    page = (
        "# Manual\n\n## Shuttle cycles\n\n"
        "**early pass**\n\nA shuttle crosses an unfinished row.\n\n"
        "**repeat pass**\n\nA shuttle repeats a pass through a row.\n\n"
        f"**reverse pass**\n\n{answer}\n\n"
        "**overlap**\n\nA shuttle can overlap other rows.\n\n"
        "## Working the loom\n\nLoom and shuttle manuals discuss pass and tension.\n\n"
    )
    page += "Loom shuttle details about clearance and tension. " * 55
    text = select(page, "What is a reverse pass in a loom shuttle?", 280).text
    assert f"**reverse pass**\n\n{answer}" in text


def test_the_last_glossary_term_does_not_label_the_rest_of_the_page() -> None:
    page = blocks(
        "## Fasteners\n\n**Tie**\n\n"
        + "A cord holds the ends together. " * 10
        + "\n\nAll prices include delivery.",
        100,
    )
    scoped = with_terms(page, "What is a tie?")
    assert "**Tie**" in assemble([scoped[-2]])[0]  # final piece of the split definition
    assert "**Tie**" not in assemble([scoped[-1]])[0]


def test_a_named_final_glossary_entry_keeps_all_its_paragraphs() -> None:
    page = (
        "# Settings\n\n**Ceiling**\n\nThis value caps the total.\n\n"
        "**Floor**\n\nThis value sets the minimum.\n\nConsequently it defaults to four.\n\n"
        "## Details\n\n" + "More background details. " * 32
    )
    text = select(page, "floor", 200).text
    assert "**Floor**\n\nThis value sets the minimum.\n\nConsequently it defaults to four." in text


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


def test_a_short_page_quotes_the_named_section_and_ends_with_one_whole_page_hint() -> None:
    markdown = "# Operations\n\n## Elastic methods\n\nBend the wire.\n\n## Other methods\n\nCut it."
    question = "elastic methods"
    reply = render_document(
        document("https://example.com/guide", text=markdown), 800, query=question
    )
    assert "Bend the wire." in reply and "Cut it." not in reply
    assert reply.count("write the whole page") == 1 and reply.endswith("write the whole page.")
    assert select(markdown, "methods", 800).text == markdown


def test_a_how_to_question_keeps_the_commands_under_its_action_heading() -> None:
    markdown = (
        "# Workshop\n\n## Winding up a spool\n\nBrace the base.\n\n### Procedure\n\n"
        "Start the motor:\n\n```sh\nlever --clockwise\n```\n\n"
        "## Maintenance\n\nNever wind up a spool while replacing the catch.\n\n"
        "## Costs\n\n" + "New parts cost extra. " * 30
    )
    text = select(markdown, "How do I wind up a spool?", 350).text
    assert "## Winding up a spool" in text and "```sh\nlever --clockwise\n```" in text
    assert "Maintenance" not in text and "Costs" not in text
    other = markdown.replace("Winding up a spool", "Winding down the motor")
    text = select(other, "How do I wind up a spool?", 350).text
    assert "Never wind up a spool while replacing the catch." in text


def test_long_introduction_leaves_room_for_the_named_procedures_first_fence() -> None:
    markdown = (
        "# Equipment\n\n## Bracing a rail\n\n"
        + "Always examine every fitting first. " * 16
        + "\n\nEngage the clamp:\n\n```sh\nclamp --close\n```\n\n"
        "## Repair\n\nTo brace a rail, get replacement pins."
    )
    text = select(markdown, "How to brace a rail?", 180).text
    assert len(text) <= 180
    assert "## Bracing a rail" in text
    assert "Engage the clamp:\n\n```sh\nclamp --close\n```" in text
    assert "replacement pins" not in text
    # At a budget too small even for the fence with its heading, keep an honest prefix.
    tiny = select(markdown, "How to brace a rail?", 54).text
    assert len(tiny) <= 54 and "```" not in tiny


def test_a_subheading_that_repeats_the_action_keeps_its_command_before_preparation() -> None:
    markdown = (
        "# Equipment\n\n## Moving a rail\n\n### Checking the pins\n\n"
        "```sh\ninspect --pins\n```\n\n"
        + "There must be enough clearance. "
        * 30
        + "\n\n### Moving into position\n\nEngage the lift:\n\n```sh\nlever --raise\n```"
        "\n\n## Cleaning rails\n\nDo not move a rail that is still wet."
    )
    text = select(markdown, "How can I move the rail?", 200).text
    assert "### Moving into position" in text and "lever --raise" in text
    assert "Cleaning rails" not in text
