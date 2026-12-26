"""A notice about cookies pinned over a page is not part of it."""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

_NOTICE = "This shop keeps cookies to show you pebbles and to count its visits. " * 7
_TITLES = ("Birth and family papers", "Identity card for a child", "Passport for a grown person")


def _node(tag: str, *children: Node | str, box: Rect, pinned: bool = False, **attrs: str) -> Node:
    inside = tuple(Node("#text", text=c, rect=box) if isinstance(c, str) else c for c in children)
    styles = {"position": "fixed" if pinned else "static", "display": "block"}
    return Node(tag, attrs=attrs, rect=box, styles=styles, children=inside)


def _read(notice: Node, *article: Node) -> str:
    box = Rect(300, 200, 700, 1200)
    main = _node("main", _node("article", *article, box=box), box=box)
    page = Rect(0, 0, 1280, 2000)
    root = _node("body", _node("div", notice, box=Rect(0, 0, 1280, 0)), main, box=page)
    url = "https://example.org/papers"
    snapshot = PageSnapshot(url, url, root, 200, viewport=(1280, 900), scroll_size=(1280, 2000))
    return from_snapshot(snapshot, ScrapeOptions()).markdown


def _index() -> tuple[Node, ...]:
    """An article that is only a list of links, as an index of a government site is."""
    box = Rect(300, 260, 700, 40)
    links = [
        _node("li", _node("a", f"{title} {n}", box=box, href=f"/papers/{n}"), box=box)
        for n, title in enumerate(_TITLES * 4)
    ]
    return (_node("h1", "Papers", box=box), _node("div", _node("ul", *links, box=box), box=box))


def _notice(text: str, *, pinned: bool = True) -> Node:
    box = Rect(12, 600, 770, 200)
    return _node("div", _node("p", text, box=box), box=box, pinned=pinned)


def test_an_index_is_read_and_the_pinned_notice_is_not() -> None:
    text = _read(_notice(_NOTICE), *_index())
    assert "Passport for a grown person 11" in text
    assert "cookies" not in text


def test_a_pinned_box_about_something_else_and_a_text_about_cookies_stay() -> None:
    other = _NOTICE.replace("cookies", "walnuts")
    body = _node("p", "Prose about the harbour. " * 14, box=Rect(300, 260, 700, 400))
    assert "walnuts" in _read(_notice(other), body)
    assert "cookies" in _read(_notice(_NOTICE, pinned=False), body)
