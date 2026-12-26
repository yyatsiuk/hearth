"""A narrow column of labelled facts at the edge of a page is read with it."""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

COLUMN = Rect(972, 700, 260, 700)


def node(tag: str, *children: Node | str, box: Rect = COLUMN, href: str = "") -> Node:
    parts = tuple(Node("#text", text=c, rect=box) if isinstance(c, str) else c for c in children)
    return Node(tag, attrs={"href": href} if href else {}, rect=box, children=parts)


def read(*rows: Node) -> str:
    wide = Rect(40, 300, 860, 900)
    prose = "The old ferry crosses the lake twice a day and carries the mail in winter. " * 2
    words = [node("a", f"long keyword {n} of the ferry", href=f"/k/{n}") for n in range(12)]
    column = node("div", node("section", *rows), node("section", *words))
    main = node("div", node("h1", "The Ferry", box=wide), node("p", prose, box=wide), box=wide)
    page = Rect(0, 0, 1280, 2000)
    root = node("body", node("div", main, column, box=page), box=page)
    url = "https://example.org/film/ferry"
    snapshot = PageSnapshot(url, url, root, 200, viewport=(1280, 900), scroll_size=(1280, 2000))
    return from_snapshot(snapshot, ScrapeOptions()).markdown


def test_labelled_values_beside_the_text_are_read_and_the_links_below_are_not() -> None:
    facts = {"Status": "Released", "Budget": "$25,000", "Revenue": "$28,341"}
    output = read(*(node("p", node("strong", label), v) for label, v in facts.items()))
    assert "$25,000" in output and "$28,341" in output
    assert "long keyword 4" not in output


def test_two_values_or_dated_links_do_not_keep_a_menu() -> None:
    two = [node("p", node("strong", f"Label {n}"), f"value {n}") for n in range(2)]
    assert "value 1" not in read(*two)
    dated = [
        node("li", node("strong", f"May {n}"), " - ", node("a", f"news {n}", href="/n"), ".")
        for n in range(5)
    ]
    assert "news 3" not in read(*dated)
    linked = [
        node("a", node("div", node("b", f"Ann {n}"), f": post {n}"), href="/p") for n in range(5)
    ]
    assert "post 3" not in read(*linked)
