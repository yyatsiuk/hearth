"""Documentation and API reference shapes the reader once dropped or garbled."""

from hearth.engine.detect import detect
from hearth.engine.distill import distill
from hearth.engine.markdown import to_markdown
from hearth.engine.snapshot import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions


def n(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    parts = ((Node(tag="#text", text=text, rect=Rect(0, 0, 600, 20)),) if text else ()) + children
    return Node(tag=tag, attrs=attrs, rect=Rect(200, 100, 700, 400), children=parts)


def md(*nodes: Node) -> str:
    snap = PageSnapshot(
        url="https://example.com/api/",
        final_url="https://example.com/api/",
        root=n("body", "", *nodes),
    )
    return to_markdown(distill(snap).tree, ScrapeOptions())


def _operations(count: int) -> Node:
    return n(
        "ul",
        "",
        *(
            n("li", "", n("a", f"GET /things/{i} Inspect thing {i}", href=f"#op-{i}"))
            for i in range(count)
        ),
    )


def test_a_layout_that_has_a_sidebar_is_not_the_sidebar() -> None:
    # An API reference index: a layout div whose class says it HAS a sidebar holds the
    # sidebar and the reference, and the reference is mostly operation links.
    sidebar = n("nav", "", *(n("a", f"Section {i}", href=f"#s{i}") for i in range(10)))
    reference = n(
        "article",
        "",
        n("h1", "Engine API reference"),
        n("p", "The API is versioned; requests name the version they were written for."),
        _operations(30),
    )
    layout = n("div", "", sidebar, reference, **{"class": "reading-layout with-sidebar"})
    output = md(n("main", "", layout))
    assert "The API is versioned" in output
    assert "[GET /things/29 Inspect thing 29](https://example.com/api/#op-29)" in output


def test_a_dense_block_named_sidebar_is_still_chrome() -> None:
    rail = n("div", "", _operations(10), **{"class": "sidebar"})
    article = n("article", "", n("p", "Body text of the guide. " * 40))
    output = md(n("div", "", rail, article))
    assert "Body text of the guide." in output
    assert "Inspect thing" not in output


REFERENCE = (
    "Engine API reference. The API reports errors with a JSON body in the following format: "
    '{"message": "page not found"}. ' + "Create a container with the given configuration. " * 300
)


def test_an_error_phrase_in_a_long_page_that_extraction_lost_is_not_an_error_page() -> None:
    # The reference's own example error body is not the page's verdict on itself, even when
    # extraction kept only a few words of a long page.
    verdict = detect(
        200,
        {},
        "https://example.com/api/",
        "Engine API reference",
        REFERENCE,
        "",
        19,
        rendered=True,
        content="Engine API reference. View Markdown",
    )
    assert verdict.status == "ok"


def test_an_error_message_read_as_the_content_of_a_long_page_is_still_an_error_page() -> None:
    # A soft 404 beside a long list of recommended stories still says so in its content.
    visible = "Page not found. Maybe these stories will take you somewhere new? " + (
        "A recommended story title. " * 200
    )
    verdict = detect(
        200,
        {},
        "https://example.com/post",
        "Example",
        visible,
        "",
        12,
        rendered=True,
        content="Page not found. Maybe these stories will take you somewhere new?",
    )
    assert verdict.status == "not_found"
