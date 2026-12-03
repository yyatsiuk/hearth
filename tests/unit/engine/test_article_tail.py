"""What follows an article's named body: the site's parts go, comments and notes stay."""

from hearth.engine.snapshot.model import Node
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
