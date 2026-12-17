"""A page that shows almost nothing is read from its document when the text is there."""

from dataclasses import replace

import pytest

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_document
from tests.unit.engine.test_extraction import n

URL = "https://example.com/thread/42"
BOX = Rect(0, 0, 1000, 500)


def prose(count: int, topic: str = "harbour") -> str:
    return " ".join(f"{topic}{i % 7}-word{i}" for i in range(count))


def hidden(tag: str, text: str, **styles: str) -> Node:
    """An element that has a box but is hidden by its style, as a script-revealed one is."""
    return replace(n(tag, text), styles=styles)


def read(*body: Node, title: str = "A page", status: int | None = 200) -> Document:
    snapshot = PageSnapshot(URL, URL, n("body", "", *body), http_status=status, title=title)
    return from_snapshot(snapshot, ScrapeOptions())


def raw_noscript(markup: str) -> Node:
    """A noscript block as a scripted Chrome captures it: no box, one text node of raw HTML."""
    return Node("noscript", children=(Node("#text", text=markup),))


THREAD = (
    "<header><a href='/'>Forum</a></header><main><h1>Moving the garden shed</h1>"
    f"<p>{prose(60)}</p><p>{prose(60, 'second')}</p></main>"
    "<nav><a href='/a'>Home</a> <a href='/b'>Latest</a></nav><footer>Powered by Forum</footer>"
)


def test_noscript_with_the_thread_is_read_when_scripts_were_off() -> None:
    page = n("div", "", n("h1", "Thread title"), n("p", prose(80)))
    document = read(n("p", "Forum header"), n("noscript", "", page))
    assert document.ok and "harbour0-word0" in document.markdown
    assert "hidden_text" in document.diagnostics.warnings
    assert document.meta["hidden_text_source"] == "noscript"


def test_noscript_written_as_raw_html_is_parsed_and_distilled() -> None:
    document = read(n("p", "Forum header"), raw_noscript(THREAD))
    assert document.ok
    assert "Moving the garden shed" in document.markdown and "harbour0-word0" in document.markdown
    assert "Latest" not in document.markdown and "Powered by" not in document.markdown
    assert "hidden_text" in document.diagnostics.warnings


def test_noscript_of_a_plain_read_has_no_boxes_and_is_still_read() -> None:
    inner = replace(n("div", "", replace(n("p", prose(70)), rect=None)), rect=None)
    document = read(replace(n("noscript", "", inner), rect=None))
    assert document.ok and "harbour0-word0" in document.markdown


def test_noscript_script_and_tracking_pixels_are_not_text() -> None:
    markup = f"<script>var x = '{prose(60)}';</script><img src='/pixel.gif'>"
    document = read(raw_noscript(markup))
    assert not document.ok and "harbour0" not in document.markdown


def test_a_page_that_shows_text_ignores_its_noscript_and_hidden_text() -> None:
    visible = n("main", "", n("p", prose(40, "shown")))
    document = read(visible, raw_noscript(THREAD), hidden("section", prose(90), opacity="0"))
    assert document.ok and "shown0-word0" in document.markdown
    assert "garden shed" not in document.markdown and "harbour0-word0" not in document.markdown
    assert "hidden_text" not in document.diagnostics.warnings


def test_a_short_noscript_notice_is_not_content() -> None:
    document = read(raw_noscript("<p>Please enable JavaScript to use this site.</p>"))
    assert document.status == "error" and document.block is not None
    assert document.block.kind == "not_rendered" and document.markdown == ""


def test_a_check_page_keeps_its_status_whatever_its_noscript_says() -> None:
    notice = f"<h1>Checking your browser</h1><p>{prose(80)}</p>"
    document = read(raw_noscript(notice), title="Just a moment...", status=403)
    assert document.status == "blocked" and document.markdown == ""
    assert "hidden_text" not in document.diagnostics.warnings


def test_a_noscript_that_is_itself_a_check_does_not_replace_the_error() -> None:
    ask = "Please verify you are human by completing the captcha. " * 8
    document = read(raw_noscript(f"<main><p>{ask}</p></main>"), title="Security check")
    assert document.markdown == "" or "hidden_text" not in document.diagnostics.warnings


@pytest.mark.parametrize("style", [{"opacity": "0"}, {"visibility": "hidden"}])
def test_prose_hidden_until_a_script_runs_is_read_with_a_warning(style: dict[str, str]) -> None:
    document = read(hidden("article", prose(120), **style))
    assert document.ok and "harbour0-word0" in document.markdown
    assert "hidden_text" in document.diagnostics.warnings
    assert document.meta["hidden_text_source"] == "script"


@pytest.mark.parametrize("tag", ["nav", "dialog", "div", "aside"])
def test_display_none_text_is_never_revealed(tag: str) -> None:
    document = read(replace(hidden(tag, prose(120), display="none"), rect=None))
    assert not document.ok and "harbour0" not in document.markdown


def test_a_template_is_never_revealed() -> None:
    assert not read(replace(n("template", "", n("p", prose(120))), rect=None)).ok


def streamed(number: int, *children: Node) -> Node:
    """A React streamed segment: a hidden holder with no boxes."""
    holder = Node("div", {"hidden": "", "id": f"S:{number}"}, children=children)
    return holder


def unboxed(tag: str, text: str) -> Node:
    return Node(tag, children=(Node("#text", text=text),))


def test_a_streamed_segment_is_read_where_its_placeholder_stands() -> None:
    placeholder = Node("template", {"id": "B:0"})
    document = read(
        n("p", "Shop header"),
        placeholder,
        n("p", "Shop footer text"),
        streamed(0, unboxed("main", prose(120))),
    )
    assert document.ok and "harbour0-word0" in document.markdown
    assert document.markdown.count("harbour0-word0") == 1
    assert "hidden_text" in document.diagnostics.warnings


def test_a_hidden_div_that_is_not_a_streamed_segment_is_left_alone() -> None:
    plain = Node("div", {"hidden": "", "id": "menu"}, children=(unboxed("p", prose(120)),))
    assert not read(plain).ok


def test_the_warning_comes_before_the_text_in_the_reply() -> None:
    reply = render_document(read(hidden("article", prose(120), opacity="0")))
    assert reply.index("hidden_text") < reply.index("harbour0-word0")
    assert "read from the document" in reply
