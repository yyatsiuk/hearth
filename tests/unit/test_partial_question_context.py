"""Passages about the named subject while part of the question remains unanswered."""

from hearth.passages import select, selection


def _handbook() -> str:
    return "\n\n".join(
        f"## Rack {n}\n\n" + f"The outer casing on shelf {n} is bronze. " * 7 for n in range(15)
    )


def test_an_uncovered_property_keeps_the_subjects_following_explanation() -> None:
    source = _handbook() + (
        "\n\n## Drift controls\n\nUse the inertia regulator to keep the flywheel moving."
        "\n\nA spring turns with the shaft.\n\nIt leaves the workshop at three turns per cycle."
    )
    excerpt = select(source, "What is the calibration of the inertia regulator?", 30_000)
    assert "three turns per cycle" in excerpt.text
    assert excerpt.weak and len(excerpt.text) <= 1500
    assert "outer casing" not in excerpt.text


def test_a_covered_question_does_not_acquire_an_unasked_neighbor() -> None:
    source = _handbook() + (
        "\n\n## Drift controls\n\nThe inertia regulator calibration is forty degrees."
        "\n\nShut the workshop doors at sunset."
    )
    excerpt = select(source, "inertia regulator calibration", 30_000)
    assert "forty degrees" in excerpt.text and "sunset" not in excerpt.text
    assert not excerpt.weak


def test_a_weak_page_subject_question_reads_the_lead() -> None:
    source = (
        "# Driftwheel\n\n| Field | Value |\n|---|---|\n| Name | Driftwheel |"
        "\n\nThe Driftwheel was devised by a shipwright during a long winter."
        "\n\n## Exhibition\n\nThe Driftwheel is in the east hall."
        "\n\n" + _handbook()
    )
    excerpt = select(source, "Who invented the Driftwheel?", 30_000)
    assert "by a shipwright" in excerpt.text
    assert "east hall" not in excerpt.text


def test_an_articles_own_byline_answers_who_and_when() -> None:
    text = (
        "# Bringing the mill indoors\n\nArden Vale and Robin North\n 17 October 2001"
        "\n\nThe team rebuilt the wheel inside the mill."
        "\n\n## Doors\n\nBringing the mill indoors took several days.\n\n" + _handbook()
    )
    excerpt = select(
        text, "Who wrote Bringing the mill indoors, and when was it published?", 30_000
    )
    assert "Arden Vale and Robin North" in excerpt.text and "17 October 2001" in excerpt.text
    assert "outer casing" not in excerpt.text
    assert not select(text, "mill doors", 30_000).text.startswith(
        "# Bringing the mill indoors\n\nArden"
    )


def test_headed_prose_inside_a_layout_table_competes_as_passages() -> None:
    cell = "## Oars<br><br>A spoon blade dips into the river."
    second = "## Sails<br><br>A batten supports the sailcloth.<br><br>" + "Taut ropes. " * 250
    source = f"# Handbook\n\n| {cell} | {second} |\n|---|---|"
    excerpt = select(source, "What dips into the river?", 30_000)
    assert "spoon blade" in excerpt.text and "Taut ropes" not in excerpt.text

    ordinary = "| Type | Sails |\n|---|---|\n| square | Four |"
    assert "square | Four" in select(ordinary, "sails", 30_000).text


def test_a_worked_example_keeps_its_explanation_for_a_two_part_question() -> None:
    source = _handbook() + (
        "\n\n## Latching\n\nNote that metal expands, so the actual opening can vary."
        "\n\nSet the outer rim before tightening the bolts."
        "\n\n- Make a latch with 42 pins:\n\n  ```\n  latch pins=42\n  ```"
    )
    excerpt = select(
        source, "How do I make a latch with 42 pins, and why can the opening vary?", 30_000
    )
    assert "latch pins=42" in excerpt.text and "metal expands" in excerpt.text


def test_a_byline_does_not_answer_who_wrote_a_cited_work() -> None:
    text = (
        "# Goldfinch conservation\n\nArden Vale\n 17 October 2001"
        "\n\n## Documents\n\nJules Blue published the Goldfinch habitat report in 1998.\n\n"
        + _handbook()
    )
    result = select(text, "Who published the Goldfinch habitat report?", 30_000)
    assert "Jules Blue" in result.text


def test_a_complete_explanation_outranks_an_unrelated_worked_example() -> None:
    source = (
        "## Calibration\n\nAdjust the cobalt spindle with a dial gauge. The spring compensates "
        "for thermal drift as the crank warms.\n\n## Storage\n\nKeep spare parts dry because water "
        "rusts brass.\n\nIn Listing 8-1, the cobalt spindle is in storage.\n\n```\nwipe copper\n```"
        "\n\nListing 8-1: cobalt spindle storage.\n\n" + _handbook()
    )
    text = select(
        source, "How do I adjust the cobalt spindle and why does the crank warm?", 30_000
    ).text
    assert "dial gauge" in text and "rusts brass" not in text


def test_a_person_action_with_a_different_object_does_not_answer_the_question() -> None:
    source = (
        "# Driftwheel\n\nThe Driftwheel is a wind-powered instrument for long voyages.\n\n"
        "## Display\n\nThe Driftwheel turns slowly. The curator hopes to create a new exhibition."
        "\n\n" + _handbook()
    )
    answer = selection(source, "Who created Driftwheel?", 30000, title="Driftwheel").excerpt
    assert answer.weak and "wind-powered" in answer.text and "exhibition" not in answer.text
    answered = source.replace(
        "The curator hopes to create a new exhibition.",
        "The inventor Lysa North created Driftwheel.",
    )
    assert (
        "Lysa North"
        in selection(answered, "Who created Driftwheel?", 30000, title="Driftwheel").excerpt.text
    )
