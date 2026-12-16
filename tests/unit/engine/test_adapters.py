import json
from pathlib import Path

import pytest

from hearth.engine.adapters import github, hackernews, reddit, stackexchange
from hearth.engine.adapters.common import document
from hearth.engine.adapters.source import split_front_matter
from hearth.engine.html import html_markdown
from hearth.models import Document, ScrapeOptions
from hearth.output.sections import sections
from hearth.temporal import document_dates

DATA = json.loads(Path("tests/fixtures/adapters.json").read_text(encoding="utf-8"))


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


def test_github_markdown_file_is_readable_markdown_with_its_own_outline() -> None:
    # huggingface/blog ettin-reranker.md: fenced as source, its outline was 16 code comments.
    source = (
        "---\n"
        'title: "A post"\n'
        "authors:\n"
        "- user: someone\n"
        "---\n\n"
        "# A post\n\n"
        "See the [guide](docs/guide.md).\n\n"
        "```python\n"
        "# Step 1: encode\n"
        "scores = model.predict(pairs)\n"
        "```\n\n"
        "## Training\n\n"
        "### Dataset\n\n"
        "Rows come from public sources.\n"
    )
    url = "https://github.com/owner/repo/blob/main/posts/a-post.md"

    doc = github.parse_blob(url, source.encode(), ScrapeOptions())

    assert [(s.level, s.title) for s in sections(doc.markdown)] == [
        (1, "A post"),
        (2, "Training"),
        (3, "Dataset"),
    ]
    # Front matter is data, not a setext heading; relative links resolve against the file.
    assert doc.markdown.startswith('```yaml\ntitle: "A post"\nauthors:\n- user: someone\n```\n')
    assert "[guide](https://github.com/owner/repo/blob/main/posts/docs/guide.md)" in doc.markdown
    assert "# Step 1: encode\nscores = model.predict(pairs)" in doc.markdown
    # Other source files stay fenced.
    code = github.parse_blob(url.replace(".md", ".py"), b"# comment\nx = 1\n", ScrapeOptions())
    assert code.markdown == "```python\n# comment\nx = 1\n```"
    assert sections(code.markdown) == ()


def test_source_markdown_keeps_a_label_for_an_image_alone_on_its_line() -> None:
    source = (
        "## Evaluation\n\n"
        "![Model benchmarks](assets/benchmarks.png)\n\n"
        "## Usage\n\n"
        "[![Open In Colab](https://colab.example/badge.svg)](https://colab.example/run)\n"
        "Text with an ![inline icon](icon.png) in it.\n"
    )

    doc = document("https://example.com/repo/", "card", source, ScrapeOptions())

    # A section that is only a figure is not empty; badges and inline icons stay out.
    assert "## Evaluation\n\n[Image: Model benchmarks]\n\n## Usage" in doc.markdown
    assert "Colab" not in doc.markdown and "inline icon" not in doc.markdown
    shown = document(
        "https://example.com/repo/", "card", source, ScrapeOptions(include_images=True)
    )
    assert "![Model benchmarks](https://example.com/repo/assets/benchmarks.png)" in shown.markdown


@pytest.mark.parametrize(
    ("source", "metadata", "body"),
    [
        (
            "---\nlicense: mit\ntags:\n- a\n  - b\n---\n# Card\n",
            "license: mit\ntags:\n- a\n  - b\n",
            "# Card\n",
        ),
        # The Hub's card template: comments and an empty mapping.
        ("---\n# See the spec\n{}\n---\nText\n", "# See the spec\n{}\n", "Text\n"),
        # Rules around a title, a rule over prose, an unclosed block: all are the document.
        ("---\n# Title\n---\nBody\n", "", "---\n# Title\n---\nBody\n"),
        ("---\nSome prose here.\n---\nBody\n", "", "---\nSome prose here.\n---\nBody\n"),
        ("---\ntitle: x\n\n# Heading\n\nProse.\n...\nmore\n", "", None),
        ("# No front matter\n", "", "# No front matter\n"),
    ],
)
def test_front_matter_is_only_a_leading_yaml_block(
    source: str, metadata: str, body: str | None
) -> None:
    assert split_front_matter(source) == (metadata, source if body is None else body)


@pytest.mark.parametrize("source", ["story", "question"])
def test_adapter_sets_only_the_root_creation_time(source: str) -> None:
    url = "https://forum.example/records/1"

    def read(root_stamp: bool) -> Document:
        if source == "story":
            story = {
                "id": 1,
                "title": "Discussion",
                "children": [{"id": 2, "created_at": "2026-01-04"}],
            }
            return hackernews.parse(
                url, story | ({"created_at": "2025-01-01"} if root_stamp else {}), ScrapeOptions()
            )
        post = {"question_id": 1, "title": "Discussion", "body": "Question."}
        answer = {"answer_id": 2, "body": "Answer.", "creation_date": 1767484800}
        return stackexchange.parse(
            url,
            [
                {
                    "has_more": False,
                    "items": [post | ({"creation_date": 1735689600} if root_stamp else {})],
                },
                {"has_more": False, "items": [answer]},
            ],
            ScrapeOptions(),
        )

    assert [d.label for d in document_dates(read(True))] == ["Published: 2025-01-01"]
    assert not document_dates(read(False))
