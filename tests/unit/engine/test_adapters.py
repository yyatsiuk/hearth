import json
from pathlib import Path

import pytest

from hearth.engine.adapters import github, hackernews, reddit, stackexchange
from hearth.engine.adapters.common import document, html_markdown
from hearth.models import ScrapeOptions

DATA = json.loads(Path("tests/fixtures/adapters.json").read_text())


def test_hackernews_preserves_the_nested_last_reply_and_code() -> None:
    doc = hackernews.parse("https://news.ycombinator.com/item?id=1", DATA["hn"], ScrapeOptions())
    assert "# Fixture story" in doc.markdown
    assert "reader" in doc.markdown and "reply" in doc.markdown
    assert "  x = 1" in doc.markdown
    assert "https://example.com/a" in doc.links
    assert (
        hackernews.endpoint("https://news.ycombinator.com/item?id=1")
        == "https://hn.algolia.com/api/v1/items/1"
    )
    assert hackernews.endpoint("https://evil.test/item?id=1") is None


def test_reddit_tree_and_metadata_survive() -> None:
    doc = reddit.parse(
        "https://www.reddit.com/r/test/comments/abc/title/", DATA["reddit"], (), ScrapeOptions()
    )
    assert "Nested final comment" in doc.markdown
    assert "score 2" in doc.markdown and "2020-01-01" in doc.markdown
    assert "\n  - " in doc.markdown
    assert reddit.endpoint("https://reddit.com/r/test/comments/abc/title/") is not None
    assert reddit.endpoint("https://reddit.com.evil.test/comments/abc") is None


def test_stackexchange_sorts_answers_and_marks_acceptance() -> None:
    doc = stackexchange.parse(
        "https://stackoverflow.com/questions/1/example", DATA["stack"], ScrapeOptions()
    )
    assert doc.markdown.index("High score") < doc.markdown.index("Low score")
    assert "Accepted answer" in doc.markdown
    assert "```\n  x = 1\n```" in doc.markdown
    assert stackexchange.question("https://math.stackexchange.com/questions/123/name") == (
        "math",
        "123",
    )


def test_github_thread_and_raw_source() -> None:
    doc = github.parse_thread(
        "https://github.com/owner/repo/issues/1", DATA["github"], ScrapeOptions()
    )
    assert "# Fixture issue" in doc.markdown and "Final comment" in doc.markdown
    assert github.target("https://github.com/owner/repo/blob/main/src/app.py") == (
        "blob",
        "https://raw.githubusercontent.com/owner/repo/main/src/app.py",
    )


def test_html_fragment_preserves_code_and_drops_active_content() -> None:
    assert (
        html_markdown(
            "<p>Hello <strong>world</strong></p><script>bad()</script>", "https://example.com"
        )
        == "Hello **world**"
    )


@pytest.mark.parametrize("value", [{}, {"error": "failed"}, []])
def test_adapter_parsers_reject_error_payloads(value: object) -> None:
    with pytest.raises(ValueError):
        hackernews.parse("https://news.ycombinator.com/item?id=1", value, ScrapeOptions())


def test_reddit_morechildren_attaches_to_its_parent() -> None:
    initial = DATA["reddit"]
    extra = (
        {
            "kind": "t1",
            "data": {
                "id": "three",
                "name": "t1_three",
                "parent_id": "t1_two",
                "body": "Expanded final reply",
                "author": "late",
            },
        },
    )
    doc = reddit.parse("https://reddit.com/comments/abc/title", initial, extra, ScrapeOptions())
    assert "\n    - **late**" in doc.markdown


def test_truncated_html_does_not_loop_when_script_is_unclosed() -> None:
    assert html_markdown("<p>Keep this<script>ignored", "https://example.com") == "Keep this"


def test_source_markdown_nested_badges_and_balanced_urls_respect_options() -> None:
    source = (
        "[![Badge](https://example.com/image.svg)](https://example.com/project)\n"
        "[Type](https://example.com/Type_(name))\n"
        "`[literal](../keep)`\n"
    )
    result = document("https://example.com/readme", "README", source, ScrapeOptions())
    assert "![" not in result.markdown
    assert "[Type](https://example.com/Type_%28name%29)" in result.markdown
    assert "`[literal](../keep)`" in result.markdown
    assert "https://example.com/project" in result.links
