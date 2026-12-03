"""Navigation around a titled text, with the same controls used as content."""

from dataclasses import replace

import pytest

from hearth.answers.passages.select import select
from hearth.engine.snapshot.model import Node
from tests.unit.engine.test_article_chrome import read
from tests.unit.engine.test_story_lists import SENTENCE, n

TITLE = "Crossings and rights of way"
HEADING = n("h1", TITLE)
PARA = n("p", SENTENCE)


def link(label: str, href: str, **attrs: str) -> Node:
    return n("a", label, href=href, **attrs)


MENU = n("div", "", link("Home", "/"), link("Visit", "/visit"), link("About", "/about"))
LOGO = n("div", "", n("h2", "", link("County", "/")), link("Other language", "/de", hreflang="de"))
FORM = n("form", "", n("h2", "Filter records"), n("label", "Year:"), n("input"), action="/search")


def test_site_links_and_empty_search_before_the_documents_own_title() -> None:
    nodes = (LOGO, MENU, FORM, HEADING, PARA)
    main = read(*nodes, title=TITLE)
    assert main.startswith("# " + TITLE) and SENTENCE in main
    for label in ("County", "Other language", "Visit", "Filter records", "Year:"):
        assert label not in main and label in read(*nodes, title=TITLE, mode="full")


def test_a_prefilled_filter_is_not_an_empty_search_form() -> None:
    form = n("form", "", n("label", "District:"), n("input", value="Western"), role="search")
    assert "District:" in read(form, HEADING, PARA, title=TITLE)


@pytest.mark.parametrize("title", ["Contact us", "Search records"])
def test_form_is_the_page(title: str) -> None:
    body = read(n("h1", title), PARA, FORM, title=title)
    assert "Filter records" in body and "Year:" in body


@pytest.mark.parametrize("title", ["Download list", "Site map", "Directory", "Table of contents"])
def test_link_lists_are_the_page(title: str) -> None:
    assert "Visit" in read(n("h1", title), MENU, title=title)


def test_short_document_links_follow_text_and_keep_one_copy_without_help_icons() -> None:
    help_link = n("a", "", n("img", alt="Help about notes", src="/icon"), href="#help")
    tabs = n(
        "ul",
        "",
        n("li", "", link("Chapters", "/chapters")),
        n("li", "", link("Notes", "/notes"), help_link),
    )
    pager = n(
        "ul",
        "",
        n("li", "", link("Previous", "/p", rel="prev")),
        n("li", "", link("Next", "/n", rel="next")),
    )
    subject = n(
        "section",
        "",
        n("h3", "Right of passage"),
        n("p", "8.—(1) " + SENTENCE),
        n("p", "(2) Details of the crossing."),
        n("p", "(3) Adjacent land."),
    )
    status = n("div", "", n("h2", "Revision history"), n("p", "Last revised in June.", help_link))
    nodes = (HEADING, tabs, pager, status, subject, replace(pager))
    main = read(*nodes, title=TITLE)
    assert main.startswith("# " + TITLE + "\n\n### Right of passage")
    assert main.index("Adjacent land") < main.index("[Chapters]") and main.count("[Previous]") == 1
    assert "Last revised in June" in main and "Help about notes" not in main
    full = read(*nodes, title=TITLE, mode="full")
    assert "Help about notes" in full and full.count("[Previous]") == 2


def test_long_document_tab_bar_is_omitted_but_an_article_list_of_resources_stays() -> None:
    tabs = n(
        "ul", "", *(n("li", "", link(f"View {i}", f"/view/{i}")) for i in range(12)), role="tablist"
    )
    nodes = (HEADING, tabs, PARA, n("h2", "Further reading"), MENU)
    main = read(*nodes, title=TITLE)
    assert "View 11" not in main and "Visit" in main
    assert "View 11" in read(*nodes, title=TITLE, mode="full")


@pytest.mark.parametrize("heading", ["Pied de page de la rubrique", "Follow us on social media"])
def test_trailing_footer_links_and_in_article_social_citations(heading: str) -> None:
    source = n("p", "The council published its decision in ", link("this social post", "/source"))
    refs = n("div", "", n("h3", "Further reading"), link("Crossing map", "/map"))
    tail = n(
        "div",
        "",
        n("h2", heading),
        link("Follow our updates", "/profile"),
        link("Subscribe to our newsletter", "/subscribe"),
    )
    nodes = (HEADING, PARA, source, refs, tail)
    main = read(*nodes, title=TITLE)
    assert "social post" in main and "Crossing map" in main
    assert heading not in main and "Follow our updates" not in main
    assert heading in read(*nodes, title=TITLE, mode="full")


def test_trailing_feed_links_without_a_footer_heading() -> None:
    tail = n(
        "ul",
        "",
        n("li", "", link("RSS feed", "/rss", type="application/rss+xml")),
        n("li", "", link("Subscribe to our newsletter", "/letters")),
    )
    assert "RSS feed" not in read(HEADING, n("article", "", PARA), tail, title=TITLE)
    assert "RSS feed" in read(n("h1", "Our feeds"), tail, title="Our feeds")


def test_tabs_for_examples_in_the_reading_stay_with_their_panels() -> None:
    tabs = n(
        "ul",
        "",
        n("li", "", link("Version one", "#one")),
        n("li", "", link("Version two", "#two")),
        role="tablist",
    )
    main = read(
        HEADING, PARA, tabs, n("div", "Examples for each version.", role="tabpanel"), title=TITLE
    )
    assert main.index("Version one") < main.index("Examples for each version.")
    assert "Document navigation" not in main


def test_a_directory_with_an_introduction_and_a_social_research_bibliography() -> None:
    tail = n(
        "div",
        "",
        n("h2", "Social media research"),
        link("First study", "/one"),
        link("Second study", "/two"),
    )
    assert "First study" in read(HEADING, PARA, tail, title=TITLE)
    feeds = n(
        "ul",
        "",
        n("li", "", link("RSS feed", "/rss")),
        n("li", "", link("Subscribe to our newsletter", "/letters")),
    )
    assert "RSS feed" in read(
        n("h1", "Directory of feeds"), PARA, feeds, title="Directory of feeds"
    )


def test_an_external_search_after_the_title_and_a_search_example_in_the_article() -> None:
    article = n("article", "", PARA, FORM, n("p", "End of the worked example."))
    result = read(n("main", "", HEADING, FORM, article), title=TITLE)
    assert result.count("Year:") == 1 and result.index(SENTENCE) < result.index("Year:")


def test_document_tabs_above_title_keep_short_text_links_and_strip_embedded_icons() -> None:
    tab = n("a", "Conditions", n("img", alt="Helper diagram", src="/hint"), href="/conditions")
    tabs = n("div", "", tab, link("Clauses", "/clauses"), role="tablist")
    result = read(tabs, HEADING, PARA, title=TITLE)
    assert result.startswith("# " + TITLE)
    assert result.index("[Conditions]") > result.index(SENTENCE)
    assert "Helper diagram" not in result


def test_a_document_list_inside_an_example_stays_in_place() -> None:
    help_link = n("a", "", n("img", alt="Help", src="/help.png"), href="#help")
    group = n("ul", "", n("li", "", link("Footnote", "#footnote"), help_link))
    main = read(HEADING, PARA, group, n("p", "End of the example."), title=TITLE)
    assert main.index("Footnote") < main.index("End of the example.")


def test_a_linked_title_and_a_form_with_its_own_title_survive() -> None:
    masthead = n("div", "", link("Home", "/"), n("h1", "", link(TITLE, "/reading")))
    assert TITLE in read(masthead, PARA, title=TITLE)
    form = n(
        "form", "", n("h1", "Search records"), n("label", "Subject:"), n("input"), action="/search"
    )
    answer = read(form, PARA, title="Search records")
    assert "Search records" in answer and "Subject:" in answer


def test_reference_and_download_collections_with_navigation_like_labels_stay_whole() -> None:
    court = n(
        "section",
        "",
        n("h2", "Social media"),
        link("First ruling", "/case/1"),
        link("Second ruling", "/case/2"),
    )
    assert "First ruling" in read(HEADING, PARA, court, title=TITLE)
    feeds = n("ul", "", *(n("li", "", link(f"RSS feed {i}", f"/feed/{i}")) for i in range(3)))
    assert "RSS feed 2" in read(
        n("h1", "Publications"),
        PARA,
        n("p", "Another introduction. " + SENTENCE),
        feeds,
        title="Publications",
    )
    hint = n("a", "", n("img", alt="Help", src="/icon"), href="#help")
    files = n(
        "ul",
        "",
        *(
            n("li", "", link(f"Download {i}", f"/file/{i}.pdf", download=""), hint)
            for i in range(9)
        ),
    )
    assert "Download 8" in read(HEADING, files, PARA, title=TITLE)


def test_an_embedded_pager_keeps_its_own_base_url() -> None:
    frame = Node(
        "div",
        frame_url="https://frame.example/book/",
        children=(n("ul", "", n("li", "", link("Next", "two", rel="next"))),),
    )
    main = read(HEADING, frame, PARA, title=TITLE)
    assert "[Next](https://frame.example/book/two)" in main


def test_a_numbered_example_stays_after_its_warning() -> None:
    pager = n("ul", "", n("li", "", link("Next", "/next", rel="next")))
    warning = n("p", "These withdrawn requirements are quoted here only as an example.")
    quote = n(
        "section",
        "",
        n("h2", "Historic rule"),
        n("p", "2.—(1) " + SENTENCE),
        n("p", "(2) Closed on Sundays."),
    )
    main = read(HEADING, pager, warning, quote, title=TITLE)
    assert main.index("withdrawn") < main.index("Historic rule")


@pytest.mark.parametrize("heading", ["Fußzeile", "Pie de página", "フッター", "页脚"])
def test_announced_footer_after_an_article_can_include_unlinked_text(heading: str) -> None:
    footer = n("div", "", n("h2", heading), n("p", "Office hours and publisher information."))
    main = read(n("main", "", HEADING, n("article", "", PARA), footer), title=TITLE)
    assert "Office hours and publisher information" not in main and SENTENCE in main


def test_repeated_pager_still_ends_a_provision_before_the_downloads() -> None:
    pager = n("ul", "", n("li", "", link("Previous", "/4")), n("li", "", link("Next", "/6")))
    body = read(
        HEADING,
        pager,
        n("h3", "Section 5 Notice"),
        n("p", "(1) " + SENTENCE),
        replace(pager),
        n("div", "", link("Download file", "/copy.pdf")),
        title=TITLE,
    )
    assert "Download file" in body and "Download file" not in select(body, "Section 5", 30000).text


def test_long_unmarked_document_bar_and_unchecked_filter_values() -> None:
    def view(i: int) -> Node:
        icon = n("a", "", n("img", alt="Help about this view", src="/icon"), href=f"#hint-{i}")
        return n("li", "", link(f"Edition {i}", f"/editions/{i}"), icon)

    tabs = n("ul", "", *(view(i) for i in range(9)))
    pager = n("ul", "", n("li", "", link("Next", "/next", rel="next")))
    form = n(
        "form",
        "",
        n("label", "Current only"),
        n("input", type="checkbox", value="yes"),
        action="/filter",
    )
    main = read(form, HEADING, tabs, pager, PARA, title=TITLE)
    assert "Current only" not in main and "Edition 8" not in main and "Help about" not in main
    assert "[Next]" in main


def test_a_specific_selected_option_is_a_value_even_when_it_is_first() -> None:
    form = n(
        "form",
        "",
        n("label", "Region:"),
        n(
            "select",
            "",
            n("option", "East", value="east", selected=""),
            n("option", "West", value="west"),
        ),
        action="/filter",
    )
    assert "Region:" in read(form, HEADING, PARA, title=TITLE)
