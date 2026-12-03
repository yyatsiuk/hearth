"""Synthetic extraction regressions: tables, literal escaping, deep DOMs, asides and images."""

from dataclasses import replace
from typing import Any

import pytest

from hearth.engine.adapters.common import document
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.html import html_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, decode_snapshot, walk
from hearth.models import ScrapeOptions


def element(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    text_nodes = (Node("#text", text=text, rect=Rect(200, 200, 600, 20)),) if text else ()
    return Node(tag, attrs=attrs, rect=Rect(200, 200, 700, 400), children=text_nodes + children)


def markdown(*children: Node, images: bool = False) -> str:
    snapshot = PageSnapshot(
        "https://example.com/docs/",
        "https://example.com/docs/",
        element("body", "", *children),
        scroll_size=(1280, 4000),
    )
    return to_markdown(distill(snapshot).tree, ScrapeOptions(include_images=images))


def test_item2_rowspan_stops_at_last_real_row() -> None:
    output = markdown(element("table", "", element("tr", "", element("th", "only", rowspan="100"))))
    assert output.splitlines() == ["| only |", "| --- |"]


def test_item2_total_span_grid_falls_back_to_source_rows() -> None:
    rows = tuple(
        element(
            "tr",
            "",
            *(element("th", f"cell-{y}-{x}", rowspan="100", colspan="100") for x in range(20)),
        )
        for y in range(8)
    )
    output = markdown(element("table", "", *rows))
    assert output.count("cell-") == 160
    assert len(output) < 5000
    assert "cell-7-19" in output


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("# Forged heading", r"\# Forged heading"),
        ("> Forged quote", r"\> Forged quote"),
        ("1. Forged list", r"1\. Forged list"),
        ("- Forged list", r"\- Forged list"),
        ("| Fake | table |", r"\| Fake \| table \|"),
        ("```", r"\`\`\`"),
        ("~~~", r"\~~~"),
        ("---", r"\---"),
    ],
)
def test_item7_literal_text_cannot_forge_markdown_blocks(source: str, expected: str) -> None:
    assert markdown(element("p", source), element("p", "Still ordinary prose.")) == (
        expected + "\n\nStill ordinary prose."
    )


def deep_raw(depth: int) -> dict[str, Any]:
    count = depth + 2
    return {
        "strings": ["", "#document", "DIV", "#text", "Deep content survives"],
        "documents": [
            {
                "documentURL": 0,
                "title": 0,
                "nodes": {
                    "parentIndex": [-1, *range(count - 1)],
                    "nodeType": [9, *([1] * depth), 3],
                    "nodeName": [1, *([2] * depth), 3],
                    "nodeValue": [*([0] * (count - 1)), 4],
                    "attributes": [[] for _ in range(count)],
                },
                "layout": {
                    "nodeIndex": list(range(count)),
                    "styles": [[] for _ in range(count)],
                    "bounds": [[200, 200, 700, 400] for _ in range(count)],
                },
            }
        ],
    }


def test_item8_deep_cdp_dom_flattens_without_losing_content() -> None:
    snapshot = decode_snapshot(deep_raw(1500), url="https://example.com")
    assert "Deep content survives" in to_markdown(distill(snapshot).tree)
    replayed = PageSnapshot.from_json(snapshot.to_json())
    assert replayed == snapshot
    assert sum(1 for _ in walk(snapshot.root)) <= 130


def test_item14_asides_in_article_flow_survive_but_rails_do_not() -> None:
    note = element("aside", "The worked example demonstrates a meaningful exception.")
    rail = replace(element("aside", "Sidebar advertising"), rect=Rect(1100, 200, 100, 400))
    fixed = replace(element("aside", "Floating promotion"), styles={"position": "fixed"})
    links = element(
        "aside",
        "",
        element("a", "Other guide", href="/one"),
        element("a", "More links", href="/two"),
    )
    article = element("main", "", element("p", "Article text. " * 30), note, rail, fixed, links)
    output = markdown(article, element("aside", "Unrelated outer sidebar"))
    assert "The worked example" in output
    assert "Sidebar advertising" not in output
    assert "Floating promotion" not in output
    assert "Other guide" not in output
    assert "Unrelated outer sidebar" not in output


def test_item17_meaningful_sized_image_alt_is_content_by_default() -> None:
    image = element("img", alt="Diagram of the two branches", src="/diagram.png")
    assert markdown(image) == r"[Image: Diagram of the two branches]"
    assert (
        markdown(image, images=True)
        == "![Diagram of the two branches](https://example.com/diagram.png)"
    )
    # A short alt is a logo at logo size. At figure size, and not a link, it is labelled:
    # a section whose whole body is one chart with a two-word alt must not read as empty.
    logo = element("img", alt="Company logo", src="/logo.png")
    assert markdown(replace(logo, rect=Rect(200, 20, 120, 40))) == ""
    assert markdown(logo) == "[Image: Company logo]"
    assert markdown(element("a", "", logo, href="https://ads.example/")) == ""
    assert markdown(replace(image, rect=Rect(200, 200, 1, 1))) == ""


def test_item18_small_navigation_tables_at_edges_are_chrome() -> None:
    def navigation(label: str, y: float) -> Node:
        table = element(
            "table",
            "",
            element(
                "tr",
                "",
                element("td", "", element("a", label + " prev", href="/prev")),
                element("td", "", element("a", label + " next", href="/next")),
            ),
        )
        return replace(table, rect=Rect(200, y, 700, 40))

    output = markdown(
        element(
            "main",
            "",
            navigation("top", 0),
            element("p", "Reference material. " * 20),
            navigation("body", 500),
            navigation("bottom", 3960),
        )
    )
    assert "top prev" not in output
    assert "bottom next" not in output
    assert "body prev" in output and "Reference material" in output
    data = replace(
        element(
            "table",
            "",
            element("tr", "", element("th", "Key"), element("th", "Value")),
            element("tr", "", element("td", "a"), element("td", "one")),
        ),
        rect=Rect(200, 0, 700, 40),
    )
    assert "| Key | Value |" in markdown(data)


@pytest.mark.parametrize(("tag", "marker"), [("b", "**"), ("em", "*"), ("del", "~~")])
def test_item19_emphasis_keeps_edge_whitespace(tag: str, marker: str) -> None:
    assert markdown(element("p", "foo", element(tag, " bar "), element("span", "baz"))) == (
        f"foo {marker}bar{marker} baz"
    )


def test_item20_auto_visibility_keeps_unlaid_out_text_but_not_hidden_traps() -> None:
    text = Node("#text", text="Offscreen content remains readable")
    hidden = Node("p", styles={"display": "none"}, children=(Node("#text", text="Hidden trap"),))
    offscreen = Node("section", styles={"content-visibility": "auto"}, children=(text, hidden))
    assert markdown(element("main", "", offscreen)) == "Offscreen content remains readable"


@pytest.mark.parametrize(("source", "expected"), [("#", r"\#"), ("1.", r"1\."), ("-", r"\-")])
def test_item7_block_markers_split_across_inline_nodes_stay_literal(
    source: str, expected: str
) -> None:
    assert (
        markdown(element("p", source, element("span", " followed by prose")))
        == expected + " followed by prose"
    )


def test_item14_prose_aside_in_nonsemantic_content_flow_survives() -> None:
    article = element(
        "div",
        "",
        element("p", "Substantive documentation. " * 30),
        element("aside", "The worked example remains part of this documentation."),
    )
    assert "The worked example" in markdown(article)


def test_item14_contextual_asides_keep_block_boundaries() -> None:
    assert (
        markdown(
            element(
                "main",
                "",
                element("aside", "First contextual note."),
                element("aside", "Second contextual note."),
            )
        )
        == "First contextual note.\n\nSecond contextual note."
    )


@pytest.mark.parametrize(
    ("pieces", "expected"),
    [
        (("1", ". ", "forged list"), r"1\. forged list"),
        (("12", ") ", "forged list"), r"12\) forged list"),
        (("~", "~~", "forged fence"), r"\~~~forged fence"),
        (("=", "==", ""), r"\==="),
        (("#", "# ", "forged heading"), r"\#\# forged heading"),
    ],
)
def test_item7_block_openers_joined_from_split_punctuation_remain_literal(
    pieces: tuple[str, ...], expected: str
) -> None:
    assert markdown(element("p", "", *(element("span", part) for part in pieces))) == expected


def test_item7_joined_literal_escape_preserves_generated_blocks() -> None:
    output = markdown(
        element("div", "", element("span", "", element("h2", "Real heading"))),
        element("p", "", element("span", "1"), element("span", ". forged list")),
        element("ol", "", element("li", "Real item")),
        element("pre", "", element("code", "1. literal code\n~~~\n")),
    )
    assert output == (
        "## Real heading\n\n1\\. forged list\n\n1. Real item\n\n```\n1. literal code\n~~~\n```"
    )


@pytest.mark.parametrize(
    ("encoded", "expected"),
    [
        ("&lt;!-- literal prose --&gt;", r"\<!-- literal prose --\>"),
        ("&lt;div&gt;literal prose&lt;/div&gt;", r"\<div\>literal prose\</div\>"),
        ("A &amp; B &amp;copy; remains text", r"A \& B \&copy; remains text"),
    ],
)
def test_item7_encoded_html_in_prose_stays_literal(encoded: str, expected: str) -> None:
    result = html_markdown(
        "<p>" + encoded + "</p><p>Visible next paragraph.</p>", "https://example.com"
    )
    assert result == expected + "\n\nVisible next paragraph."


def test_item7_html_text_escape_preserves_generated_wrappers_and_code() -> None:
    result = html_markdown(
        "<details><summary>Summary &amp; note</summary>"
        "<p>&lt;div&gt;literal&lt;/div&gt;</p>"
        "<pre><code>&lt;tag&gt;&amp;x&lt;/tag&gt;\n</code></pre></details>",
        "https://example.com",
    )
    assert result.startswith("<details>\n<summary>Summary \\& note</summary>")
    assert r"\<div\>literal\</div\>" in result
    assert "```\n<tag>&x</tag>\n```" in result
    assert result.endswith("</details>")
    source = "<details>\n<summary>Source & note</summary>\n\nRaw Markdown\n</details>"
    assert document("https://example.com", "Source", source, ScrapeOptions()).markdown == source
