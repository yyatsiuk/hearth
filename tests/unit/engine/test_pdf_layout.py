"""Characters to spans, lines and blocks, on synthetic glyph runs (top-left coordinates)."""

from hearth.engine.pdf.frame import Frame
from hearth.engine.pdf.glyphs import _text
from hearth.engine.pdf.layout import Glyph, Style, group, text_blocks
from hearth.engine.pdf.reader import _ordered
from hearth.engine.pdf.structure import Line, Span, TextBlock

STYLES = (Style("Helvetica", 0), Style("Helvetica-Bold", 16))


def run(text: str, x: float, y: float, *, size: float = 10, style: int = 0) -> list[Glyph]:
    """Glyphs half a size wide from a baseline origin at (x, y)."""
    width = size / 2
    return [
        Glyph(
            ch,
            x + i * width,
            y - size * 0.8,
            x + (i + 1) * width,
            y + size * 0.2,
            x + i * width,
            y,
            size,
            style,
            1.0,
            0.0,
        )
        for i, ch in enumerate(text)
    ]


def lines(glyphs: list[Glyph]) -> list[list[str]]:
    return [["".join(g.text for g in line) for line in block] for block in group(glyphs)]


def test_split_ligature_parts_share_an_origin_without_a_space_or_a_lost_letter() -> None:
    # PDFium gives "ffi" as three characters at one origin, each with a slice of the box.
    left = run("e", 100, 100)
    lig = [
        Glyph(ch, 105 + i * 3, 92, 108 + i * 3, 102, 105, 100, 10, 0, 1.0, 0.0)
        for i, ch in enumerate("ffi")
    ]
    right = run("cient", 114, 100)
    assert lines(left + lig + right) == [["efficient"]]


def test_next_line_starting_right_of_the_line_above_opens_a_block() -> None:
    glyphs = run("First line", 100, 300) + run("Second", 110, 312)
    assert lines(glyphs) == [["First line"], ["Second"]]


def test_numbered_item_keeps_its_hanging_continuation() -> None:
    glyphs = run("1. Item", 100, 300) + run("wraps here", 110, 312)
    assert lines(glyphs) == [["1. Item", "wraps here"]]


def test_baseline_step_beyond_paragraph_spacing_opens_a_block() -> None:
    glyphs = run("Above", 100, 300) + run("Below", 100, 314.9) + run("Apart", 100, 330.1)
    assert lines(glyphs) == [["Above", "Below"], ["Apart"]]


def test_word_gap_inserts_a_space_and_wide_gap_splits_the_line() -> None:
    glyphs = run("ab", 100, 100) + run("cd", 112, 100) + run("ef", 130, 100)
    assert lines(glyphs) == [["ab cd", "ef"]]


def test_generated_space_hint_counts_only_over_a_visible_gap() -> None:
    # Overhang narrows a real word gap below the space threshold; PDFium's generated space
    # decides there, but not over a hairline gap such as math italic "PE".
    word = run("of", 100, 100)
    near = run("the", 111.0, 100)
    hairline = run("the", 110.2, 100)
    hinted = [near[0]._replace(gap=True), *near[1:]]
    hinted_hairline = [hairline[0]._replace(gap=True), *hairline[1:]]
    assert lines(word + near) == [["ofthe"]]
    assert lines(word + hinted) == [["of the"]]
    assert lines(word + hinted_hairline) == [["ofthe"]]


def test_space_between_two_styles_is_a_span_of_its_own() -> None:
    # A bold field name and its value: the value's span starts at its text (pdf-raft).
    glyphs = run("key", 100, 100, style=1) + run("value", 118, 100)
    (block,) = text_blocks(glyphs, STYLES)
    spans = [span.text for span in block.lines[0].spans]
    assert spans == ["key", " ", "value"]


def test_later_painted_words_and_citation_fit_the_gaps_on_their_baselines() -> None:
    # The painter emits two lines of body text, then their emphasized words and citation.
    glyphs = (
        run("A reader ", 50, 100)
        + run(" retry.", 115, 100)
        + run("See (", 50, 112)
        + run(").", 95, 112)
        + run("NEVER", 95, 100, size=8, style=1)
        + run("[D1]", 75, 112)
    )
    (block,) = text_blocks(glyphs, STYLES)
    assert [line.text for line in block.lines] == ["A reader NEVER retry.", "See ([D1])."]


def test_separate_columns_with_matching_baselines_keep_their_reading_order() -> None:
    # Even a narrow gutter does not make the second column a late addition to the first.
    glyphs = (
        run("A reader ", 50, 100)
        + run(" retry.", 115, 100)
        + run("Next line", 50, 112)
        + run("NEVER", 95, 100, size=8, style=1)
        + run("South", 153, 100)
        + run("rate", 153, 112)
    )
    actual = [line.text for block in text_blocks(glyphs, STYLES) for line in block.lines]
    assert actual == ["A reader NEVER retry.", "Next line", "South", "rate"]


def test_later_painted_word_at_the_end_of_a_wrapping_line() -> None:
    glyphs = (
        run("The reader ", 50, 100) + run("retry.", 50, 112) + run("MAY", 105, 100, size=8, style=1)
    )
    (block,) = text_blocks(glyphs, STYLES)
    assert [line.text for line in block.lines] == ["The reader MAY", "retry."]


def _block(x: float, y: float, text: str, height: float = 13.6) -> TextBlock:
    span = Span(bbox=(x, y, x + 50, y + height), text=text, size=10)
    line = Line(bbox=span.bbox, spans=(span,))
    return TextBlock(bbox=span.bbox, lines=(line,))


def test_blocks_on_one_row_read_left_to_right_despite_font_ascent() -> None:
    # A bullet in another font can report its top lower than its item's text (RFC 9110).
    item = _block(96, 256.1, "if true, continue to step 3")
    bullet = _block(87.7, 257.3, "◦", height=11.6)
    below = _block(96, 272.2, "if false, respond 412")
    ordered = _ordered((item, below, bullet), 595, 10)
    assert [b.text for b in ordered] == [
        "◦",
        "if true, continue to step 3",
        "if false, respond 412",
    ]


def test_tex_symbol_codes_below_space_map_through_the_oms_encoding() -> None:
    assert _text(None, 0, 0x1C, True) == "≪"
    assert _text(None, 0, 0x02, False) == "-"  # PDFium's mark for a line-end hyphen.


def test_rotated_page_maps_to_upright_top_left_coordinates() -> None:
    # /Rotate 90 turns the page a quarter clockwise for display.
    frame = Frame(0, 0, 612, 792, turns=1)
    assert (frame.width, frame.height) == (792, 612)
    assert frame.point(0, 792) == (792, 0)  # The unrotated top-left becomes the top-right.
    assert frame.point(0, 0) == (0, 0)  # The unrotated bottom-left becomes the top-left.
    assert frame.box(100, 700, 200, 710) == (700, 100, 710, 200)
    assert frame.vector(1, 0) == (0, 1)  # Unrotated left-to-right text now runs downward.


def test_subscript_under_superscript_stays_with_the_same_base() -> None:
    glyphs = (
        run("b", 100, 100, size=12)
        + run("2 ", 106, 96, size=8)
        + run("i", 106, 103, size=8)
        + run("= x", 113, 100, size=12)
    )
    (block,) = text_blocks(glyphs, STYLES)
    assert len(block.lines) == 1
    assert "b² <sub>i</sub>" in block.text
