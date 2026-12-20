"""The low-confidence warning: a short story among heavy menus is whole; lost prose is not."""

from hearth.engine.extract.distiller import distill
from hearth.engine.snapshot.page import Node, PageSnapshot
from tests.support.shop_page import reading
from tests.unit.engine.test_story_lists import SENTENCE, URL, n

WARNING = "distill_low_confidence"


def teasers(count: int) -> list[Node]:
    return [
        n("li", "", n("a", f"Timetable change {i} on the coast line", href=f"/news/t-{i}"))
        for i in range(count)
    ]


def warnings(*body: Node) -> tuple[str, ...]:
    snapshot = PageSnapshot(url=URL, final_url=URL, root=n("html", "", n("body", "", *body)))
    return distill(snapshot).warnings


def story() -> Node:
    paragraphs = [n("p", f"{SENTENCE} ({i})") for i in range(3)]
    return n("main", "", n("article", "", n("h1", "Bridge decision postponed again"), *paragraphs))


def test_a_short_story_among_menus_and_story_lists_is_not_flagged() -> None:
    # The story is under a tenth of the visible characters; all its text was kept and what
    # went is link text.
    page = (
        n("nav", "", n("ul", "", *teasers(30))),
        story(),
        n("aside", "", n("ul", "", *teasers(60))),
        n("footer", "", n("ul", "", *teasers(40))),
    )
    assert WARNING not in warnings(*page)


def test_prose_dropped_beside_a_short_story_is_flagged() -> None:
    # Running text that is not links went: the selection may have missed the page.
    elsewhere = n("aside", "", n("p", "Older revisions of the timetable. " * 120))
    assert WARNING in warnings(story(), elsewhere)


def test_an_article_that_never_loaded_is_flagged_whatever_the_menus_hold() -> None:
    empty = n("main", "", n("article", "", n("h1", "Bridge decision postponed again")))
    assert WARNING in warnings(n("aside", "", n("ul", "", *teasers(80))), empty)


def indented(html: str) -> str:
    """Markup as a template engine writes it: every tag on its own line, deeply indented."""
    pad = "\n" + " " * 48
    return html.replace("><", ">" + pad + "<").replace("</li>", "</li>" + pad)


def test_indentation_in_a_plain_http_reading_is_not_page_text() -> None:
    # Without layout every node has a box, so the blanks between tags used to count as shown
    # text; a short story under a big menu then read as an unfinished selection.
    menu = "".join(
        f"<li><a href='/news/t-{i}'>Timetable change {i} on the coast line</a></li>"
        for i in range(60)
    )
    sentence = "The committee met for the third time this week and again postponed its decision."
    story = "".join(f"<p>{sentence} ({i})</p>" for i in range(6))
    page = f"<nav><ul>{menu}</ul></nav><main><h1>Harbour bridge</h1>{story}</main>"
    html = f"<html><body>{page}</body></html>"
    assert WARNING not in reading(indented(html)).diagnostics.warnings
