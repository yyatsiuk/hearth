from dataclasses import replace

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions


def element(tag: str, text: str = "", *children: Node, **attrs: str) -> Node:
    if tag == "#text":
        return Node(tag, text=text, rect=Rect(200, 500, 700, 20))
    return Node(
        tag,
        attrs=attrs,
        rect=Rect(200, 500, 700, 200),
        children=((Node("#text", text=text, rect=Rect(200, 500, 700, 20)),) if text else ())
        + children,
    )


def test_main_removes_newsletter_form_without_dropping_an_educational_form() -> None:
    newsletter = element(
        "div",
        "",
        element("h2", "Example digest"),
        element("fieldset", "", element("label", "Email (required)", **{"for": "email"})),
        **{"class": "cta-newsletter"},
    )
    example = element("fieldset", "", element("label", "Educational form field"))
    root = element(
        "main", "", element("p", "This is the requested article. " * 30), newsletter, example
    )
    snapshot = PageSnapshot("https://example-forum.com/", "https://example-forum.com/", root)
    main = from_snapshot(snapshot, ScrapeOptions())
    full = from_snapshot(snapshot, ScrapeOptions(mode="full"))
    assert "requested article" in main.markdown and "Educational form field" in main.markdown
    assert "Email (required)" not in main.markdown
    assert "Email (required)" in full.markdown


def test_keyword_annotation_keeps_the_original_word_without_widget_padding() -> None:
    annotation = element(
        "span",
        "\n  示例 ",
        element("i", "", **{"class": "words-blog-icon"}),
        element("#text", "\n  "),
        **{"class": "new-words-blog", "data-tit": "示例"},
    )
    mismatch = element(
        "span", "Actual text", **{"class": "new-words-blog", "data-tit": "Fake text"}
    )
    root = element("p", "", annotation, element("#text", "正文。"), mismatch)
    snapshot = PageSnapshot("https://example-forum.com/", "https://example-forum.com/", root)
    doc = from_snapshot(snapshot, ScrapeOptions())
    assert "示例正文。" in doc.markdown
    assert "Actual text" in doc.markdown and "Fake text" not in doc.markdown


def test_main_omits_a_sticky_reply_control_without_omitting_the_thread() -> None:
    composer = replace(
        element("section", "", element("label", "Hide company name"), element("button", "Post")),
        styles={"position": "sticky"},
    )
    root = element(
        "main",
        "",
        element("p", "The first useful reply. " * 20),
        composer,
        element("p", "The last useful reply. " * 20),
    )
    snapshot = PageSnapshot("https://example-forum.com/", "https://example-forum.com/", root)
    main = from_snapshot(snapshot, ScrapeOptions())
    full = from_snapshot(snapshot, ScrapeOptions(mode="full"))
    assert "first useful reply" in main.markdown and "last useful reply" in main.markdown
    assert "Hide company name" not in main.markdown
    assert "Hide company name" in full.markdown
