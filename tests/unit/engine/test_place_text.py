from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

URL = "https://clinic.example/locations/austin"
BOX = Rect(80, 300, 740, 60)


def box(tag: str, *children: Node, display: str = "block", **attrs: str) -> Node:
    return Node(tag, attrs=attrs, children=children, rect=BOX, styles={"display": display})


def txt(value: str) -> Node:
    return Node("#text", text=value, rect=BOX)


def read(*children: Node) -> str:
    root = box("main", box("h1", txt("South Austin")), *children)
    snapshot = PageSnapshot(URL, URL, root, http_status=200, title="Clinic")
    return from_snapshot(snapshot, ScrapeOptions()).markdown


def test_items_of_a_flex_row_do_not_run_their_words_together() -> None:
    row = box(
        "div",
        box("span", txt("Saturday")),
        box("span", txt("9:00 am \u2013 5:00 pm")),
        display="flex",
    )
    price = box("div", box("span", txt("$")), box("span", txt("19")), display="flex")
    word = box("p", box("span", txt("walk")), box("span", txt("-ins welcome")))
    markdown = read(row, price, word)
    assert "Saturday 9:00 am \u2013 5:00 pm" in markdown
    assert "$19" in markdown and "walk-ins welcome" in markdown


def test_a_phone_link_keeps_its_number_as_text() -> None:
    call = box("p", box("a", txt("Call Us"), href="tel:(510)%20555-0134"))
    shown = box("p", box("a", txt("(510) 555-0134"), href="tel:+15105550134"))
    markdown = read(call, shown)
    assert "Call Us (510) 555-0134" in markdown
    assert markdown.count("555-0134") == 2
