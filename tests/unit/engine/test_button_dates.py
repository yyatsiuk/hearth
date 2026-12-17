"""A date written inside a button is the post's content; the button's controls are not."""

from datetime import UTC, datetime

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions
from hearth.raw_resource import RawResource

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


def hidden(node: Node) -> Node:
    return Node(
        node.tag,
        attrs=node.attrs,
        rect=None,
        children=node.children,
        styles={"display": "none"},
    )


def stamp(text: str, value: str = "2026-11-09T14:12:00Z") -> Node:
    return el("time", text, datetime=value)


def read(*extra: Node) -> str:
    post = el("article", el("p", BODY), *extra)
    snapshot = PageSnapshot(URL, URL, el("body", el("main", post)), 200)
    return from_snapshot(snapshot, ScrapeOptions()).markdown


def test_time_inside_a_button_is_kept_without_the_buttons_other_words() -> None:
    footer = el("button", stamp("Nov 9"), " Follow", **{"class": "post-meta"})
    text = read(el("div", footer))
    assert "Nov 9" in text
    assert "Follow" not in text


def test_every_visible_time_of_one_button_is_kept() -> None:
    button = el("button", stamp("Nov 9"), " edited ", stamp("Nov 10", "2026-11-10"))
    text = read(el("div", button))
    assert "Nov 9" in text
    assert "Nov 10" in text
    assert "edited" not in text


def test_a_button_whose_whole_text_is_one_date_is_kept() -> None:
    assert "November 9, 2026" in read(el("div", el("button", "November 9, 2026")))
    assert "2026-11-09" in read(el("div", el("button", "2026-11-09")))


@pytest.mark.parametrize(
    "label",
    ["Follow", "Nov 9", "Reply Nov 9, 2026", "Nov 9, 2026 Nov 10, 2026", "Pick a date"],
)
def test_other_buttons_stay_out(label: str) -> None:
    assert label not in read(el("div", el("button", label)))


def test_a_hidden_time_in_a_button_stays_out() -> None:
    button = el("button", hidden(stamp("Nov 9")), " Follow")
    text = read(el("div", button))
    assert "Nov 9" not in text


def test_a_hidden_button_stays_out() -> None:
    assert "Nov 9" not in read(el("div", hidden(el("button", stamp("Nov 9")))))


@pytest.mark.parametrize(
    "picker",
    [
        {"role": "grid"},
        {"role": "dialog", "class": "date-picker"},
        {"class": "calendar-widget"},
        {"role": "radiogroup"},
        {"role": "tablist"},
    ],
)
def test_a_date_picker_or_calendar_keeps_its_buttons_out(picker: dict[str, str]) -> None:
    days = el(
        "div",
        el("button", stamp("Nov 9")),
        el("button", "November 10, 2026"),
        **picker,
    )
    text = read(days)
    assert "Nov 9" not in text
    assert "November 10, 2026" not in text


@pytest.mark.parametrize(
    "attrs",
    [{"disabled": ""}, {"aria-pressed": "true"}, {"aria-selected": "true"}, {"role": "option"}],
)
def test_a_selectable_or_disabled_date_button_is_a_control(attrs: dict[str, str]) -> None:
    assert "Nov 9" not in read(el("div", el("button", stamp("Nov 9"), **attrs)))


def test_a_day_number_alone_is_not_a_date() -> None:
    assert "| 9 |" not in read(el("div", el("button", stamp("9", "2026-11-09"))))
    assert "9" not in read(el("div", el("button", stamp("9", "2026-11-09")))).replace(BODY, "")


def test_a_button_in_code_stays_out() -> None:
    code = el("pre", el("button", stamp("Nov 9")))
    assert "Nov 9" not in read(code)


def test_a_plain_http_read_keeps_the_button_time() -> None:
    html = (
        "<title>Post</title><main><article><p>" + BODY + "</p>"
        '<a href="/@writer/1"><button class="meta"><time datetime="2026-11-09T14:12:00Z">'
        "Nov 9</time> Reply</button></a>"
        '<div role="grid"><button><time datetime="2026-11-12">Nov 12</time></button></div>'
        "</article></main>"
    )
    raw = RawResource(URL, URL, 200, {}, html.encode(), datetime(2026, 11, 10, tzinfo=UTC))
    text = from_snapshot(layout_free_snapshot(raw), ScrapeOptions()).markdown
    assert "Nov 9" in text
    assert "Reply" not in text
    assert "Nov 12" not in text


def test_a_table_cell_button_keeps_what_it_always_kept() -> None:
    cell = el("td", el("button", "Nov 9"))
    text = read(el("table", el("tbody", el("tr", el("td", "Opens"), cell))))
    assert "Nov 9" in text
