"""Items that keep their text behind a click on their name are found by their shape."""

import asyncio
import time
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from hearth.engine.browser import closed_items as module
from hearth.engine.browser import open_items
from hearth.engine.browser.closed_items import closed_items, closed_note, places, shown_words
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect

NAMES = ("raise mast", "lower mast", "trim sail", "drop anchor")
SEEN = Rect(0, 0, 600, 20)


def words(value: str, *, shown: bool = True) -> Node:
    return Node("#text", text=value, rect=SEEN if shown else None)


def el(tag: str, *children: Node, shown: bool = True, **attrs: str) -> Node:
    named = {key.rstrip("_").replace("_", "-"): value for key, value in attrs.items()}
    return Node(tag, attrs=named, rect=SEEN if shown else None, children=children)


def item(name: str, text: str, *, holder: str = "li", href: str = "", role: str = "") -> Node:
    body = el("div", words(text, shown=False), shown=False, class_="body")
    return el(
        holder, el("div", words(name), class_="name"), body, class_="row", href=href, role=role
    )


def described(name: str) -> str:
    return f"Asks the crew to {name} and returns once the bosun has answered."


def page(*items: Node, holder: str = "ul") -> Node:
    return el("html", el("body", el("main", el(holder, *items))))


def rows() -> list[Node]:
    return [item(name, described(name)) for name in NAMES]


def test_like_items_with_a_hidden_text_after_their_name_are_found() -> None:
    (group,) = closed_items(page(*rows())).values()
    assert group.names == list(NAMES)
    assert group.texts == [described(name) for name in NAMES]


@pytest.mark.parametrize(
    "items",
    [
        pytest.param(rows()[:2], id="two are no list"),
        pytest.param([item("More", described(n)) for n in NAMES], id="one name for all"),
        pytest.param(
            [item(n, "The same words are under every name here.") for n in NAMES], id="one text"
        ),
        pytest.param([item(n, "Check price") for n in NAMES], id="a label"),
        pytest.param([item(described(n), described(n)) for n in NAMES], id="another layout"),
        pytest.param([item(n, described(n), holder="a", href="/x") for n in NAMES], id="in a link"),
        pytest.param([item(n, described(n), role="menu") for n in NAMES], id="in a menu"),
        pytest.param(
            [el("li", el("details", *item(n, described(n)).children)) for n in NAMES],
            id="details are read as they are",
        ),
    ],
)
def test_other_hidden_text_is_not_an_item(items: list[Node]) -> None:
    assert closed_items(page(*items)) == {}


def test_items_inside_a_frame_are_not_looked_for() -> None:
    framed = replace(el("ul", *rows()), frame_url="https://other.example/ref")
    assert closed_items(page(framed, holder="div")) == {}


@pytest.mark.parametrize("name", ["cookie-box", "consent_layer", "site-newsletter"])
def test_rows_of_a_consent_panel_are_not_items(name: str) -> None:
    panel = el("div", el("ul", *rows()), class_=name)
    assert closed_items(page(panel, holder="div")) == {}


def test_an_item_is_handed_over_by_its_place_in_the_page() -> None:
    before = Node("::before", text="*", rect=SEEN)
    comment = Node("#comment", text="rows")
    shadow = replace(el("div", words("Slot")), shadow_root=True)
    head = el("head", el("title", words("Rigging", shown=False), shown=False), shown=False)
    items = rows()
    items[1] = replace(items[1], children=(before, comment, *items[1].children))
    listed = replace(el("ul", *items), children=(shadow, words(" "), *items))
    doctype = Node("html")  # a capture lists <!DOCTYPE html> under this name
    tree = el("html", head, el("body", el("p"), listed))
    root = Node("#document", children=(doctype, tree), rect=SEEN)
    ((found, unplaced),) = places(root, closed_items(root).values())
    assert unplaced == []
    assert [place.holder for place in found] == [(0, 1, 1, n) for n in range(4)]
    assert {(place.name, place.block) for place in found} == {(0, 1)}
    assert [place.text for place in found] == ["raisemast", "lowermast", "trimsail", "dropanchor"]


def test_only_the_short_label_of_a_control_may_change() -> None:
    row = el("li", words("Trim sail"), el("p", words("Slack the sheet first.")), role="button")
    shown = shown_words(page(row, el("li", el("button", words("Expand all")))))
    assert shown == dict.fromkeys(["Trim", "sail", "Slack", "the", "sheet", "first"], 1)


def test_the_name_of_a_block_is_found_in_one_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Node] = []
    real = module._words

    def counted(node: Node, *, shown: bool) -> str:
        asked.append(node)
        return real(node, shown=shown)

    monkeypatch.setattr(module, "_words", counted)
    calls = []
    for size in (50, 100):
        asked.clear()
        pair = (el("i", el("b")), el("div", words(described("steer"), shown=False), shown=False))
        closed_items(page(*(pair * size), holder="div"))
        calls.append(len(asked))
    assert calls[1] <= 2 * calls[0] + 2


def test_a_menu_or_a_form_below_a_name_is_not_an_item() -> None:
    linked = el("a", words(described("steer"), shown=False), shown=False, href="/a")
    field = el("input", shown=False)
    for inner in (linked, field):
        items = [
            el(
                "li",
                el("div", words(name), class_="name"),
                el("div", inner, words(name, shown=False), shown=False),
            )
            for name in NAMES
        ]
        assert closed_items(page(*items)) == {}


def test_panels_tied_to_their_control_are_left_to_the_ordinary_reading() -> None:
    items = [
        el(
            "section",
            el(
                "h3",
                el("button", words(name), aria_expanded="false", aria_controls=f"p{n}"),
            ),
            el("div", words(described(name), shown=False), shown=False, id=f"p{n}"),
        )
        for n, name in enumerate(NAMES)
    ]
    assert closed_items(page(*items, holder="div")) == {}


def test_the_note_names_items_and_repeated_show_buttons() -> None:
    note = closed_note(page(*rows()))
    assert "4 items" in note
    assert "“raise mast”" in note
    assert "1 more" in note
    buttons = [el("section", el("button", words("+ Show"))) for _ in range(3)]
    assert "3 buttons “+ Show”" in closed_note(page(*buttons))
    assert closed_note(page(*buttons[:2])) == ""
    more = [el("section", el("button", words("Read more"))) for _ in range(3)]
    assert closed_note(page(*more)) == ""


def snapshot(root: Node) -> PageSnapshot:
    return PageSnapshot(
        url="https://site.example/ref",
        final_url="https://site.example/ref",
        root=root,
        viewport=(1280, 900),
        scroll_size=(1280, 900),
        title="Rigging",
        http_status=200,
        headers={},
    )


def read(
    monkeypatch: pytest.MonkeyPatch,
    again: PageSnapshot,
    *,
    counts: list[tuple[int, bool, bool]] | Exception,
    may_click: bool = True,
    seconds: float = 20,
    took: float = 0.1,
    root: Node | None = None,
) -> tuple[PageSnapshot, str, AsyncMock]:
    first = snapshot(root or page(*rows()))
    reader = Mock(reads_only=False, socket_opened=False)
    pressed = AsyncMock(side_effect=[counts])
    monkeypatch.setattr(open_items, "_opened", pressed)
    result, note = asyncio.run(
        open_items.read_closed_items(
            Mock(),
            reader,
            first,
            AsyncMock(return_value=again),
            time.monotonic() + seconds,
            took=took,
            may_click=may_click,
        )
    )
    assert reader.reads_only is pressed.called
    return result, note, pressed


def opened() -> PageSnapshot:
    lines = [el("li", words(f"{name}. {described(name)}")) for name in NAMES]
    return snapshot(page(*lines))


def test_the_page_is_read_as_it_stands_once_its_items_are_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    again = opened()
    assert read(monkeypatch, again, counts=[(4, False, False)])[:2] == (again, "")


def test_the_place_a_name_links_to_is_not_another_page(monkeypatch: pytest.MonkeyPatch) -> None:
    # The page put its address back; Playwright had not heard of it when the page was read.
    again = replace(opened(), final_url="https://site.example/ref#Hoist")
    result, note, _ = read(monkeypatch, again, counts=[(4, False, False)])
    assert (result, note) == (replace(again, final_url="https://site.example/ref"), "")


def test_items_the_time_did_not_reach_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    again = opened()
    for cut in (True, False):  # what a click does not open is not named
        result, note, _ = read(monkeypatch, again, counts=[(2, cut, False)])
        assert result == again
        assert ("4 items" in note) is cut


@pytest.mark.parametrize(
    ("may_click", "seconds", "took"), [(True, 0.8, 0.1), (True, 20, 6), (False, 20, 0.1)]
)
def test_nothing_is_clicked_without_time_or_in_a_signed_in_page(
    monkeypatch: pytest.MonkeyPatch, may_click: bool, seconds: float, took: float
) -> None:
    result, note, pressed = read(
        monkeypatch,
        opened(),
        counts=[(4, False, False)],
        may_click=may_click,
        seconds=seconds,
        took=took,
    )
    pressed.assert_not_called()
    assert closed_items(result.root)
    assert "4 items" in note
    # With more time a later read can open them, so this one is not kept as the whole page.
    assert note.startswith(INCOMPLETE) is may_click


def test_the_first_capture_stays_when_the_click_did_not_help(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    moved = replace(opened(), final_url="https://site.example/other")
    renamed = snapshot(page(*[el("li", words(described(name))) for name in NAMES[1:]]))
    emptied = snapshot(page(el("li", words("Loading"))))
    for again, counts, named in (
        (opened(), [(0, False, False)], False),  # no click shows it: nothing to name
        (moved, [(4, False, False)], True),
        (emptied, [(4, False, False)], True),
        (opened(), TimeoutError(), True),
        (renamed, [(4, False, False)], True),
    ):
        result, note, _ = read(monkeypatch, again, counts=counts)
        assert closed_items(result.root)
        assert ("4 items" in note) is named
        assert note.startswith(INCOMPLETE) is isinstance(counts, TimeoutError)


@pytest.mark.parametrize(
    ("seconds", "late", "unfinished"), [(3, True, True), (3, False, False), (20, True, False)]
)
def test_a_run_the_deadline_cut_short_is_not_the_whole_page(
    monkeypatch: pytest.MonkeyPatch, seconds: float, late: bool, unfinished: bool
) -> None:
    # Cut by the clicks, or after the full time one page gets, a later read would end the same.
    _, note, _ = read(monkeypatch, opened(), counts=[(2, True, late)], seconds=seconds)
    assert "4 items" in note
    assert note.startswith(INCOMPLETE) is unfinished


def test_items_in_a_shadow_root_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    shadow = replace(el("ul", *rows()), shadow_root=True)
    _, note, _ = read(
        monkeypatch, opened(), counts=[(0, False, False)], root=page(shadow, holder="div")
    )
    assert "4 items" in note
    assert note.startswith("closed_items_unread")
