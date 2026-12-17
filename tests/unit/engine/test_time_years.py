"""A time that shows no year gets the day its own attribute states, once."""

import pytest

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


def line(shown: str, value: str) -> str:
    return read(el("p", "Posted ", el("time", shown, datetime=value), " by the author."))


@pytest.mark.parametrize("shown", ["Nov 9", "3d", "2 hours ago", "9 Nov", "Yesterday", "11/9/26"])
def test_a_time_without_a_year_names_its_day(shown: str) -> None:
    assert f"Posted {shown} (2026-11-09) by the author." in line(shown, "2026-11-09T14:12:00Z")


@pytest.mark.parametrize(
    "value",
    ["2026-11-09", "2026-11-09T14:12:00Z", "2026-11-09 14:12", "2026-11-09T23:30:00-08:00"],
)
def test_the_day_is_the_attribute_exactly_as_written(value: str) -> None:
    assert "Nov 9 (2026-11-09)" in line("Nov 9", value)


def test_the_day_is_not_moved_to_another_time_zone() -> None:
    assert "Nov 9 (2026-11-10)" in line("Nov 9", "2026-11-10T01:00:00+09:00")


@pytest.mark.parametrize(
    "shown",
    ["Nov 9, 2026", "November 9, 2026", "2026-11-09", "9 Nov 2026", "2026年11月9日", "Nov 2026"],
)
def test_a_time_that_shows_its_year_stays_as_it_is(shown: str) -> None:
    text = line(shown, "2026-11-09T14:12:00Z")
    assert f"Posted {shown} by the author." in text
    assert "(2026" not in text


@pytest.mark.parametrize(
    ("shown", "value"),
    [
        ("3 min", "PT3M"),
        ("1:23:45", "PT1H23M45S"),
        ("14:12", "14:12"),
        ("14:12", "2026-11-09T14:12:00Z"),
        ("2:12 PM", "2026-11-09T14:12:00Z"),
        ("9", "2026-11-09"),
        ("Nov 9", "2026-11"),
        ("Nov 9", "2026"),
        ("Nov 9", "2026-02-30"),
        ("Nov 9", "yesterday"),
        ("Nov 9", ""),
    ],
)
def test_durations_clocks_and_invalid_values_get_nothing(shown: str, value: str) -> None:
    text = line(shown, value)
    assert f"Posted {shown} by the author." in text


def test_a_time_without_the_attribute_gets_nothing() -> None:
    text = read(el("p", "Posted ", el("time", "Nov 9"), " by the author."))
    assert "Posted Nov 9 by the author." in text


def test_an_element_made_of_several_parts_is_annotated_once() -> None:
    stamp = el("time", el("span", "Nov"), " ", el("span", "9"), datetime="2026-11-09")
    text = read(el("p", "Posted ", stamp, "."))
    assert text.count("(2026-11-09)") == 1
    assert "Posted Nov 9 (2026-11-09)." in text


def test_a_time_inside_another_time_is_annotated_once() -> None:
    inner = el("time", "Nov 9", datetime="2026-11-09")
    text = read(el("p", "Posted ", el("time", inner, datetime="2026-11-09"), "."))
    assert text.count("(2026-11-09)") == 1


def test_code_keeps_its_text() -> None:
    code = el("pre", el("code", "published = ", el("time", "Nov 9", datetime="2026-11-09")))
    text = read(code)
    assert "Nov 9" in text
    assert "(2026-11-09)" not in text
    assert "(2026-11-09)" not in read(
        el("p", el("code", el("time", "Nov 9", datetime="2026-11-09")))
    )


def test_a_hidden_time_stays_hidden() -> None:
    hidden = Node(
        "time",
        attrs={"datetime": "2026-11-09"},
        styles={"display": "none"},
        children=(Node("#text", text="Nov 9"),),
    )
    assert "2026-11-09" not in read(el("p", "Posted ", hidden, "."))


def test_other_elements_that_show_a_day_are_not_touched() -> None:
    text = read(el("p", "Posted ", el("span", "Nov 9", datetime="2026-11-09"), "."))
    assert "(2026-11-09)" not in text


def test_a_button_time_gets_its_day_too() -> None:
    button = el("button", el("time", "Nov 9", datetime="2026-11-09T14:12:00Z"), " Reply")
    assert "Nov 9 (2026-11-09)" in read(el("div", button))


def test_the_day_stands_before_the_whitespace_that_ends_the_text() -> None:
    stamp = el("time", "2 years ago   ", datetime="2024-05-28")
    assert read(el("p", "by Alice ", stamp, "about rain")).endswith(
        "by Alice 2 years ago (2024-05-28) about rain"
    )
    assert read(el("p", "by Alice ", stamp)).endswith("by Alice 2 years ago (2024-05-28)")


def test_a_year_jammed_against_a_clock_is_still_a_year() -> None:
    assert "(2023-10-17)" not in line("October 17, 20236:01 PM ET", "2023-10-17T18:01:00Z")
    assert "(2022-11-11)" not in line("November 9, 202211:01 AM ET", "2022-11-11T11:01:00Z")


def test_a_longer_digit_run_is_not_a_year() -> None:
    assert "(2026-11-09)" in line("order 123456", "2026-11-09")
