from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://guide.example/ramen-capitol-hill"
BOX = Rect(80, 300, 740, 60)


def box(tag: str, *children: Node) -> Node:
    return Node(tag, children=children, rect=BOX, styles={"display": "block"})


def txt(value: str) -> Node:
    return Node("#text", text=value, rect=BOX)


def read(*children: Node) -> str:
    root = box("main", box("h1", txt("Ramen House")), *children)
    snapshot = PageSnapshot(URL, URL, root, http_status=200, title="Ramen House")
    return from_snapshot(snapshot, ScrapeOptions()).markdown


def _row(day: str, hours: str, *, shown: bool) -> Node:
    rect = BOX if shown else None
    full = Node(
        "span", {"class": "full-day"}, children=(Node("#text", text=day, rect=rect),), rect=rect
    )
    short = Node("span", {"class": "short-day"}, children=(Node("#text", text=day[:3]),))
    cells = (
        Node("td", children=(full, short), rect=rect),
        Node("td", children=(Node("#text", text=hours, rect=rect),), rect=rect),
    )
    return Node("tr", children=cells, rect=rect)


def test_a_weekday_table_showing_only_today_keeps_every_day() -> None:
    days = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
    rows = tuple(_row(d, "11AM-11PM", shown=d == "Thursday") for d in days)
    table = box("table", box("tbody", *rows))
    markdown = read(box("h2", txt("Opening hours")), table)
    for day in days:
        assert f"| {day} | 11AM-11PM |" in markdown or f"{day} | 11AM-11PM" in markdown
    assert "Thu |" not in markdown and "SundaySun" not in markdown
    # Hidden rows of any other table (a filter's, a pager's) stay hidden.
    other = box(
        "table", box("tbody", _row("Alpha", "1", shown=True), _row("Beta", "2", shown=False))
    )
    assert "Beta" not in read(other)
