"""Menus and small boxes a site puts inside its main content: what is dropped, and what stays."""

from hearth.engine.snapshot.page import Node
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
