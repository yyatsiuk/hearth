"""Questions about a discussion and a numbered rule identify the answer passage."""

from hearth.passages import select


def test_number_and_title_identify_the_complete_local_rule() -> None:
    page = (
        "# Manual\n\n## 2.3. Twisted cords\n\nUse two strands for twisted cords.\n\n"
        "Keep the loose end outside the clamp.\n\n## 12.3. Twisted cords\n\n"
        "With braided threads, inspect each twisted cord before use.\n\n"
        "## Examples\n\n" + "See 2.3 for twisted cords with braided threads. " * 40
    )
    text = select(page, "2.3 Twisted cords braided threads", 450).text
    assert "Keep the loose end" in text and "inspect each" not in text
    assert "inspect each" in select(page, "12.3 Twisted cords", 450).text


def test_answer_to_the_page_question_keeps_its_own_explanation() -> None:
    page = (
        "# Why do the silver coils bend?\n\nThe silver coils bend in storage.\n\n"
        "## Accepted answer\n\n**Reader** · score 8 · date unavailable\n\n"
        "The cause is surface tension.\n\n## What is surface tension?\n\n"
        "Imagine a floating needle.\n\nSurface tension pulls the turns together.\n\n"
        "- **Reader** · score 1 · date unavailable\n  Cheap replacement part.\n\n"
        "## Answer\n\nThe silver coils bend in storage under their own weight.\n\n"
        "## Pulleys\n\nThe pulley assembly has a repair latch.\n\n" + "Unrelated. " * 500
    )
    text = select(page, "Why do the silver coils bend?", 2000).text
    assert "The cause is surface tension." in text
    assert "Surface tension pulls the turns together." in text
    assert "Cheap replacement" not in text and "under their own weight" not in text
    other = select(page, "pulley assembly repair latch", 2000).text
    assert "assembly has a repair latch" in other and "surface tension" not in other


def test_named_release_and_topic_prefer_their_joint_opening() -> None:
    page = (
        "# Changes\n\n## 1.2.0 (Friday)\n\n✨ Support for cotton thread ✨\n\n"
        "The spindle now handles natural fibres.\n\n## 1.1.0\n\n"
        "See the cotton thread support release in 1.2.0.\n\n" + "More release details. " * 80
    )
    text = select(page, "1.2.0 cotton thread support release", 700).text
    assert "spindle now handles natural fibres." in text and "See the cotton" not in text
    other = select(page, "1.1.0", 700).text
    assert "spindle now handles" not in other


def test_signature_can_name_a_definition_with_formatting_inside_the_parameters() -> None:
    page = (
        "# Handbook\n\n## Cartridges\n\n**loom.swap(*old*, *new*)**\n\n"
        "When the safety latch is engaged, use two hands.\n\n"
        "**loom.spin(*fast*, *slow*)**\n\nTurn the red handle.\n\n"
        "## Workshop\n\n" + "People handle the safety latch in the workshop. " * 50
    )
    text = select(page, "How does loom.swap handle the safety latch?", 650).text
    assert "use two hands." in text and "Turn the red handle" not in text


def test_question_can_be_answered_below_a_signatures_opening() -> None:
    page = (
        "# Manual\n\n**loom.wind(*coil*)**\n\n"
        + "This tool applies tension in the workshop. " * 35
        + "\n\nIf a spindle clicks, reduce the tension.\n\n"
        "Example of a repair:\n\n```sh\nrelease --slow\n```\n\n"
        "**loom.inspect(*coil*)**\n\nA spindle clicks at the final check.\n\n"
    )
    text = select(page, "What if a spindle clicks during loom.wind?", 2500).text
    assert "reduce the tension." in text and "release --slow" in text
    assert "final check" not in text


def test_named_versions_question_selects_the_matching_list_in_its_body() -> None:
    page = (
        "# Version history\n\n## 2.0.0\n\n"
        + "Release metadata and packaging details. " * 45
        + "\n\nHighlights:\n\n- The new handle folds.\n\n- The new spindle locks.\n\n"
        "Repairs:\n\n- The brakes squeaked.\n\n## 1.0.0\n\nThe spindle was larger."
    )
    text = select(page, "Which new handle and spindle came with 2.0.0?", 4000).text
    assert "handle folds" in text and "spindle locks" in text
    assert "brakes squeaked" not in text and "packaging details" not in text


def test_named_answer_counts_other_matching_outline_sections() -> None:
    markdown = (
        "# Manual\n\n## Controls 2.9\n\nSet the spindle pressure to two bar.\n\n"
        "## Maintenance\n\nPeriodic checks include spindle pressure.\n\n"
        "### Bearings\n\nGrease their outer races.\n\n"
        "## Shipping\n\nReduce spindle pressure before packing.\n\n"
        "## Other\n\n" + "Packaging details. " * 200
    )
    result = select(markdown, "Controls 2.9 spindle pressure", 4000)
    assert result.more_sections == 2
    assert set(result.more) == {"Maintenance", "Shipping"}
    assert "Set the spindle pressure" in result.text and "Periodic checks" not in result.text


def test_a_detail_inside_an_addressable_signature_heading_gets_its_own_passage() -> None:
    text = (
        "# Tools\n\n## `garden.pack(items)`\n\n"
        + "\n\n".join(f"Deliver crate {i} to the dock on pickup day." for i in range(90))
        + "\n\nWhen the final crate is incomplete, strict mode raises PackError."
        + "\n\n## `garden.unpack(items)`\n\nOpen the crate."
    )
    answer = select(text, "How does garden.pack handle an incomplete crate in strict mode?", 30_000)
    assert "garden.pack(items)" in answer.text and "raises PackError" in answer.text
    assert "dock on pickup day" not in answer.text
