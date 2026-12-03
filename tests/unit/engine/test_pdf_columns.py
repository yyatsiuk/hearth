"""Reading order when the printable columns do not meet at the page midpoint."""

from hearth.engine.pdf.columns import _columns
from hearth.engine.pdf.reader import _ordered
from hearth.engine.pdf.structure import Line, Span, TextBlock, structured_text


def line(text: str, x: float, y: float, right: float, font: str = "Helvetica") -> Line:
    box = (x, y, right, y + 10)
    return Line(bbox=box, spans=(Span(bbox=box, text=text, size=10, font=font),))


def block(*lines: Line) -> TextBlock:
    return TextBlock(
        bbox=(
            min(item.bbox[0] for item in lines),
            min(item.bbox[1] for item in lines),
            max(item.bbox[2] for item in lines),
            max(item.bbox[3] for item in lines),
        ),
        lines=lines,
    )


def test_columns_share_a_heading_band_above_off_centre_gutter() -> None:
    title = block(line("A title above both columns", 40, 20, 510))
    labels = block(line("West", 130, 50, 155), line("East", 420, 50, 445))
    west = block(line("Western paragraph begins", 40, 70, 330))
    west_end = block(line("Western paragraph ends", 40, 95, 331))
    east = block(line("Eastern paragraph begins", 345, 69, 560))
    east_end = block(line("Eastern paragraph ends", 345, 102, 561))
    for heading in ((), (title,)):
        ordered = _ordered((*heading, labels, east, west, east_end, west_end), 600, 10)
        assert [b.text for b in ordered] == [b.text for b in heading] + [
            "West",
            west.text,
            west_end.text,
            "East",
            east.text,
            east_end.text,
        ]


def test_a_table_beside_prose_moves_as_one_rectangle() -> None:
    # A table marker stands for all its rows until _page_items installs the Markdown.
    table = TextBlock(bbox=(40, 60, 335, 210))
    before = block(line("Caption for the table", 40, 45, 180))
    after = block(line("After the table", 40, 220, 170))
    right = block(
        line("First line of the adjacent paragraph", 345, 55, 560),
        line("One more line", 345, 68, 465),
    )
    assert _ordered((before, right, table, after), 600, 10) == (before, table, after, right)


def test_wingdings_list_arrow_and_a_literal_fraction() -> None:
    bullet = line("¾", 30, 20, 40, "Wingdings-Regular")
    fraction = line("¾", 30, 20, 40, "Helvetica")
    tail = line(" of a cup", 41, 20, 95)

    def phrase(first: Line) -> str:
        return structured_text(
            block(Line(bbox=(30, 20, 95, 30), spans=first.spans + tail.spans)), 10
        )

    assert phrase(bullet) == "- of a cup"
    assert phrase(fraction) == "¾ of a cup"


def test_paired_footer_stays_together_below_columns() -> None:
    west = block(line("A full paragraph in the left column.", 30, 40, 290))
    east = block(line("A full paragraph in the right column.", 310, 40, 565))
    footer = block(line("Proceedings", 50, 700, 100), line("Page 3", 520, 700, 550))
    assert _ordered((west, east, footer), 600, 10) == (west, east, footer)


def test_page_heading_and_number_stay_above_both_columns() -> None:
    head = block(line("About this document", 30, 20, 160), line("Page 2", 495, 20, 565, "Bold"))
    west = block(line("A full paragraph in the left column.", 30, 40, 290))
    east = block(line("A full paragraph in the right column.", 310, 40, 565))
    assert _ordered((head, west, east), 600, 10) == (head, west, east)


def test_one_pair_of_diagram_labels_does_not_move_the_column_boundary() -> None:
    label = block(line("Measurement in seconds", 140, 310, 328))
    other = block(line("Measurement in seconds", 345, 310, 486))
    assert _columns((label, other), 600, 10) is None
