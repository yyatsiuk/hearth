"""Choosing the main content when the page marks more than one main region."""

from hearth.engine.snapshot.model import Node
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
