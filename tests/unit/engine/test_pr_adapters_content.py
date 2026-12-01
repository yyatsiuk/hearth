"""Regressions for faithful adapter text, URL scope and comment attachment."""

import pytest

from hearth.engine.adapters import github, hackernews, reddit, registries, stackexchange
from hearth.engine.adapters.common import html_markdown
from hearth.models import ScrapeOptions


def test_item7_reddit_fragments_cannot_swallow_other_comments() -> None:
    payload = [
        {
            "kind": "Listing",
            "data": {
                "children": [
                    {
                        "kind": "t3",
                        "data": {"id": "abc", "title": "Thread", "selftext": "```\ncode"},
                    }
                ]
            },
        },
        {
            "kind": "Listing",
            "data": {
                "children": [
                    {
                        "kind": "t1",
                        "data": {
                            "id": "def",
                            "body": "[Reply](https://example.com/?utm_source=test)",
                        },
                    }
                ]
            },
        },
    ]
    document = reddit.parse("https://reddit.com/comments/abc/", payload, (), ScrapeOptions())
    assert "code\n```\n\n- " in document.markdown
    assert "utm_source" not in document.markdown


def test_item8_hn_optional_paragraph_ends_do_not_build_unbounded_tree() -> None:
    body = "".join(f"<p>Paragraph {i}" for i in range(300))
    document = hackernews.parse(
        "https://news.ycombinator.com/item?id=1",
        {"id": 1, "title": "Thread", "children": [{"id": 2, "text": body}]},
        ScrapeOptions(),
    )
    assert "Paragraph 0" in document.markdown and "Paragraph 299" in document.markdown
    assert document.markdown.count("Paragraph") == 300


def test_item8_deep_html_preserves_text_and_sibling_order() -> None:
    body = "<div>" * 400 + "deep text" + "</div>" * 400 + "<p>following text</p>"
    output = html_markdown(body, "https://example.com")
    assert "deep text" in output and "following text" in output
    assert output.index("deep text") < output.index("following text")


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/o/r/pull/12/files",
        "https://github.com/o/r/pull/12/commits",
        "https://pypi.org/project/x/2.0.0/",
        "https://npmjs.com/package/x/v/1.0.0",
    ],
)
def test_item11_adapter_matches_only_rendered_view(url: str) -> None:
    assert github.target(url) is None
    assert registries.target(url) is None


def test_item16_comments_are_attached_to_their_post_in_score_order() -> None:
    payloads = (
        {
            "items": [{"question_id": 1, "title": "Question", "body": "<p>Question body</p>"}],
            "has_more": False,
        },
        {
            "items": [{"answer_id": 2, "body": "<p>Answer body</p>", "is_accepted": True}],
            "has_more": False,
        },
        {
            "items": [
                {"comment_id": 11, "post_id": 1, "body": "Low question comment", "score": 1},
                {"comment_id": 12, "post_id": 1, "body": "Top question correction", "score": 9},
                {"comment_id": 13, "post_id": 2, "body": "Answer correction", "score": 5},
            ],
            "has_more": False,
        },
    )
    document = stackexchange.parse(
        "https://stackoverflow.com/questions/1/q", payloads, ScrapeOptions()
    )
    assert (
        document.markdown.index("Top question correction")
        < document.markdown.index("Low question comment")
        < document.markdown.index("## Accepted answer")
    )
    assert document.markdown.index("Answer body") < document.markdown.index("Answer correction")


def test_item16_real_answer_shape_uses_answer_id_for_its_comments() -> None:
    payloads = (
        {
            "items": [{"question_id": 1, "title": "Question", "body": "Question body"}],
            "has_more": False,
        },
        {"items": [{"question_id": 1, "answer_id": 2, "body": "Answer body"}], "has_more": False},
        {
            "items": [
                {"comment_id": 11, "post_id": 1, "body": "Question correction"},
                {"comment_id": 12, "post_id": 2, "body": "Answer correction"},
            ],
            "has_more": False,
        },
    )
    document = stackexchange.parse(
        "https://stackoverflow.com/questions/1/q", payloads, ScrapeOptions()
    )
    question, answer = document.markdown.split("## Answer")
    assert "Question correction" in question and "Answer correction" not in question
    assert "Answer correction" in answer and "Question correction" not in answer
