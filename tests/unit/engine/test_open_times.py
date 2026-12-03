from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://tables.example/venues/north-beach"
BOX = Rect(200, 120, 380, 40)


def box(tag: str, *children: Node, **attrs: str) -> Node:
    return Node(tag, attrs=attrs, children=children, rect=BOX)


def txt(value: str) -> Node:
    return Node("#text", text=value, rect=BOX)


def slot(time: str, area: str = "", **attrs: str) -> Node:
    parts = (box("div", txt(time)), *((box("div", txt(area)),) if area else ()))
    return box("button", *parts, type="button", **attrs)


def read(*children: Node) -> str:
    root = box("main", box("h1", txt("North Beach Pizzeria")), *children)
    return from_snapshot(
        PageSnapshot(URL, URL, root, http_status=200, title="Reserve"), ScrapeOptions()
    ).markdown


def test_open_time_buttons_are_listed_under_their_heading_in_page_order() -> None:
    notify = box("button", box("span", txt("Notify")), **{"aria-label": "Notify for Lunch"})
    lunch = box(
        "div",
        slot("11:30 AM", "Dining room"),
        slot("11:45 AM", "Dining room"),
        slot("1:15 PM", "Bar $ 25"),
        notify,
    )
    # Rows of wrappers: the last row holds a single time, which still belongs to the list.
    dinner = box(
        "div",
        box("div", box("div", slot("9:15 PM")), box("div", slot("9:30 PM"))),
        box("div", box("div", slot("21:45"))),
    )
    markdown = read(
        box("div", box("h2", txt("lunch")), lunch),
        box("div", box("h2", txt("dinner")), dinner),
    )
    assert (
        "## lunch\n\n- 11:30 AM Dining room\n- 11:45 AM Dining room\n- 1:15 PM Bar $25\n\n"
        "## dinner\n\n- 9:15 PM\n- 9:30 PM\n- 21:45"
    ) in markdown
    assert "Notify" not in markdown


def test_lone_disabled_wordy_and_control_buttons_stay_out() -> None:
    markdown = read(
        box("h2", txt("Times")),
        box("div", slot("6:00 PM", "Patio"), box("p", txt("Call for later tables."))),
        box("div", slot("7:00 PM", disabled=""), slot("7:15 PM", **{"aria-disabled": "true"})),
        box(
            "div",
            box("button", txt("0:18 Robert Pattinson asked about playing Bond in 2010")),
            box("button", txt("1:14 Would it really cost a fortune to rejoin")),
        ),
        box("div", box("button", txt("Select")), box("button", txt("Book")), box("button")),
    )
    assert "Call for later tables." in markdown
    for word in ("6:00", "7:00", "7:15", "0:18", "1:14", "Select", "Book"):
        assert word not in markdown
