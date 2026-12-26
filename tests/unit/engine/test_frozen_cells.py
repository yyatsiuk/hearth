"""A cell that stays in place while its table scrolls sideways is a part of the table."""

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

_TEAMS = ("Harbour Rovers", "Lantern Town", "Pebble Athletic", "Orchard United")


def _node(tag: str, *children: Node | str, box: Rect, position: str = "static", href="") -> Node:
    inside = tuple(Node("#text", text=c, rect=box) if isinstance(c, str) else c for c in children)
    styles = {"position": position, "display": "block"}
    return Node(tag, attrs={"href": href} if href else {}, rect=box, styles=styles, children=inside)


def _row(index: int, team: str) -> Node:
    y = 300 + index * 34
    cell = Rect(120, y, 190, 34)
    names = [_node("a", team, box=cell, href=f"/{part}/{index}") for part in ("team", "crest")]
    values = [
        _node("div", str(10 + index + column), box=Rect(320 + column * 60, y, 60, 34))
        for column in range(3)
    ]
    frozen = _node("div", *names, box=cell, position="sticky")
    return _node("div", frozen, *values, box=Rect(120, y, 700, 34))


def _read(*nodes: Node) -> str:
    root = _node(
        "body", _node("main", *nodes, box=Rect(0, 0, 1280, 1800)), box=Rect(0, 0, 1280, 2000)
    )
    url = "https://example.org/league"
    snapshot = PageSnapshot(url, url, root, 200, viewport=(1280, 900), scroll_size=(1280, 2000))
    return from_snapshot(snapshot, ScrapeOptions()).markdown


def test_the_names_in_a_column_that_stays_in_place_are_read() -> None:
    output = _read(*(_row(index, team) for index, team in enumerate(_TEAMS)))
    assert all(team in output for team in _TEAMS)


def test_a_rail_of_links_that_stays_beside_the_text_is_still_dropped() -> None:
    rail = Rect(0, 300, 200, 700)
    links = [_node("a", f"Harbour page {n}", box=rail, href=f"/p/{n}") for n in range(9)]
    text = "The harbour bridge closes in June for the survey of its older piers. " * 9
    article = _node(
        "div", _node("p", text, box=Rect(320, 300, 600, 700)), box=Rect(320, 300, 600, 700)
    )
    beside = _node("div", "Weather at the pier", box=Rect(960, 300, 200, 700))
    row = _node(
        "div",
        _node("div", *links, box=rail, position="sticky"),
        article,
        beside,
        box=Rect(0, 300, 1280, 700),
    )
    output = _read(row)
    assert "older piers" in output and "Harbour page 4" not in output
