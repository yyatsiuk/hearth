import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions
from hearth.output.document import render_header

URL = "https://shop.example/s"
BOX = Rect(30, 30, 480, 40)


def element(tag: str, *children: Node, **attrs: str) -> Node:
    return Node(tag, attrs=attrs, children=children, rect=BOX)


def text(value: str) -> Node:
    return Node("#text", text=value, rect=BOX)


def snapshot(*children: Node) -> PageSnapshot:
    return PageSnapshot(URL, URL, element("body", *children), http_status=200, title="Results")


@pytest.mark.parametrize(
    ("main", "reason"),
    [
        (
            element(
                "main",
                element("h1", text("Train tickets")),
                element("p", text("Finding train times, only a few seconds left...")),
            ),
            "results are still loading",
        ),
        (
            element(
                "main",
                element("h1", text("Flights")),
                element("p", text("Comparing and sorting matches from 0 partners")),
                element("p", text("Sample offer $59")),
            ),
            "results are still loading",
        ),
        (
            element(
                "main",
                element("h1", text("Catalogue")),
                element("div", **{"class": "skeleton-card"}),
            ),
            "main content is still loading",
        ),
        (
            element(
                "main",
                element("h1", text("Catalogue")),
                element("div", role="list", **{"aria-live": "polite", "aria-label": "Results"}),
            ),
            "the list has not loaded",
        ),
        (
            element("main", element("h1", text("Item")), element("span", itemprop="price")),
            "prices absent",
        ),
        (
            element(
                "main", element("h1", text("Department")), element("time", itemprop="openingHours")
            ),
            "times absent",
        ),
    ],
)
def test_shell_evidence_appears_in_the_reply(main: Node, reason: str) -> None:
    doc = from_snapshot(snapshot(main), ScrapeOptions())
    assert f"incomplete: {reason}" in render_header(doc)


def test_loaded_articles_and_explicit_empty_results_do_not_warn() -> None:
    article = element(
        "main",
        element(
            "article",
            element("h1", text("Loading trucks")),
            element("p", text("Cargo must be strapped down. " * 40)),
        ),
        element("aside", element("p", text("Loading…")), element("span", itemprop="price")),
    )
    no_results = element(
        "main",
        element("h1", text("Search")),
        element("p", text("No results found.")),
        element("div", role="list", **{"aria-live": "polite", "aria-label": "Results"}),
    )
    for page in (article, no_results):
        assert "incomplete:" not in render_header(from_snapshot(snapshot(page), ScrapeOptions()))


@pytest.mark.parametrize(
    ("body_text", "sibling", "covered", "status"),
    [
        ("", "", True, "error"),
        ("Open today.", "", True, "ok"),
        ("", "The north gate is closed.", True, "ok"),
        ("", "", False, "ok"),
    ],
)
def test_empty_article_behind_loading_screen(
    body_text: str, sibling: str, covered: bool, status: str
) -> None:
    # Revision controls can be ready well before the document they describe.
    article = element(
        "article",
        element("div", text("No. 61"), element("h1", text("Waterways Act"))),
        element("div", text(body_text)),
    )
    cover = Node(
        "div",
        rect=Rect(0, 0, 1280, 900) if covered else BOX,
        styles={"position": "fixed"},
        children=(element("div", role="progressbar"),),
    )
    page = snapshot(
        element("aside", text("Older revisions " * 100)),
        element("main", element("div", text("Revision 4")), article, element("div", text(sibling))),
        cover,
    )
    doc = from_snapshot(page, ScrapeOptions())
    assert "distill_low_confidence" in doc.diagnostics.warnings
    assert doc.status == status
    if status == "error":
        assert doc.block and doc.block.kind == "not_rendered"
        assert "article" in doc.block.evidence


def test_an_empty_article_card_cannot_erase_the_bulletin_in_a_plain_div() -> None:
    bulletin = "The crossing is open to cyclists on weekday mornings. " * 18
    cover = Node(
        "div",
        rect=Rect(0, 0, 1280, 900),
        styles={"position": "fixed"},
        children=(element("div", role="progressbar"),),
    )
    page = snapshot(
        element("aside", text("Old reports " * 500)),
        element("main", element("div", text(bulletin)), element("article", element("h1"))),
        cover,
    )
    doc = from_snapshot(page, ScrapeOptions())
    assert "distill_low_confidence" in doc.diagnostics.warnings
    assert doc.ok and "open to cyclists" in doc.markdown
