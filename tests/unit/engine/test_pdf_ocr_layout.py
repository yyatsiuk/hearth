"""Recognised lines become the paragraph blocks the reading-order rules expect."""

from hearth.engine.pdf.ocr_layout import OcrLine, ocr_blocks


def line(text: str, x0: float, top: float, x1: float, height: float = 11.0) -> OcrLine:
    return OcrLine(text, (x0, top, x1, top + height), 1.0)


def paragraph(top: float, step: float, *texts: str, x0: float = 56) -> list[OcrLine]:
    return [line(text, x0, top + index * step, 480) for index, text in enumerate(texts)]


def test_lines_a_line_step_apart_form_one_paragraph_and_a_gap_starts_the_next() -> None:
    lines = [
        *paragraph(72, 13, "The court considered the", "petition and the record."),
        *paragraph(124, 13, "We review questions of", "law de novo."),
    ]
    blocks = ocr_blocks(lines)
    assert [block.text for block in blocks] == [
        "The court considered the\npetition and the record.",
        "We review questions of\nlaw de novo.",
    ]


def test_double_spaced_lines_stay_one_paragraph() -> None:
    # Court filings are double-spaced; a fixed gap rule would make every line a paragraph.
    lines = paragraph(72, 26, "First line of a pleading", "second line", "third line")
    blocks = ocr_blocks(lines)
    assert len(blocks) == 1 and blocks[0].text.count("\n") == 2


def test_an_indented_first_line_opens_a_paragraph_without_extra_space() -> None:
    lines = [
        *paragraph(72, 13, "end of one paragraph", "its last line."),
        line("A new paragraph starts", 92, 98, 480),
        line("and continues here.", 56, 111, 480),
    ]
    assert [block.text.split("\n")[0] for block in ocr_blocks(lines)] == [
        "end of one paragraph",
        "A new paragraph starts",
    ]


def test_pieces_of_one_line_join_with_a_space() -> None:
    # Vision split a Courier line at a word gap (synthetic courier page, 2026-11-18).
    pieces = [line("less than one year is", 56, 130, 381), line("for three", 385, 130, 450)]
    blocks = ocr_blocks(pieces)
    assert blocks[0].text == "less than one year is for three"


def test_columns_and_a_title_are_separate_blocks_with_a_larger_title() -> None:
    lines = [
        line("Opinion of the Court", 56, 30, 212, height=16),
        *paragraph(65, 12.2, "Left column one", "left column two", x0=56),
        *paragraph(65, 12.2, "Right column one", "right column two", x0=312),
    ]
    blocks = ocr_blocks(lines)
    assert [block.text.split("\n")[0] for block in blocks] == [
        "Opinion of the Court",
        "Left column one",
        "Right column one",
    ]
    assert blocks[0].size > blocks[1].size * 1.3


def test_empty_and_degenerate_lines_are_dropped() -> None:
    assert ocr_blocks([line("  ", 56, 72, 100), OcrLine("x", (56, 80, 60, 80), 1.0)]) == ()
