"""A button that stands as a word in a line of text is read with the line."""

from dataclasses import replace

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.engine.snapshot.word_buttons import read_word_buttons
from hearth.models import ScrapeOptions

URL = "https://example.com/paper"


def el(tag: str, *children: Node | str, **attrs: str) -> Node:
    """An element whose words stand one after the other on one line, eight pixels a letter."""
    return Node(tag, attrs=attrs, children=tuple(_plain(c) for c in children))


def _plain(item: Node | str) -> Node:
    return Node("#text", text=item) if isinstance(item, str) else item


def placed(node: Node, x: float = 100, y: float = 200) -> Node:
    if node.rect is not None:
        return node
    if node.tag == "#text":
        return replace(node, rect=Rect(x, y, 8 * len(node.text), 20))
    children, start = [], x
    for child in node.children:
        children.append(placed(child, x, y))
        x += 8 * len(text_content(child)) if child.styles.get("display") != "none" else 0
    return replace(node, rect=Rect(start, y, x - start, 20), children=tuple(children))


def at(words: str, x: float, y: float) -> Node:
    return placed(_plain(words), x, y)


def page(*children: Node) -> PageSnapshot:
    prose = el("p", "The survey ran for nine summers on the northern shore of the lake. " * 4)
    return PageSnapshot(
        URL,
        URL,
        el("body", el("h1", "Lake survey"), *map(placed, children), placed(prose, y=400)),
        200,
    )


def markdown(*children: Node) -> str:
    return from_snapshot(read_word_buttons(page(*children)), ScrapeOptions()).markdown


def test_a_journals_name_on_a_button_starts_its_reference() -> None:
    hidden = Node("div", styles={"display": "none"}, children=(_plain("Search this journal"),))
    name = el("button", "Lake Letters", **{"aria-expanded": "false"})
    line = el("div", el("div", name, hidden, ". 2016 Jun 3;11(6):e015."))
    assert "Lake Letters. 2016 Jun 3" in markdown(line)


def test_a_reference_that_wraps_still_begins_with_its_journal() -> None:
    rest = Node("#text", text=". 2016 Jun 3;11(6):e015. " * 9, rect=Rect(100, 200, 700, 60))
    assert "Lake Letters. 2016" in markdown(el("div", el("button", "Lake Letters"), rest))


def test_every_author_of_a_list_is_named() -> None:
    def author(node: Node, end: str = " ,") -> Node:
        return el("span", el("span", node), *([end] if end else []))

    names = (
        author(el("a", "Ann Reed", href="/ann")),
        author(el("button", "Bo Marsh")),
        author(el("button", "Cy Holt"), ""),
    )
    result = markdown(el("div", "Authors:", *names))
    assert "Bo Marsh" in result
    assert "Cy Holt" in result


def test_the_last_name_may_begin_the_next_line() -> None:
    first = el("span", el("button", "Bo Marsh"), " ,")
    last = placed(el("button", "Cy Holt"), 100, 228)
    assert "Cy Holt" in markdown(el("div", placed(first, 400), last))


@pytest.mark.parametrize(
    "line",
    [
        el("div", el("button", "Save"), el("button", "Share")),
        el(
            "div",
            el("button", "Save"),
            at(". A new line", 100, 224),
        ),
        el(
            "div",
            el("button", "Save"),
            at(", far off", 300, 200),
        ),
        el("div", el("button", "Save", disabled=""), ", then print"),
        el("div", "Sort by", el("button", "Save"), "12 results"),
    ],
)
def test_a_command_stays_out(line: Node) -> None:
    before = page(line)
    assert read_word_buttons(before) is before
