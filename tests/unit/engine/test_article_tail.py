"""What follows an article's named body: the site's parts go, comments and notes stay."""

from hearth.engine.snapshot.page import Node
from tests.unit.engine.test_story_lists import SENTENCE, n, read

TITLE = "Bridge decision postponed again"


def body(**attrs: str) -> Node:
    paragraphs = [n("p", f"{SENTENCE} ({i})") for i in range(3)]
    return n("div", "", *paragraphs, **(attrs or {"class": "post-content"}))


def story(*after: Node, **attrs: str) -> Node:
    return n("article", "", n("h1", TITLE), body(**attrs), *after)


AUTHOR = n(
    "div",
    "Ada Lovelace covers city hall and has written for the paper since 2015, "
    "after ten years at a regional weekly.",
    **{"class": "author-box"},
)
SHARE = n(
    "div",
    "",
    *(n("a", name, href=f"https://{name}.example.net/share") for name in ("Mastodon", "Email")),
)
SIGNUP = n("div", "Get the morning briefing in your inbox.", n("button", "Sign up"))
COMMENTS = n(
    "div",
    "",
    n("p", "Reader Bo: the survey was finished in May, why wait?"),
    id="comments",
)


def test_what_follows_the_named_body_of_an_article_is_dropped() -> None:
    output = read(story(AUTHOR, SHARE, SIGNUP), title=TITLE)
    assert TITLE in output and output.count("harbour bridge") == 3
    assert "Ada Lovelace" not in output and "Mastodon" not in output
    assert "morning briefing" not in output


def test_comments_after_the_body_stay_whole() -> None:
    output = read(story(AUTHOR, n("div", "", SIGNUP, COMMENTS)), title=TITLE)
    assert "Reader Bo: the survey was finished in May, why wait?" in output
    assert "Ada Lovelace" not in output and "morning briefing" not in output


def test_notes_code_and_a_paywall_prompt_after_the_body_stay() -> None:
    notes = n("ol", "", n("li", "Survey report, 2026, page 4."), role="doc-endnotes")
    code = n("pre", "bridge --survey 2026")
    gate = n("div", "Continue reading with a subscription.", **{"class": "paywall"})
    output = read(story(notes, code, gate, AUTHOR), title=TITLE)
    assert "Survey report, 2026, page 4." in output and "bridge --survey 2026" in output
    assert "Continue reading with a subscription." in output and "Ada Lovelace" not in output


def test_a_page_that_does_not_declare_an_article_keeps_everything() -> None:
    assert "Ada Lovelace" in read(story(AUTHOR), meta=None, title=TITLE)


def test_a_named_container_that_does_not_hold_the_story_decides_nothing() -> None:
    # An ad slot named like the body sits between the paragraphs (snopes.com: an empty
    # "post-body" zone). The story's text continues after it and is no tail.
    slot = n("div", "", n("div", "", **{"class": "ad"}), **{"class": "post-body"})
    paragraphs = [n("p", f"{SENTENCE} ({i})") for i in range(3)]
    page = n("article", "", n("h1", TITLE), n("p", SENTENCE), slot, *paragraphs, AUTHOR)
    output = read(page, title=TITLE)
    assert output.count("harbour bridge") == 4 and "Ada Lovelace" in output


def test_the_named_body_must_hold_most_of_the_running_text() -> None:
    # A short excerpt marked as the body, then the article as unmarked paragraphs.
    excerpt = n("div", "", n("p", SENTENCE), **{"itemprop": "articleBody"})
    rest = [n("p", f"{SENTENCE} ({i})") for i in range(4)]
    output = read(n("article", "", n("h1", TITLE), excerpt, *rest), title=TITLE)
    assert output.count("harbour bridge") == 5


def lone_story(*after: Node, **attrs: str) -> Node:
    """An <article> that names no body container: its headline and paragraphs are its children."""
    paragraphs = [n("p", f"{SENTENCE} ({i})") for i in range(3)]
    return n("article", "", n("h1", TITLE), *paragraphs, **attrs)


# Site modules with running text of their own, none of them reader comments or notes.
MODULES = n(
    "div",
    "",
    n("h3", "Opening hours at the library"),
    n("p", "The reading room is open on weekdays from nine to five and on Saturday mornings."),
    n("ul", "", *(n("li", f"Timetable change {i} on the coast line") for i in range(4))),
)
# The slot an infinite-scroll page keeps for the next story: an <article> with nothing in it.
SLOT = n("article", "", **{"class": "next-story-slot"})


def test_what_follows_the_only_article_is_dropped_when_no_body_is_named() -> None:
    output = read(lone_story(), SLOT, MODULES, title=TITLE)
    assert output.count("harbour bridge") == 3
    assert "Opening hours" not in output and "Timetable change" not in output


def test_comments_after_the_only_article_stay() -> None:
    output = read(lone_story(), SLOT, MODULES, COMMENTS, title=TITLE)
    assert "Reader Bo: the survey was finished in May, why wait?" in output
    assert "Opening hours" not in output


def test_two_articles_with_text_decide_nothing() -> None:
    second = n("article", "", n("h2", "Another report"), n("p", SENTENCE))
    output = read(lone_story(), second, SLOT, MODULES, title=TITLE)
    assert "Opening hours" in output and "Another report" in output


def test_an_article_that_does_not_hold_the_headline_decides_nothing() -> None:
    paragraphs = [n("p", f"{SENTENCE} ({i})") for i in range(3)]
    output = read(n("h1", TITLE), n("article", "", *paragraphs), SLOT, MODULES, title=TITLE)
    assert "Opening hours" in output


def test_an_article_that_holds_little_of_the_running_text_decides_nothing() -> None:
    brief = n("article", "", n("h1", TITLE), n("p", SENTENCE))
    rest = [n("p", f"{SENTENCE} ({i})") for i in range(4)]
    output = read(brief, SLOT, n("div", "", *rest), MODULES, title=TITLE)
    assert output.count("harbour bridge") == 5 and "Opening hours" in output


def test_a_page_that_does_not_declare_an_article_keeps_what_follows_its_article() -> None:
    assert "Opening hours" in read(lone_story(), SLOT, MODULES, meta=None, title=TITLE)
