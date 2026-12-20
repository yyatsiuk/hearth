"""Paid link blocks after a story: dropped when each link carries the page's own address."""

from urllib.parse import quote

import pytest

from hearth.engine.snapshot.page import Node
from tests.unit.engine.test_story_lists import URL, article, n, read

TITLE = "Bridge decision postponed again"


def paid(i: int, address: str, **attrs: str) -> Node:
    return n(
        "a",
        f"Ten timetable tricks that railways hide, number {i}",
        href=f"https://clicks.example.net/go?id={i}&ref={address}",
        **attrs,
    )


def paid_block(address: str, *, heading: str = "Partner news") -> Node:
    return n(
        "div",
        "",
        n("div", "", n("span", heading)),
        n("div", "", *(n("div", "", paid(i, address)) for i in range(4))),
        id="widget-1",
    )


ENCODED = quote(URL, safe="")


@pytest.mark.parametrize(
    "address", [ENCODED, quote(ENCODED, safe=""), URL], ids=["encoded", "twice", "plain"]
)
def test_links_that_carry_the_page_address_are_dropped_with_their_heading(address: str) -> None:
    output = read(article(), paid_block(address))
    assert output.count("harbour bridge") == 3
    assert "Partner news" not in output and "timetable tricks" not in output


def test_links_marked_sponsored_are_dropped_with_the_networks_own_logo_link() -> None:
    # The logo beside the heading has no text and no page address; it is marked like the rest.
    logo = n("a", "", href="https://network.example.net/", rel="sponsored nofollow")
    links = [
        n(
            "a",
            f"Ten timetable tricks that railways hide, number {i}",
            href=f"https://clicks.example.net/go?id={i}",
            rel="sponsored nofollow",
        )
        for i in range(3)
    ]
    output = read(article(), n("div", "", n("span", "Around the web"), logo, *links))
    assert "Around the web" not in output and "timetable tricks" not in output


def test_the_story_and_its_own_links_stay_beside_the_dropped_block() -> None:
    related = n(
        "ul",
        "",
        *(n("li", "", n("a", f"Earlier report number {i}", href=f"/news/{i}")) for i in range(3)),
    )
    output = read(article(n("p", "Read also:"), related), paid_block(ENCODED))
    assert output.count("Earlier report number") == 3
    assert "timetable tricks" not in output


def test_links_to_other_sites_without_the_page_address_stay() -> None:
    # Further reading: editorial links to other sites say nothing of this page.
    links = [
        n(
            "a",
            f"Survey report from the harbour authority, part {i}",
            href=f"https://other.example.org/{i}",
        )
        for i in range(4)
    ]
    output = read(article(), n("div", "", n("span", "Sources"), *links))
    assert output.count("Survey report from the harbour authority") == 4 and "Sources" in output


def test_paid_links_with_prose_beside_them_stay() -> None:
    block = n(
        "div",
        "",
        n(
            "p",
            "The council explained in a long statement why it had postponed the decision again.",
        ),
        *(paid(i, ENCODED) for i in range(3)),
    )
    output = read(article(), block)
    assert "timetable tricks" in output


def test_a_block_where_only_some_links_carry_the_address_stays() -> None:
    # Two paid links and two editorial ones: nothing says the whole block is paid for.
    editorial = [
        n(
            "a",
            f"Survey report from the harbour authority, part {i}",
            href=f"https://other.example.org/{i}",
        )
        for i in range(2)
    ]
    output = read(article(), n("div", "", paid(1, ENCODED), paid(2, ENCODED), *editorial))
    assert output.count("timetable tricks") == 2 and output.count("Survey report") == 2


def test_links_inside_the_story_that_carry_its_address_stay() -> None:
    # Links set inside a sentence of the author's own are part of the text, not a paid block.
    sentence = (
        "Readers who follow the harbour news may also want to pass this report on to friends:"
    )
    story = article(n("p", sentence, paid(1, ENCODED), paid(2, ENCODED), paid(3, ENCODED)))
    assert read(story).count("timetable tricks") == 3


def test_links_to_the_same_site_that_carry_the_page_address_stay() -> None:
    links = [n("a", f"Printable version {i}", href=f"/print?i={i}&u={ENCODED}") for i in range(3)]
    assert read(article(), n("div", "", *links)).count("Printable version") == 3


def test_a_page_with_no_story_before_the_links_keeps_them() -> None:
    # Sign-in buttons carry the page address too (`next=`); nothing here follows a story.
    buttons = [
        n(
            "a",
            f"Sign in with provider {i}",
            href=f"https://login{i}.example.net/start?next={ENCODED}",
        )
        for i in range(3)
    ]
    output = read(n("h1", "Account"), n("div", "", *buttons))
    assert output.count("Sign in with provider") == 3
