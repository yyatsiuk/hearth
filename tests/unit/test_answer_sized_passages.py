"""A generous ceiling need not turn a question into a whole-page read."""

import pytest

from hearth.caller import Surface, replying
from hearth.document_output import render_document
from hearth.passage_answer_context import context_for, inline_explanation
from hearth.passage_blocks import blocks
from hearth.passages import select
from tests.support.fake_engine import page


def manual() -> str:
    return "\n\n".join(
        f"## Cabinet {i}\n\nThe copper housing holds the switch for bay {i}. "
        + "Inspect the casing at the next service. " * 8
        for i in range(20)
    )


def test_a_distinct_answer_leaves_other_matches_retrievable() -> None:
    text = manual() + "\n\n## Wiring\n\nThe copper relay winding needs two turns."
    excerpt = select(text, "How many turns does the copper relay winding need?", 30_000)
    assert "needs two turns" in excerpt.text
    assert "Inspect the casing" not in excerpt.text
    assert excerpt.more_sections == 20
    assert excerpt.more and len(excerpt.more) <= 4


def test_second_part_of_question_adds_a_second_passage() -> None:
    text = manual() + (
        "\n\n## Wiring\n\nThe relay winding needs two turns."
        "\n\n## Testing\n\nThe fuse rating is four amps."
    )
    excerpt = select(text, "relay winding and fuse rating", 30_000)
    assert "two turns" in excerpt.text and "four amps" in excerpt.text
    assert "Inspect the casing" not in excerpt.text


@pytest.mark.parametrize("source", ["cli", "mcp"])
def test_weak_scattered_matches_show_a_sample_and_name_the_outline(source: Surface) -> None:
    doc = page("https://example.org/guide", text=manual())
    with replying(source, "scrape"):
        reply = render_document(doc, query="copper gasket insulation thickness")
    assert "No passage matched well" in reply
    assert ("hearth outline" if source == "cli" else "outline(") in reply
    assert 1 <= reply.count("Inspect the casing") < 25


def test_an_unmatched_short_page_keeps_its_context() -> None:
    text = "# Wiring\n\nThis relay has a single winding."
    assert select(text, "insulation thickness", 30_000).text == text


def test_a_recommendation_about_a_different_subject_does_not_displace_the_answer() -> None:
    text = (
        "## Notes\n\n- **Writer** · score 2\n"
        "  I recommend a replacement for the cafeteria menu.\n\n"
        + manual()
        + "\n\n## Repairs\n\nThe recommended replacement for the bronze latch is part Z-42."
    )
    assert (
        "Z-42"
        in select(text, "Which replacement was recommended for the bronze latch?", 30_000).text
    )


def test_a_caption_cannot_take_a_table_from_another_section() -> None:
    page_blocks = blocks(
        "## Saws\n\n| RPM | Size |\n|---|---|\n| 900 | 4 |\n\n"
        "## Lathes\n\nTable 9. Speeds.\n\nSpeeds are shown in Table 9.",
        3000,
    )
    assert not list(context_for(page_blocks, len(page_blocks) - 1))


def test_trimming_a_named_option_keeps_a_second_requested_fact() -> None:
    text = (
        "Start with a clean spindle. " * 19
        + "Use `FAST MODE` for heavy workloads. This setting activates at five jobs. "
        + "Keep the valve open. The retry limit is twelve."
    )
    block = blocks(text, 3000)[0]
    for question in (
        "When does FAST MODE activate and what is its retry limit?",
        "FAST MODE retry limit",
    ):
        assert "retry limit is twelve" in inline_explanation(block, question).text
