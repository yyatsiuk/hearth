"""A table of links is content when nothing stands beside it, however narrow it is."""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://example.com/instruments"
PROSE = "The maker kept a ledger of every instrument that left the workshop on the hill. " * 4


def box(tag: str, rect: Rect, *children: Node | str, **attrs: str) -> Node:
    nodes = (Node("#text", text=c, rect=rect) if isinstance(c, str) else c for c in children)
    return Node(tag, attrs=attrs, rect=rect, children=tuple(nodes))


def link_table(x: float, y: float, rows: int = 40, *, heading: bool = True) -> Node:
    """What a table shrinks to on a page without a stylesheet: as wide as its text."""

    def row(at: int, *cells: Node | str, tag: str = "td") -> Node:
        line = Rect(x, y + 20 * at, 220, 20)
        return box("tr", line, *(box(tag, line, cell) for cell in cells))

    links = [
        row(
            i + 1,
            box("a", Rect(x, y + 20 * (i + 1), 100, 20), f"Violin {i}", href=f"/item/{i}"),
            box("a", Rect(x + 110, y + 20 * (i + 1), 100, 20), f"Maker {i}", href=f"/maker/{i}"),
        )
        for i in range(rows)
    ]
    head = [row(0, "Item", "Maker", tag="th")] if heading else []
    return box("table", Rect(x, y, 220, 20 * (rows + 1)), *head, *links)


def read(*children: Node, height: float = 1200) -> str:
    body = box("body", Rect(0, 0, 1280, height), *children)
    shot = PageSnapshot(URL, URL, body, 200, viewport=(1280, 800), scroll_size=(1280, height))
    return from_snapshot(shot, ScrapeOptions()).markdown


def title(y: float = 10) -> Node:
    return box("h1", Rect(8, y, 1264, 40), "Instruments in the north room")


def test_a_narrow_link_table_with_nothing_beside_it_is_read() -> None:
    for heading in (True, False):
        text = read(title(), link_table(8, 100, heading=heading))
        assert "Violin 0" in text and "Violin 39" in text, heading


def test_a_link_table_beside_the_text_is_still_a_side_menu() -> None:
    article = box("p", Rect(300, 100, 900, 700), PROSE)
    text = read(title(), link_table(8, 100, heading=False), article)
    assert "ledger" in text and "Violin 0" not in text


def test_text_above_and_below_the_table_is_not_beside_it() -> None:
    above = box("p", Rect(8, 60, 1264, 40), PROSE)
    below = box("p", Rect(8, 940, 1264, 40), PROSE)
    text = read(title(), above, link_table(8, 100), below)
    assert "Violin 0" in text and "Violin 39" in text


def test_a_short_table_with_column_headings_at_the_end_of_a_page_is_read() -> None:
    prose = box("p", Rect(8, 60, 1264, 900), PROSE)
    text = read(title(), prose, link_table(8, 1100, rows=3), height=1190)
    assert "Violin 0" in text and "Maker 2" in text
