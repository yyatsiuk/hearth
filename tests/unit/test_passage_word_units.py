"""Block positions, skip markers and the history of shown words count one unit: a word."""

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.history import _word_spans
from hearth.engine.content import content_units, token_count, word_count

MIXED = "Bus 4 \u2013 leaves | the harbour — 6:10 & arrives * at the 図書館 \u2013 library."


def test_a_word_is_a_token_with_a_letter_or_digit_and_a_cjk_character_is_one() -> None:
    assert word_count(MIXED) == content_units(MIXED)
    assert word_count("| --- | --- |") == 0
    assert word_count("- first\n- second\n\n## Heading") == 3
    # The labels and rows that layout heuristics call short keep the older whitespace tokens.
    assert token_count("| a | b |") == 5 and word_count("| a | b |") == 2


@pytest.mark.parametrize(
    "comment",
    ["<!-- page 7 -->", "<!-- page 7 (OCR) -->", "<!-- table data rows 2-4 on page 8 -->"],
)
def test_a_page_or_table_comment_is_no_words(comment: str) -> None:
    assert word_count(comment) == 0
    assert word_count(f"{comment}\n\nTwo words") == 2


def test_the_history_cuts_a_paragraph_at_the_words_its_block_counts() -> None:
    assert len(list(_word_spans(MIXED))) == word_count(MIXED)


def test_block_positions_add_up_to_the_page_total() -> None:
    page = (
        "<!-- page 1 -->\n\n# Timetable\n\n| Day | Hours |\n| --- | --- |\n| Mon | 9 to 5 |\n\n"
        "<!-- page 2 -->\n\n- Bring a ticket.\n- Stand clear.\n\n"
        "Closed on holidays \u2013 see notice."
    )
    parts = blocks(page, 10_000)
    # The last block ends where the page does; headings are counted in the positions too.
    assert parts[-1].word_start + parts[-1].words == word_count(page)
    assert all(
        parts[i].word_start + parts[i].words <= parts[i + 1].word_start
        for i in range(len(parts) - 1)
    )
    assert [block.page for block in parts if block.text.startswith("- Bring")] == [2]
