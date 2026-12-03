"""Documentation and API reference shapes the reader once dropped or garbled."""

from dataclasses import replace

from hearth.engine.detect.verdict import detect
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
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


def _operation(method: str, path: str, summary: str) -> Node:
    label = n("span", method, **{"class": "opblock-summary-method"})
    control = n(
        "button",
        "",
        replace(label, styles={"display": "block"}),
        n(
            "div",
            "",
            n("span", "", n("a", path, href=f"#/pet/{summary.split(maxsplit=1)[0]}")),
            n("div", summary, **{"class": "opblock-summary-description"}),
        ),
        **{"class": "opblock-summary-control", "aria-expanded": "false"},
    )
    copy = n("button", "Copy", **{"class": "copy-to-clipboard"})
    return n("div", "", n("div", "", control, copy, **{"class": "opblock-summary"}))


def test_swagger_operations_inside_disclosure_buttons_are_read() -> None:
    output = md(
        n("h1", "Petstore", n("small", "", n("pre", " 1.0.9 ", **{"class": "version"}))),
        n("h3", "", n("a", "pet", href="#/pet"), n("small", "Everything about your Pets")),
        _operation("POST", "/pet", "Add a new pet to the store"),
        _operation("GET", "/pet/{petId}", "Find pet by ID"),
        n("h4", "", n("button", "Models", **{"aria-expanded": "true"})),
        n("button", "Try it out", **{"class": "try-out__btn"}),
        n("button", "Newest", **{"aria-expanded": "false", "class": "sort-menu"}),
    )
    assert "# Petstore `1.0.9`" in output
    assert "POST [/pet](https://example.com/api/#/pet/Add) Add a new pet to the store" in output
    assert "GET [/pet/{petId}](https://example.com/api/#/pet/Find) Find pet by ID" in output
    assert "#### Models" in output
    # An action button, or a menu toggle with a bare label, is still not reading material.
    assert "Try it out" not in output and "Copy" not in output and "Newest" not in output


def test_a_line_number_list_beside_the_code_is_a_gutter() -> None:
    # CSDN puts the numbers in a list positioned beside the code inside the <pre>.
    gutter = n("ul", "", *(n("li", str(i)) for i in range(1, 4)), **{"class": "pre-numbering"})
    code = n("code", "if ok:\n    run()\nend\n", **{"class": "language-python"})
    assert md(n("pre", "", code, gutter)) == "```python\nif ok:\n    run()\nend\n```"


def test_a_list_of_code_lines_inside_a_pre_is_code() -> None:
    lines = n("ol", "", n("li", "first = 1"), n("li", "second = 2"), **{"class": "linenums"})
    assert "first = 1" in md(n("pre", "", lines))
    one = n("ol", "", n("li", "1"), n("li", "x"))
    assert "1x" in md(n("pre", "", one))


def test_the_header_names_the_network_route_and_the_reader_of_a_failed_read() -> None:
    from datetime import UTC, datetime  # noqa: PLC0415 - only this test builds a document

    from hearth.models import BlockInfo, Document  # noqa: PLC0415
    from hearth.output.document import render_header  # noqa: PLC0415

    # "direct" is both the default network route and the name of a reader tier; a failed
    # browser read once showed only "Route: direct", which read as "fetched directly".
    doc = Document(
        url="https://example.com/api/",
        final_url="https://example.com/api/",
        status="not_found",
        http_status=200,
        tier="browser",
        block=BlockInfo(kind="error_page", evidence="The page says x", suggestion="Check."),
        fetched_at=datetime(2026, 11, 19, tzinfo=UTC),
    )
    header = render_header(doc).splitlines()
    assert "Network route: direct" in header
    assert "Status: NOT_FOUND (error_page) · HTTP 200 · via browser" in header
    assert not any(line.startswith("Route:") for line in header)


def test_a_disclosure_button_holding_a_heading_keeps_the_heading() -> None:
    # exploratorium.edu/visit, 2026-11-26: "Museum Hours" and "Store Hours" are <h5>s
    # inside accordion buttons; dropped, both "| Day | Hours |" tables read as one place's.
    def section(title: str, hours: str) -> Node:
        header = n(
            "button",
            "",
            n("div", "", n("h5", title)),
            **{"class": "accordion-button", "aria-expanded": "false"},
        )
        rows = n(
            "table",
            "",
            n("tr", "", n("th", "Day"), n("th", "Hours")),
            n("tr", "", n("td", "Friday"), n("td", hours)),
        )
        return n("div", "", header, n("div", "", rows, **{"class": "accordion-body"}))

    output = md(
        section("Museum Hours", "10:00 am-5:00 pm"), section("Store Hours", "10:00 am-5:30 pm")
    )
    museum, store = output.index("##### Museum Hours"), output.index("##### Store Hours")
    assert museum < output.index("10:00 am-5:00 pm") < store < output.index("10:00 am-5:30 pm")
