"""A code editor's lines are one piece of code, without the numbers beside them."""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.editor_lines import join_editor_lines
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

BOX = Rect(100, 200, 600, 40)
URL = "https://example.com/pen"


def el(tag: str, *children: Node | str, name: str = "") -> Node:
    parts = (Node("#text", text=c, rect=BOX) if isinstance(c, str) else c for c in children)
    return Node(tag, attrs={"class": name} if name else {}, rect=BOX, children=tuple(parts))


def line(number: int, *text: str) -> Node:
    return el(
        "div",
        el(
            "div",
            el("div", str(number), name="CodeMirror-linenumber CodeMirror-gutter-elt"),
            name="CodeMirror-gutter-wrapper",
        ),
        el("pre", el("span", *(el("span", t) for t in text)), name=" CodeMirror-line "),
    )


def page(*lines: Node) -> PageSnapshot:
    editor = el("div", el("div", *lines, name="CodeMirror-code"), name="CodeMirror")
    return PageSnapshot(URL, URL, el("body", el("h2", "Script"), editor), 200)


def test_an_editors_lines_are_one_block_of_code() -> None:
    lines = (line(1, "for x in ", "rows:"), line(2, "\u200b"), line(3, "    show(x)"))
    markdown = from_snapshot(join_editor_lines(page(*lines)), ScrapeOptions()).markdown
    assert "```\nfor x in rows:\n\n    show(x)\n```" in markdown
    assert markdown.count("```") == 2


def test_a_page_without_such_an_editor_is_left_as_it_was_captured() -> None:
    plain = PageSnapshot(URL, URL, el("body", el("pre", "one"), el("pre", "two")), 200)
    assert join_editor_lines(plain) is plain
    single = page(line(1, "one"))
    assert join_editor_lines(single) is single
