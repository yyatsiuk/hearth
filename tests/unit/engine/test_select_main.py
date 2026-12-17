"""Choosing the main content when the page marks more than one main region."""

from hearth.engine.snapshot.page import Node
from tests.unit.engine.test_story_lists import SENTENCE, n, read


def feed(count: int) -> list[Node]:
    return [
        n("div", "", n("h3", f"Other story number {i}"), n("p", f"Teaser {i}. {SENTENCE}"))
        for i in range(count)
    ]


def test_two_separate_main_regions_are_both_read() -> None:
    # digg.com set role=main on its story and on the feed after it; the feed held 72% of the
    # text and was read alone, without the story.
    story = n("section", "", n("h2", "The early reviews are in"), n("p", SENTENCE), role="main")
    output = read(story, n("section", "", *feed(6), role="main"))
    assert "The early reviews are in" in output and "Other story number 5" in output


def test_one_main_region_is_still_chosen() -> None:
    output = read(n("nav", "", n("p", "Site menu")), n("main", "", n("p", SENTENCE), *feed(2)))
    assert SENTENCE in output and "Site menu" not in output


def grid(count: int) -> Node:
    """A product grid: many short cards, no running text."""
    cards = [
        n("li", "", n("h3", f"Garden shed model {i}"), n("p", f"from {i + 90} EUR"))
        for i in range(count)
    ]
    return n("ul", "", *cards)


def description(topic: str) -> Node:
    paragraphs = (n("p", f"{topic} {SENTENCE} ({i})") for i in range(3))
    return n("div", "", n("h2", f"About {topic}"), *paragraphs)


def test_the_text_after_a_product_grid_is_read_with_the_grid() -> None:
    # A shop category: the grid is the main region, its description sits in a block after it.
    output = read(n("main", "", n("h1", "Garden sheds"), grid(30)), description("Sheds"))
    assert "Garden shed model 29" in output
    assert "About Sheds" in output and output.index("About Sheds") > output.index("model 29")


def test_text_outside_the_main_region_of_an_article_stays_out() -> None:
    # The article is prose: what follows it (comments, a biography) is not added.
    article = n(
        "main", "", n("h1", "Bridge decision"), *(n("p", f"{SENTENCE} ({i})") for i in range(8))
    )
    output = read(article, description("Comments"))
    assert "Bridge decision" in output and "About Comments" not in output


def test_a_header_outside_a_grid_is_not_added() -> None:
    output = read(n("header", "", description("Sheds")), n("main", "", grid(30)))
    assert "Garden shed model 3" in output and "About Sheds" not in output


def test_a_signup_panel_after_a_grid_is_not_added() -> None:
    panel = n("div", "", n("form", "", description("Account"), n("input", "", type="email")))
    output = read(n("main", "", grid(30)), panel)
    assert "Garden shed model 3" in output and "About Account" not in output
