"""Synthetic visible elements and a short article for snapshot tests."""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

BOX = Rect(100, 200, 600, 40)
URL = "https://social.example/@writer/1"
BODY = "The harvest was early this year and the whole village helped bring it in."


def el(tag: str, *children: Node | str, **attrs: str) -> Node:
    return Node(
        tag,
        attrs=attrs,
        rect=BOX,
        children=tuple(
            Node("#text", text=c, rect=BOX) if isinstance(c, str) else c for c in children
        ),
    )


def read(*extra: Node) -> str:
    post = el("article", el("p", BODY), *extra)
    snapshot = PageSnapshot(URL, URL, el("body", el("main", post)), 200)
    return from_snapshot(snapshot, ScrapeOptions()).markdown
