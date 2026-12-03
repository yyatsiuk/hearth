"""Regressions for inline vs rail/widget aside classification and narrow format panels."""

from dataclasses import replace

import pytest

from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect


def node(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    box = Rect(200, 200, 700, 400)
    parts = (Node("#text", text=text, rect=box),) if text else ()
    return Node(tag, attrs=attrs, rect=box, children=parts + children)


def render(root: Node, viewport: tuple[int, int] = (1280, 900)) -> str:
    return to_markdown(
        distill(
            PageSnapshot(
                "https://example.com/article",
                "https://example.com/article",
                root,
                viewport=viewport,
                scroll_size=(viewport[0], 5000),
            )
        ).tree
    )


@pytest.mark.parametrize("content_tag", ["article", "div"])
def test_item14_post_article_widgets_are_not_part_of_article_flow(content_tag: str) -> None:
    article = node(
        content_tag,
        "",
        node("p", "Narrative article text. " * 40),
        node("aside", "Important inline clarification."),
    )
    subscription = node(
        "div", "", node("aside", "Subscribe to updates from this website."), role="complementary"
    )
    resources = node("aside", "Explore other products and customer stories from this publisher.")
    output = render(node("main", "", article, subscription, resources))
    assert "Important inline clarification." in output
    assert "Subscribe to updates" not in output
    assert "Explore other products" not in output


@pytest.mark.parametrize("zero_height_wrapper", [False, True])
def test_item14_side_rails_outside_prose_column_are_not_inline_asides(
    zero_height_wrapper: bool,
) -> None:
    column = Rect(40, 200, 1300, 3000)
    rail_box = Rect(1440, 600, 520, 500)
    rail = replace(node("aside", "Recommended reading rail."), rect=rail_box)
    if zero_height_wrapper:
        rail = replace(node("aside", "", replace(rail, tag="div")), rect=Rect(40, 600, 1300, 0))
    inline = replace(
        node("aside", "This worked example belongs to the article."), rect=Rect(80, 800, 1000, 100)
    )
    article = replace(
        node("main", "", node("p", "Long-form narrative. " * 40), inline, rail), rect=column
    )
    output = render(article, viewport=(2560, 1800))
    assert "This worked example belongs" in output
    assert "Recommended reading rail" not in output


def test_item14_explicit_advertisement_aside_is_not_article_content() -> None:
    output = render(
        node(
            "article",
            "",
            node("p", "Narrative article text. " * 40),
            node("aside", "Sponsor message", **{"aria-label": "advertisement"}),
            node("aside", "Quoted post clarifies the narrative."),
        )
    )
    assert "Sponsor message" not in output
    assert "Quoted post clarifies" in output


def test_item14_definition_list_examples_are_reading_content_without_main() -> None:
    example = node("aside", "RAB abbreviates the Regional Astronomy Board.", **{"class": "example"})
    definitions = node(
        "dl",
        "",
        node("dt", "Abbreviation"),
        node(
            "dd",
            "A shortened form of a word or phrase. " * 10,
            node("ol", "", node("li", "Initial letters can form an acronym. ", example)),
        ),
    )
    output = render(node("body", "", node("section", "", node("h2", "Glossary"), definitions)))
    assert "RAB abbreviates the Regional Astronomy Board." in output
    assert "**Abbreviation**" in output


@pytest.mark.parametrize("wrapper_depth", [0, 3])
def test_item14_principal_wrapped_short_prose_keeps_inline_aside(wrapper_depth: int) -> None:
    content = node(
        "div",
        "",
        node("p", "This is a short paragraph with ordinary article prose."),
        node("p", "This is a short paragraph with ordinary article prose."),
        node("aside", "Important inline safety clarification."),
    )
    for _ in range(wrapper_depth):
        content = node("div", "", content)
    output = render(node("main", "", content, node("aside", "Subscribe to website updates.")))
    assert "Important inline safety clarification." in output
    assert "Subscribe to website updates." not in output


def test_item14_nested_article_wrapper_does_not_make_sibling_widgets_content() -> None:
    article = node(
        "article",
        "",
        node("p", "Narrative article text. " * 40),
        node("aside", "Important inline clarification."),
    )
    wrapper = node("div", "", article, node("aside", "Unrelated post-article widget."))
    output = render(node("main", "", node("div", "", wrapper)))
    assert "Important inline clarification." in output
    assert "Unrelated post-article widget." not in output


@pytest.mark.parametrize("anchor", ["article", "wide-prose"])
def test_item14_established_prose_context_survives_larger_nested_containers(anchor: str) -> None:
    long = "Narrative article text. " * 40
    subsection = node("div", "", node("p", long * 3))
    note = node("aside", "Important inline safety clarification.")
    if anchor == "article":
        content = node("article", "", node("div", "", subsection, note))
    else:
        content = node("div", "", node("p", long), subsection, note)
    output = render(node("main", "", content, node("aside", "Subscribe to website updates.")))
    assert "Important inline safety clarification." in output
    assert "Subscribe to website updates." not in output


@pytest.mark.parametrize("excluded", ["hidden", "script"])
@pytest.mark.parametrize("wrapper_depth", [0, 3])
def test_item14_excluded_subtrees_cannot_win_content_selection(
    excluded: str, wrapper_depth: int
) -> None:
    trap = node("script" if excluded == "script" else "div", "Hidden obsolete text. " * 80)
    if excluded == "hidden":
        trap = replace(trap, rect=None, styles={"display": "none"})
    for _ in range(wrapper_depth):
        trap = node("div", "", trap)
    output = render(
        node(
            "main",
            "",
            trap,
            node("p", "Visible ordinary article text."),
            node("aside", "Important inline safety clarification."),
        )
    )
    assert "Important inline safety clarification." in output
    assert "Hidden obsolete text." not in output


@pytest.mark.parametrize("file_urls", [False, True])
def test_document_format_links_survive_narrow_resource_panel(file_urls: bool) -> None:
    paper = "research-note"
    urls = (
        [f"/files/{paper}.pdf", f"/files/{paper}.html", f"/files/{paper}.tex"]
        if file_urls
        else [f"/pdf/{paper}", f"/html/{paper}v2", f"/src/{paper}"]
    )
    box = Rect(1020, 180, 240, 180)
    download = node("a", "Read PDF", href=urls[0], **{"class": "download-pdf"})
    choices = replace(
        node(
            "ul",
            "",
            node("li", "", download),
            node("li", "", node("a", "Read HTML", href=urls[1])),
            node("li", "", node("a", "Source", href=urls[2])),
        ),
        rect=box,
    )
    hidden = replace(
        node("p", "Accessible instructions for opening the current document. " * 5),
        styles={"display": "none"},
        rect=None,
    )
    resources = replace(
        node(
            "div",
            "",
            node("a", name="formats"),
            node("h2", "Read this document"),
            hidden,
            choices,
            node("a", "License", href="/licenses/reuse"),
        ),
        rect=box,
    )
    chrome = replace(
        node(
            "div",
            "",
            node("a", "Download unrelated reader", href="/apps/viewer.zip", download=""),
            node("a", "Pricing", href="/pricing"),
            node("a", "Account", href="/account"),
        ),
        rect=box,
    )
    root = node("main", "", node("p", "A substantive paper abstract. " * 40), resources, chrome)
    url = "https://example.com/papers/" + paper
    output = to_markdown(distill(PageSnapshot(url, url, root, scroll_size=(1280, 5000))).tree)
    assert f"[Read PDF](https://example.com{urls[0]})" in output
    assert f"[Read HTML](https://example.com{urls[1]})" in output
    assert f"[Source](https://example.com{urls[2]})" in output
    assert "Read this document" in output
    assert "Accessible instructions" not in output
    assert "Download unrelated reader" not in output
    assert "Pricing" not in output
