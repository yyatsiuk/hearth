"""Menus and small boxes a site puts inside its main content: what is dropped, and what stays."""

import sys

import pytest

from hearth.engine.snapshot.page import Node, Rect
from tests.unit.engine.test_story_lists import SENTENCE, n, read


def page(*nodes: Node) -> str:
    return read(n("main", "", *nodes), meta=None)


def menu(**attrs: str) -> Node:
    links = [n("li", "", n("a", f"Section {name}", href=f"/{name}")) for name in "abcdef"]
    return n("ul", "", *links, **attrs)


def test_a_menu_inside_the_main_text_is_dropped_when_it_is_mostly_links() -> None:
    aside = n("div", "", menu(**{"class": "site-menu"}))
    output = page(n("p", SENTENCE), aside, n("p", SENTENCE + " Again."))
    assert "Section a" not in output and output.count("harbour bridge") == 2


def test_a_menu_beside_running_text_is_the_authors_example() -> None:
    output = page(n("p", SENTENCE), menu(**{"class": "site-menu"}))
    assert "Section a" in output


def test_a_list_of_links_the_author_wrote_stays() -> None:
    assert "Section a" in page(n("p", SENTENCE), menu(**{"class": "sources"}))


def test_tabs_that_switch_panels_are_not_navigation() -> None:
    tabs = n("ul", "", *(n("li", "", n("a", f"Tab {i}", href=f"#tab{i}")) for i in range(4)))
    tabs = Node(tag="ul", attrs={"class": "nav nav-tabs"}, rect=tabs.rect, children=tabs.children)
    assert "Tab 1" in page(n("p", SENTENCE), tabs)


def test_a_menu_that_holds_a_heading_and_text_is_a_page_of_its_own() -> None:
    panel = n("div", "", n("h2", "Plans"), n("p", SENTENCE), menu(), **{"class": "menu-panel"})
    assert "Plans" in page(panel) and "Section a" in page(panel)


def test_a_small_box_the_site_names_as_its_own_goes() -> None:
    signature = n("div", "-- Mia, building boats since 2009.", **{"class": "post-signature"})
    share = n("div", "Share this with friends", **{"class": "share-row"})
    output = page(n("p", SENTENCE), signature, share)
    assert "building boats" not in output and "with friends" not in output
    assert "harbour bridge" in output


def test_the_name_of_a_function_is_not_the_signature_of_a_message() -> None:
    # Sphinx splits a definition into boxes named sig-*; Javadoc and TypeDoc name the whole of it.
    parts = (
        n("span", "harbour.", **{"class": "sig-prename descclassname"}),
        n("span", "open_bridge", **{"class": "sig-name descname"}),
        n("span", "(", **{"class": "sig-paren"}),
        n("em", "height", **{"class": "sig-param"}),
        n("span", ")", **{"class": "sig-paren"}),
        n("span", " -> Crossing", **{"class": "sig-return"}),
    )
    term = n("dt", "", *parts, **{"class": "sig sig-object py", "id": "harbour.open_bridge"})
    output = page(n("p", SENTENCE), n("dl", "", term, n("dd", "", n("p", SENTENCE + " Again."))))
    assert "harbour.open_bridge(" in output and ") -> Crossing" in output
    for name in ("member-signature", "tsd-signature", "func_signature", "signature"):
        # The id is the function's own name, whatever word that is.
        for ident in ("closeBridge", "post", "message"):
            box = n("div", "void closeBridge(int height)", **{"class": name, "id": ident})
            assert "void closeBridge(int height)" in page(n("p", SENTENCE), box), (name, ident)


def test_the_signature_of_a_message_goes_however_its_name_is_written() -> None:
    for name in ("post-signature owner", "messageSignature", "forum_signature", "mail-signature"):
        box = n("div", "-- Mia, building boats since 2009.", **{"class": name})
        assert "building boats" not in page(n("p", SENTENCE), box), name


def test_a_large_container_with_the_same_name_is_the_page() -> None:
    text = [n("p", f"{SENTENCE} ({i})") for i in range(12)]
    assert page(n("div", "", *text, **{"class": "footer-wrap"})).count("harbour bridge") == 12


def test_a_cart_box_is_left_to_the_page() -> None:
    assert "Buy now" in page(n("p", SENTENCE), n("div", "Buy now", **{"class": "cart-actions"}))


def test_a_popular_or_recommended_list_stays() -> None:
    # A school's popular courses or a manual's similar functions are what the page offers.
    for name in ("popular", "recommended", "similar"):
        links = (n("li", "", n("a", f"pump.{f}()", href=f"/{f}")) for f in ("start", "stop"))
        box = n("div", "", n("h2", "See also"), n("ul", "", *links), **{"class": name})
        assert "pump.stop()" in page(n("p", SENTENCE), box)


def test_a_restaurants_menu_is_not_the_sites_menu() -> None:
    names = ("Margherita", "Marinara", "Diavola", "Capricciosa")
    dishes = [
        n("li", "", n("a", name, href=f"/dish/{i}"), n("span", f" $ {9 + i}"))
        for i, name in enumerate(names)
    ]
    about = n("div", "", n("p", SENTENCE), n("p", SENTENCE + " Again."))
    output = page(about, n("section", "", n("ul", "", *dishes), **{"class": "menu-list"}))
    assert all(name in output for name in names)


def test_an_index_page_whose_links_are_named_a_menu_keeps_them() -> None:
    links = [n("li", "", n("a", f"Topic number {i}", href=f"/topic/{i}")) for i in range(12)]
    index = n("div", "", n("ul", "", *links, **{"class": "nav-list"}))
    output = page(n("h1", "Topics"), n("p", "Choose a topic."), index)
    assert "Topic number 11" in output


def entry(text: str, *children: Node, **attrs: str) -> Node:
    """One entry of a reference in a section of its own, between two paragraphs of the page."""
    return n("section", "", n("div", text, *children, **attrs))


BOXES = ["follow", "share", "sharing", "subscribe", "newsletter", "social", "footer", "copyright"]


@pytest.mark.parametrize("name", BOXES)
def test_a_method_keeps_its_signature_whatever_its_name_is(name: str) -> None:
    by_id = n("div", f"{name}(depth) opens", id=f"basin-{name}")
    by_class = n("div", f"{name}(gate) closes", **{"class": f"member {name}"})
    labelled = n("div", f"{name}(lock) waits", **{"aria-label": f"{name} method"})
    output = page(n("p", SENTENCE), by_id, by_class, labelled)
    assert "opens" in output and "closes" in output and "waits" in output


@pytest.mark.parametrize(
    ("text", "attrs"),
    [
        ("Share this with friends", {"id": "share"}),
        ("Share this with friends", {"id": "share-buttons"}),
        ("Tell your friends now", {"aria-label": "Share this article"}),
        ("Get our weekly letter in your inbox", {"id": "newsletter"}),
        ("Subscribe to get updates", {"id": "subscribe"}),
        ("Acme Harbour Ltd, all rights reserved", {"id": "footer"}),
        ("Share this with friends", {"class": "Share"}),
        ("share: by mail or print", {"class": "share"}),
        ("Terms at acme.example/copyright apply", {"class": "copyright"}),
        ("copyright(c) Acme Harbour", {"class": "copyright"}),
        ("follow(12)", {"class": "follow"}),
    ],
)
def test_a_single_box_of_the_site_goes_by_its_class_id_or_label(
    text: str, attrs: dict[str, str]
) -> None:
    output = page(n("p", SENTENCE), n("div", text, **attrs), n("p", SENTENCE + " Again."))
    assert text not in output and output.count("harbour bridge") == 2


def test_boxes_whose_ids_share_a_front_are_the_sites_even_when_linked() -> None:
    names = ("page-header", "page-content", "page-footer", "tab-specs", "tab-reviews", "tab-share")
    parts = [n("div", f"Part {x}", **{"id": x, "class": "wrap"}) for x in names]
    links = [n("a", "Skip to content", href="#page-content"), n("a", "Specs", href="#tab-specs")]
    output = page(n("p", SENTENCE), n("p", "", *links), *parts)
    assert "Part page-content" in output and "Part tab-specs" in output
    assert "Part page-footer" not in output and "Part tab-share" not in output


def test_the_work_grows_with_the_number_of_boxes_not_with_its_square() -> None:
    def calls(rows: int) -> int:
        items = [
            n("li", f"Share reply {i}", **{"id": f"row-{i}-share", "class": "share"})
            for i in range(rows)
        ]
        root, count = n("main", "", n("p", SENTENCE * 3), n("ul", "", *items)), 0

        def profile(_frame: object, event: str, _arg: object) -> None:
            nonlocal count
            count += event == "call"

        before = sys.getprofile()
        sys.setprofile(profile)
        try:
            assert "Share reply" not in read(root, meta=None)
        finally:
            sys.setprofile(before)
        return count

    assert calls(8000) <= calls(4000) * 2 * 1.3


def test_a_method_called_menu_keeps_its_signature_with_linked_types() -> None:
    types = [n("a", name, href=f"/type/{name}") for name in ("Tide", "Gate")]
    signature = entry("menu(", *types, n("span", ")"), id="basin-menu")
    others = entry("", *types, **{"class": "site-menu"})
    output = page(n("p", SENTENCE), signature, n("p", SENTENCE + " Again."), others)
    assert "menu(" in output and output.count("[Tide]") == 1


def narrow(tag: str, text: str, **attrs: str) -> Node:
    box = Rect(20, 300, 200, 200)
    return Node(tag=tag, attrs=attrs, rect=box, children=(Node(tag="#text", text=text, rect=box),))


@pytest.mark.parametrize("name", ["share", "related", "sidebar", "promo", "set_cookie", "consent"])
def test_a_narrow_entry_is_no_chrome_because_of_its_name(name: str) -> None:
    method = narrow("div", f"{name}(depth)", id=f"basin-{name}")
    chrome = narrow("div", "All of it in one place", id=f"basin-{name}")
    output = page(n("p", SENTENCE), method, chrome).replace("\\", "")
    assert f"{name}(depth)" in output
    assert "All of it" not in output


def test_a_consent_panel_that_uses_the_word_is_still_chrome() -> None:
    panel = narrow("div", "We ask your consent for every cookie here", id="cookie-consent")
    assert "We ask" not in page(n("p", SENTENCE), panel)


def test_a_method_called_nav_outside_the_story_keeps_its_signature() -> None:
    title = "Basin guide for builders"
    types = [n("a", x, href=f"/type/{x}") for x in ("Tide", "Gate", "Basin", "Lock")]
    story = n("div", "", n("h1", title), n("p", SENTENCE))
    members = [entry("nav(", *types, n("span", ")"), id="basin-nav"), entry("tide() waits")]
    meta = {"property": "og:title", "content": title}
    output = read(story, n("div", "", *members), meta=meta)
    assert "nav(" in output and "Lock" in output


def test_prose_beside_code_stays_and_controls_of_any_length_go() -> None:
    code = n("pre", "basin.open(depth)")
    prose = n("div", "", n("p", SENTENCE), **{"class": "body-copy"})
    method = n("p", "copy(depth)", **{"class": "member copy"})
    labels = ("Copy", "Copy code to clipboard", "Code copied to clipboard", "Ask about it")
    controls = [
        n("div", "", *(n("span", x) for x in labels), **{"class": name})
        for name in ("copy-button", "copy-btn", "code-toolbar-header", "toolbar", "copy-tooltip")
    ]
    short = n("div", "Copied to clipboard", **{"class": "copy"})
    output = page(n("section", "", prose, method, *controls, short, code))
    assert "harbour bridge" in output and "copy(depth)" in output
    assert "clipboard" not in output and "Ask about" not in output
