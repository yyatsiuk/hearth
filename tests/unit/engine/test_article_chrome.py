import pytest

from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import Mode, ScrapeOptions
from tests.unit.engine.test_story_lists import SENTENCE, URL, n

TITLE = "How the harbour bridge was built"
BODY = n("section", "", n("h1", TITLE), n("p", SENTENCE))
MENU = n(
    "div",
    "",
    *(n("a", f"Department {i}", href=f"/departments/{i}") for i in range(8)),
    **{"class": "navbar"},
)
FOOTER = n(
    "div", "© Our newspaper. Customer service is available weekdays.", **{"class": "footer-wrap"}
)


def read(*blocks: Node, title: str = TITLE, mode: Mode = "main") -> str:
    head = n("head", "", n("meta", "", property="og:title", content=title))
    snap = PageSnapshot(URL, URL, n("html", "", head, n("body", "", *blocks)), title=title)
    return to_markdown(distill(snap, mode).tree, ScrapeOptions())


def test_site_navigation_and_customer_service_outside_matched_story() -> None:
    result = read(MENU, BODY, FOOTER)
    assert TITLE in result and SENTENCE in result
    assert "Customer service" not in result and "Department 3" not in result
    assert "Customer service" in read(MENU, BODY, FOOTER, mode="full")


def test_discussion_and_references_in_page_furniture_survive() -> None:
    references = n(
        "section", "", n("a", "Research appendix", href="/papers"), role="doc-bibliography"
    )
    comment = n("div", "The span was reinforced afterward.", **{"class": "comment-list"})
    result = read(BODY, n("div", "© Publisher", references, comment, **{"class": "footer"}))
    assert "Research appendix" in result and "span was reinforced" in result


def test_ambiguous_headline_or_unrelated_page_title_keeps_broader_read() -> None:
    # A box named "footer" goes whatever the story is (page_controls.py), so this one is not.
    credits = n("div", "© Our newspaper. Customer service is available weekdays.")
    assert "Customer service" in read(BODY, n("h2", TITLE), credits)
    assert "Customer service" in read(BODY, credits, title="City news directory")


@pytest.mark.parametrize("heading", ["h1", "p"])
def test_bare_prose_and_an_article_with_an_example_menu(heading: str) -> None:
    article = n("div", "", n(heading, TITLE), n("div", SENTENCE), MENU)
    result = read(article, FOOTER)
    assert "Department 3" in result and "Customer service" not in result


def test_technical_widgets_and_disclosure_in_article_footer_survive() -> None:
    warnings = [
        n("div", f"Back up recovery key {i}.", **{"class": f"widget_warning{i}"}) for i in range(2)
    ]
    disclosure = n(
        "div",
        "",
        n("p", "The contractor funded this study."),
        n("p", "© 2026 Example"),
        **{"class": "article-footer"},
    )
    result = read(BODY, *warnings, disclosure)
    assert "Back up recovery key 0" in result and "Back up recovery key 1" in result
    assert "The contractor funded this study" in result


def test_a_selected_main_that_is_the_story_keeps_its_examples() -> None:
    result = read(n("main", "", n("h1", TITLE), n("p", SENTENCE), MENU))
    assert "Department 3" in result


def test_repeated_dialogs_remove_account_ui_and_keep_a_readable_dialog() -> None:
    account = n(
        "div", "Register a local account here.", **{"class": "modal-window window-register"}
    )
    notes = n(
        "div", "The recovery procedure is printed here.", **{"class": "modal-window instructions"}
    )
    assert "Register a local account" in read(BODY, account)
    result = read(BODY, account, notes)
    assert "Register a local account" not in result and "recovery procedure" in result


def test_menu_outside_article_can_be_a_list_of_archive_filters() -> None:
    archive = n(
        "ul",
        "",
        *(n("li", "", n("a", f"Archive section {i}", href=f"/news?cat={i}")) for i in range(10)),
    )
    sources = n(
        "ol", "", *(n("li", "", n("a", f"Study {i}", href=f"/papers?id={i}")) for i in range(10))
    )
    result = read(BODY, archive, sources)
    assert "Archive section 1" not in result and "Study 1" in result


def test_ticker_with_headlines_and_teasers_does_not_repeat_around_story() -> None:
    items = [
        n("li", "", n("a", f"Headline {i}", href=f"/news/{i}"), n("p", SENTENCE)) for i in range(5)
    ]
    ticker = n("div", "", n("ul", "", *items), **{"class": "breaking-news"})
    result = read(ticker, BODY, ticker)
    assert "Headline 1" not in result and result.count(SENTENCE) == 1


def test_publisher_metadata_after_the_body_starts_is_read_from_the_outer_document() -> None:
    root = n(
        "html", "", n("body", "", n("meta", "", property="og:title", content=TITLE), BODY, FOOTER)
    )
    snap = PageSnapshot(URL, URL, root, title=TITLE)
    assert "Customer service" not in to_markdown(distill(snap).tree, ScrapeOptions())
