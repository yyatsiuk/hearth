from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.history import Span
from hearth.answers.passages.length_bound import missing_bound
from hearth.answers.passages.select import select, selection


def test_a_stated_limit_claim_outranks_a_heading_with_the_requested_noun() -> None:
    page = (
        "# Labels\n\n## Label length\n\nChoose a descriptive label.\n\n"
        + "\n\n".join(f"Label length example {i}." for i in range(100))
        + "\n\n## Storage\n\nLimit all labels to a maximum of 46 characters."
    )
    assert "46 characters" in select(page, "What is the maximum label length?", 500).text


def test_unrelated_and_conflicting_limits_do_not_identify_a_passage() -> None:
    where = "What is the maximum label length?"
    other = "A field has a maximum of 20 characters. Some labels are decorative."
    assert not missing_bound(blocks(other, 500), where, "", 500)
    limits = "Labels have a limit of 10 columns.\n\nArchived labels have a limit of 30 characters."
    assert not missing_bound(blocks(limits, 500), where, "", 500)


def test_qualified_negated_or_conflicting_limits_never_displace_a_value() -> None:
    question = "maximum label length"
    for statement in (
        "Archived labels have a maximum of 20 characters.",
        "We do not limit labels to 20 characters.",
        "All labels have a limit of 20 characters. For legacy labels the limit is 50 characters.",
    ):
        assert not missing_bound(blocks(statement, 500), question, "", 500)
    plain = blocks("All labels have a maximum of 20 characters.", 500)
    assert not missing_bound(plain, question, "Labels may use up to 160 chars.", 500)


def test_reserved_answer_keeps_its_source_position_on_a_repeat_read() -> None:
    page = (
        "## Limit\n\n"
        + "\n\n".join(
            f"Label length example number {i} has several different cases." for i in range(20)
        )
        + "\n\n## Storage\n\nLimit all labels to at most 160 characters."
    )
    history = {blocks(page, 500)[1].source: (Span(2, 4, "previous"),)}
    result = selection(page, "maximum label length", 500, seen=history)
    assert "160 characters" in result.excerpt.text
