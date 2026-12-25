"""A button that holds an entry of a list is read; a button that only does something is not."""

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.extract.content_buttons import content_button
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

BOX = Rect(100, 200, 600, 40)
URL = "https://catalogue.example/plants"


def el(tag: str, *children: Node | str, **attrs: str) -> Node:
    return Node(
        tag,
        attrs={k.replace("_", "-"): v for k, v in attrs.items()},
        rect=BOX,
        children=tuple(
            Node("#text", text=c, rect=BOX) if isinstance(c, str) else c for c in children
        ),
    )


def card(n: int, **attrs: str) -> Node:
    return el("button", el("h2", f"Fern {n}"), el("p", f"Shade plant, pot of {n} litres"), **attrs)


def read(*nodes: Node, mode: str = "main") -> str:
    root = el("body", el("main", el("h1", "Plants"), *nodes))
    options = ScrapeOptions().model_copy(update={"mode": mode})
    return from_snapshot(PageSnapshot(URL, URL, root, 200), options).markdown


@pytest.mark.parametrize("mode", ["main", "full"])
def test_a_list_whose_entries_are_buttons_is_read(mode: str) -> None:
    text = read(el("div", *(card(n) for n in range(1, 30))), mode=mode)
    assert all(f"## Fern {n}\n\nShade plant, pot of {n} litres" in text for n in (1, 17, 29))


def test_three_lines_without_a_heading_are_an_entry_too() -> None:
    entry = el(
        "button",
        el("div", "Maidenhair fern from the north house"),
        el("div", "Pot of 12 litres"),
        el("div", "In stock at the garden"),
    )
    assert "Pot of 12 litres" in read(entry)


@pytest.mark.parametrize(
    "button",
    [
        el("button", "Add to basket"),
        el("button", el("h2", "Filter")),
        el("button", el("span", "Sort"), el("span", "by"), el("span", "price and name of plant")),
        el("button", el("div", "One"), el("div", "Two"), el("div", "Three")),
        el("button", el("div", "Add to basket"), el("div", "x" * 80)),
    ],
)
def test_a_command_stays_out(button: Node) -> None:
    assert content_button(button, blocked=False) is button


@pytest.mark.parametrize("attrs", [{"aria_expanded": "false"}, {"aria_haspopup": "menu"}])
def test_a_button_that_opens_a_panel_or_menu_is_no_entry(attrs: dict[str, str]) -> None:
    button = card(1, **attrs)
    assert content_button(button, blocked=False) is button


@pytest.mark.parametrize("outer", ["nav", "pre"])
def test_navigation_and_code_keep_their_buttons_out(outer: str) -> None:
    assert "Shade plant" not in read(el("p", "Open daily."), el(outer, card(1)))


def test_text_the_page_hides_makes_no_entry() -> None:
    hidden = Node("p", styles={"display": "none"}, children=el("p", "Shade plant").children)
    button = el("button", el("h2", "Fern"), hidden)
    assert content_button(button, blocked=False) is button


def test_an_element_with_the_role_of_a_button_was_never_dropped() -> None:
    assert "Shade plant" in read(el("div", *card(1).children, role="button"))


def test_entries_that_appear_under_the_pointer_are_read_with_the_warning() -> None:
    def tile(n: int) -> Node:
        words = (el("h2", f"Fern {n}"), el("p", f"Shade plant, pot of {n} litres"))
        over = Node("div", styles={"opacity": "0"}, rect=BOX, children=words)
        return el("button", el("span", "new"), over)

    root = el("body", el("main", *(tile(n) for n in range(1, 40))))
    document = from_snapshot(PageSnapshot(URL, URL, root, 200), ScrapeOptions())
    assert "Shade plant, pot of 39 litres" in document.markdown
    assert "hidden_text" in document.diagnostics.warnings


FARE = ("Coast line, one change", "$49.50", "Departs 7:30 PM")


def test_a_fare_card_with_its_day_keeps_its_price_and_departure() -> None:
    day = el("time", "Nov 9, 2026", datetime="2026-11-09")
    text = read(el("button", el("h3", FARE[0]), day, el("div", FARE[1]), el("div", FARE[2])))
    assert all(part in text for part in (*FARE, "Nov 9, 2026"))


def test_a_date_button_that_is_no_card_still_gives_its_date_only() -> None:
    day = el("time", "Nov 9, 2026", datetime="2026-11-09")
    text = read(el("p", "The harvest was early this year."), el("button", day, " Follow"))
    assert "Nov 9, 2026" in text and "Follow" not in text


def test_a_fare_that_is_no_card_reads_as_before() -> None:
    assert "$49.50 7:30 PM" in read(el("button", el("span", "$49.50"), el("span", "7:30 PM")))


@pytest.mark.parametrize("attrs", [{"aria_pressed": "false"}, {"role": "tab"}])
def test_a_filter_with_a_name_and_a_count_is_no_entry(attrs: dict[str, str]) -> None:
    chip = el("button", el("h3", "Ferns"), el("p", "24 results"), **attrs)
    assert content_button(chip, blocked=False) is chip
    assert "24 results" not in read(el("p", "Open daily."), chip)


@pytest.mark.parametrize("attrs", [{"role": "radio"}, {"disabled": ""}, {"aria_pressed": "true"}])
def test_a_plan_to_choose_is_an_entry_when_it_has_three_lines(attrs: dict[str, str]) -> None:
    plan = el(
        "button",
        el("h3", "Garden pass"),
        el("p", "Entry to every glasshouse for a year"),
        el("p", "Two guests on weekdays"),
        **attrs,
    )
    assert "Two guests on weekdays" in read(el("p", "Open daily."), plan)


@pytest.mark.parametrize(
    "outer",
    [{"role": "listbox"}, {"class": "date-picker"}],
)
def test_cards_in_a_picker_stay_out(outer: dict[str, str]) -> None:
    assert "Shade plant" not in read(el("p", "Open daily."), el("div", card(1), **outer))


def test_cards_in_a_feedback_form_stay_out() -> None:
    form = el("form", el("p", "Was this page helpful?"), card(1), el("textarea"))
    assert "Shade plant" not in read(el("p", "Open daily."), form)
