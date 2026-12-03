from dataclasses import replace

from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions


def n(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    parts = ((Node(tag="#text", text=text, rect=Rect(0, 0, 600, 20)),) if text else ()) + children
    return Node(tag=tag, attrs=attrs, rect=Rect(200, 100, 700, 400), children=parts)


def md(*nodes: Node, images: bool = False) -> str:
    snap = PageSnapshot(
        url="https://example.com/docs/",
        final_url="https://example.com/docs/",
        root=n("body", "", *nodes),
    )
    return to_markdown(distill(snap).tree, ScrapeOptions(include_images=images))


def test_headings_links_and_escaping() -> None:
    assert (
        md(
            n("h2", "Hello"),
            n(
                "p",
                "A ",
                n("a", "link", href="../path?utm_source=x&ok=1"),
                n("a", " bad", href="javascript:void(0)"),
            ),
        )
        == "## Hello\n\nA [link](https://example.com/path?ok=1) bad"
    )


def test_fenced_code_keeps_whitespace_and_uses_safe_fence() -> None:
    output = md(
        n(
            "pre",
            "",
            n("span", "1", **{"class": "line-number"}),
            n("code", "  a\n\n```\n", **{"class": "language-python"}),
        )
    )
    assert output == "````python\n  a\n\n```\n````"


def test_slate_code_lines_preserve_indentation_and_empty_lines() -> None:
    def line(*parts: Node) -> Node:
        return n("div", "", *parts, **{"data-slate-node": "element"})

    output = md(
        n(
            "pre",
            "",
            line(n("span", "class "), n("span", "Example:")),
            line(n("span", "    return 1\n")),
            line(n("span", "\ufeff", **{"data-slate-zero-width": "n", "data-slate-length": "0"})),
            line(n("span", "    return 2")),
        )
    )
    assert output == "```\nclass Example:\n    return 1\n\n    return 2\n```"


def test_tables_expand_spans_and_unwrap_layout() -> None:
    output = md(
        n(
            "table",
            "",
            n("tr", "", n("th", "Name"), n("th", "Value")),
            n("tr", "", n("td", "x", rowspan="2"), n("td", "a")),
            n("tr", "", n("td", "b")),
        )
    )
    assert "| x | a |" in output and "| x | b |" in output
    assert "| --- | --- |" in output
    assert md(n("table", "", n("tr", "", n("td", "layout")), role="presentation")) == "layout"


def test_lists_tasks_definitions_and_details() -> None:
    output = md(
        n(
            "ol",
            "",
            n("li", "first", n("ul", "", n("li", "child"))),
            n("li", "", n("input", type="checkbox", checked=""), n("span", "done")),
            start="3",
        ),
        n("dl", "", n("dt", "Term"), n("dd", "Meaning")),
        n("details", "", n("summary", "Reveal"), n("p", "Hidden answer")),
    )
    assert "3. first\n   - child" in output
    assert "4. [x] done" in output
    assert "**Term**" in output and "Meaning" in output
    assert "<details>" in output and "<summary>Reveal</summary>" in output


def test_math_and_images() -> None:
    assert (
        md(n("math", "", n("semantics", "", n("annotation", "x^2", encoding="application/x-tex"))))
        == "x²"
    )
    img = n("img", alt="chart", src="/chart.png")
    # A figure-sized image keeps a label; an icon with the same alt is chrome.
    assert md(img) == "[Image: chart]"
    assert md(replace(img, rect=Rect(200, 100, 48, 48))) == ""
    assert md(img, images=True) == "![chart](https://example.com/chart.png)"


def test_distill_keeps_threads_hidden_panels_and_all_links() -> None:
    hidden = replace(
        n("section", "Secret tab", role="tabpanel"), rect=None, styles={"display": "none"}
    )
    body = n(
        "body",
        "",
        n("nav", "", n("a", "Menu", href="/menu")),
        n("article", "Story " * 10),
        n("section", "Comment " * 12),
        hidden,
        n("footer", "Footer noise"),
    )
    snap = PageSnapshot(url="https://example.com", final_url="https://example.com", root=body)
    result = distill(snap)
    output = to_markdown(result.tree, ScrapeOptions())
    assert "Story" in output and "Comment" in output and "Secret tab" in output
    assert "Menu" not in output and "Footer noise" not in output
    assert result.links == ("https://example.com/menu",)
    assert "Menu" in to_markdown(distill(snap, "full").tree, ScrapeOptions())


def test_density_fallback_preserves_original_post_before_dense_comments() -> None:
    output = md(
        n("section", "", n("h1", "Question"), n("p", "Original post " * 30)),
        n("div", "", n("p", "Comment body " * 100)),
    )
    assert "Original post" in output and "Comment body" in output


def test_code_wrapping_pre_is_still_a_block_and_summary_keeps_heading() -> None:
    output = md(
        n("code", "", n("pre", "", n("code", "  x = 1\n"))),
        n("details", "", n("summary", "", n("h3", "Question")), n("p", "Answer")),
    )
    assert "```\n  x = 1\n```" in output
    assert "\n### Question\n" in output


def test_a_small_download_link_is_not_a_navigation_sidebar() -> None:
    link = n("a", "Read paper", href="/paper.pdf")
    download = replace(n("div", "", link), rect=Rect(1000, 500, 100, 30))
    assert "[Read paper](https://example.com/paper.pdf)" in md(
        n("article", "", n("p", "Paper abstract " * 60), download)
    )


def test_legacy_nested_layout_tables_unwrap_article_paragraphs() -> None:
    output = md(
        n(
            "table",
            "",
            n(
                "tr",
                "",
                n("td"),
                n(
                    "td",
                    "",
                    n(
                        "table",
                        "",
                        n(
                            "tr",
                            "",
                            n("td", "", n("p", "First paragraph."), n("p", "Second paragraph.")),
                        ),
                    ),
                ),
            ),
        )
    )
    assert output == "First paragraph.\n\nSecond paragraph."
    data = md(
        n(
            "table",
            "",
            n("tr", "", n("td", "a"), n("td", "1")),
            n("tr", "", n("td", "b"), n("td", "2")),
        )
    )
    assert "| a | 1 |" in data and "| b | 2 |" in data


def test_duplicate_responsive_details_are_emitted_once_with_single_line_headings() -> None:
    question = n(
        "details",
        "",
        n("summary", "", n("h3", "A question", n("br"), n("span", "continued"))),
        n("p", "A substantive answer with enough text to distinguish a duplicated FAQ. " * 2),
    )
    different = n(
        "details", "", n("summary", "A question continued"), n("p", "A different answer.")
    )
    output = md(n("section", "", question), n("section", "", question), different)
    assert output.count("A substantive answer") == 2
    assert "### A question continued\n" in output
    assert "A different answer." in output


def test_short_duplicate_faq_does_not_leave_an_empty_tab_panel_heading() -> None:
    answer = n("details", "", n("summary", "Get started?"), n("p", "Read the guide."))
    duplicate = n("section", "", n("h2", "Empty group"), answer, role="tabpanel")
    unique = n(
        "section",
        "",
        n("h2", "Useful group"),
        n("p", "A unique introduction."),
        answer,
        role="tabpanel",
    )
    output = md(answer, duplicate, unique)
    assert output.count("Read the guide.") == 1
    assert "Empty group" not in output
    assert "Useful group" in output and "A unique introduction." in output


def test_svg_sprite_definitions_do_not_become_diagram_labels() -> None:
    symbols = tuple(n("symbol", "", n("title", name)) for name in ("Add", "Save", "Delete"))
    sprite = n("svg", "", Node(tag="#comment", text="Icons"), *symbols)
    hidden_sprite = replace(sprite, styles={"visibility": "hidden", "opacity": "0"})
    # A visible group can override visibility inherited from the outer SVG.
    labels = n("g", "", *(n("text", label) for label in ("Ingress", "Queue", "Worker")))
    diagram = replace(
        n("svg", "", replace(labels, styles={"visibility": "visible"})),
        styles={"visibility": "hidden"},
    )
    assert md(sprite, hidden_sprite, diagram) == "Diagram text: Ingress · Queue · Worker"


def test_diagram_stylesheet_is_not_a_label() -> None:
    # Mermaid writes its theme as a <style> child of the SVG (FastAPI, GitLab docs).
    style = n("style", "#mermaid-1{font-family:sans-serif;fill:#333;}.node rect{fill:#ECECFF;}")
    nodes = n("g", "", *(n("p", label) for label in ("Client", "API", "Database")))
    script = n("script", "window.renderDiagram();")
    output = md(n("svg", "", style, nodes, script))
    assert output == "Diagram text: Client · API · Database"


def test_code_lines_laid_out_as_blocks_keep_their_line_breaks() -> None:
    # Highlighters can draw each source line as a block without newline text (pydantic.dev).
    def line(*parts: Node) -> Node:
        return replace(n("span", "", *parts, **{"class": "line"}), styles={"display": "block"})

    def empty() -> Node:
        return replace(line(), children=(Node(tag="#text", text="", rect=Rect(0, 0, 0, 20)),))

    code = n(
        "code",
        "",
        line(n("span", "from"), n("span", " pydantic import BaseModel")),
        empty(),
        line(n("span", "class"), n("span", " User(BaseModel):")),
        line(n("span", "    id: int")),
        **{"class": "language-python"},
    )
    output = md(n("pre", "", code))
    assert output == (
        "```python\nfrom pydantic import BaseModel\n\nclass User(BaseModel):\n    id: int\n```"
    )


def test_code_lines_with_newline_text_are_not_doubled() -> None:
    def line(text: str) -> Node:
        return replace(n("span", text, **{"class": "line"}), styles={"display": "block"})

    newline = Node(tag="#text", text="\n", rect=Rect(0, 0, 0, 20))
    code = n("code", "", line("a = 1"), newline, line("b = 2"), **{"class": "language-python"})
    # A block ::before box draws the frame (Stripe docs); it does not open a blank line.
    frame = replace(n("::before"), styles={"display": "block"})
    assert md(n("pre", "", frame, code)) == "```python\na = 1\nb = 2\n```"


def test_line_breaks_in_code_are_newlines() -> None:
    code = n("code", "", n("span", "// heap"), n("br"), n("span", "function f() {}"))
    assert md(n("pre", "", code)) == "```\n// heap\nfunction f() {}\n```"


def test_a_break_that_ends_a_code_line_adds_no_line() -> None:
    # Slate keeps an empty line open with a zero-width text and a <br> (spa-wandb-layernorm).
    def line(*parts: Node) -> Node:
        return replace(n("div", "", *parts), styles={"display": "block"})

    placeholder = n(
        "span", "\ufeff", n("br"), **{"data-slate-zero-width": "n", "data-slate-length": "0"}
    )
    code = n("pre", "", line(n("span", "a = 1"), n("br")), line(placeholder), line(n("span", "b")))
    assert md(code) == "```\na = 1\n\nb\n```"


def test_unrendered_template_lines_are_dropped_and_code_is_kept() -> None:
    markdown = md(
        n("h1", "Lamp"),
        n("p", "A brass lamp for a small desk, with a cloth cord and a weighted base."),
        n("p", "${cardName} not available for the seller you chose"),
        n("ul", "", n("li", "{{ item.price }}"), n("li", "Brass")),
        n("p", "Set ${HOME} before you start the build."),
        n("p", "Use ", n("code", "${cardName}"), n("span", " in the template.")),
        n("pre", "{{ price }}"),
    )
    assert "not available" not in markdown and "item.price" not in markdown
    assert "- Brass" in markdown and "Set ${HOME} before you start the build." in markdown
    assert "`${cardName}`" in markdown and "```\n{{ price }}\n```" in markdown


def test_table_caption_keeps_its_heading_above_the_rows() -> None:
    result = md(
        n(
            "table",
            "",
            n("caption", "", n("h5", "Recorded measurements")),
            n("tr", "", n("th", "Sample"), n("th", "Voltage")),
            n("tr", "", n("td", "Quartz"), n("td", "100")),
        )
    )
    assert result.startswith("##### Recorded measurements\n\n| Sample | Voltage |")


def test_row_label_survives_inside_a_styled_button() -> None:
    label = n("button", "", n("span", "Cornflower"))
    row = n("tr", "", n("th", "", n("dfn", "", label)), n("td", "#6495ed"))
    header = n("tr", "", n("th", "Colour"), n("th", "Hex"))
    output = md(n("table", "", header, row), n("button", "Open menu"))
    assert "| Cornflower | #6495ed |" in output
    assert "Open menu" not in output


def test_figure_title_is_read_with_or_without_an_image_url() -> None:
    img = n("img", alt="Rain gauge", title="The high-water mark was six feet.", src="/gauge.png")
    for images in (False, True):
        output = md(img, images=images)
        assert "Rain gauge" in output and "The high-water mark was six feet." in output
        assert ("gauge.png" in output) == images
        small = replace(img, rect=Rect(200, 100, 16, 16))
        assert "high-water" not in md(small, images=images)
        assert (
            md(n("img", alt="Chart", title="Chart", src="/chart.png"), images=images).count("Chart")
            == 1
        )


def test_table_buttons_keep_the_value_without_purchase_or_clipped_control_labels() -> None:
    prompt = replace(
        n("span", "Collapse heading"), rect=Rect(2, 0, 2, 2), styles={"position": "absolute"}
    )
    caption = n("button", "", prompt, n("span", "Capacity"))
    action = n("button", "", n("span", "Add"), **{"aria-label": "Add to cart - Blue bottle"})
    output = md(
        n(
            "table",
            "",
            n("tr", "", n("th", "", caption), n("th", "Item")),
            n("tr", "", n("td", "500 ml"), n("td", "Blue bottle", action)),
        )
    )
    assert "| Capacity | Item |" in output and "| 500 ml | Blue bottle |" in output
    assert "Add" not in output and "Collapse" not in output


def test_a_purchase_label_and_small_wrapper_do_not_hide_the_displayed_price() -> None:
    purchase = n("button", "$35.00", **{"aria-label": "Add to cart - morning fare"})
    wrapper = replace(
        n("span", "", n("span", "$45.00")), rect=Rect(1, 1, 1, 1), styles={"position": "absolute"}
    )
    output = md(
        n("table", "", n("tr", "", n("td", "", purchase), n("td", "", n("button", "", wrapper))))
    )
    assert "| $35.00 | $45.00 |" in output
