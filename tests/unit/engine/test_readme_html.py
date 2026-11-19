"""HTML inside README Markdown becomes Markdown; code and plain Markdown never change."""

import pytest

from hearth.engine.adapters import github, registries
from hearth.engine.adapters.common import document
from hearth.engine.adapters.readme_html import readme_markdown
from hearth.models import ScrapeOptions

BASE = "https://github.com/owner/repo/blob/main/README.md"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        # Unchanged: Markdown without HTML, and HTML that is code.
        (
            "# Plain\n\nNo *HTML* here, [a link](x.md).\n",
            "# Plain\n\nNo *HTML* here, [a link](x.md).\n",
        ),
        (
            '```html\n<p align="center"><img src="a.png"></p>\n```\n',
            '```html\n<p align="center"><img src="a.png"></p>\n```\n',
        ),
        ('Use `<br>` and ``<a href="x">`` here.', 'Use `<br>` and ``<a href="x">`` here.'),
        ("Text\n\n    <div>indented code</div>", "Text\n\n    <div>indented code</div>"),
        # A centred logo and a badge row are images inside links: they go.
        (
            '<p align="center">\n  <a href="https://x.dev"><img src="l.png" alt="X logo"></a>\n'
            "</p>\n\nBody",
            "Body",
        ),
        (
            '<p align="center">\n<a href="https://ci"><img alt="CI" src="ci.svg"></a>\n'
            '<a href="https://pypi"><img alt="PyPI" src="v.svg"></a>\n</p>\n\nText',
            "Text",
        ),
        # A heading that was only a logo goes; a heading with words stays a heading.
        (
            '<h1 align="center">Title</h1>\n\n'
            '<h1 align="center"><a href="https://x"><img src="l.svg" alt="Logo"></a></h1>',
            "# Title",
        ),
        # Links keep their text and target; a URL as its own label is one link.
        (
            'See the <a href="https://x.dev/docs">documentation</a> first.',
            "See the [documentation](https://x.dev/docs) first.",
        ),
        ('<a href="https://x.dev">https://x.dev</a>', "[https://x.dev](https://x.dev)"),
        ('Broken <a href="https://x">link text', "Broken link text"),
        # Paragraphs and line breaks survive; a break inside a table row stays on the row.
        ("<p>One<br>line</p>\n<p>Two</p>", "One\nline\n\nTwo"),
        (
            "| a | b |\n|---|---|\n| one<br>two | three |",
            "| a | b |\n|---|---|\n| one two | three |",
        ),
        # Emphasis, code, lists, tables.
        (
            "It is <b>fast</b>, <em>small</em> and <code>typed</code>.",
            "It is **fast**, *small* and `typed`.",
        ),
        ("<ul>\n<li>one</li>\n<li>two</li>\n</ul>", "- one\n- two"),
        (
            "<table>\n<tr><th>A</th><th>B</th></tr>\n<tr><td>1</td><td>2</td></tr>\n</table>",
            "| A | B |\n| --- | --- |\n| 1 | 2 |",
        ),
        # <details> keeps its content, the summary as a bold line.
        (
            "<details>\n<summary>Show more</summary>\n\nHidden **text**.\n\n</details>",
            "**Show more**\n\nHidden **text**.",
        ),
        # Comments go, in a block of their own and inline.
        ("<!-- a comment\nover lines -->\nText <!-- inline --> here.", "Text  here."),
        # Markdown between HTML lines stays Markdown (CommonMark HTML blocks end at a blank line).
        ('<div align="center">\n\n# Title\n\n*tagline*\n\n</div>', "# Title\n\n*tagline*"),
        # A picture's sources are not images; an image outside a link is left to the
        # adapters' Markdown rule, which keeps a label when it stands alone.
        (
            '<p align="center"><picture><source srcset="d.svg">'
            '<img src="diagram.png" alt="Architecture"></picture></p>',
            "![Architecture](https://github.com/owner/repo/blob/main/diagram.png)",
        ),
    ],
)
def test_readme_html_shapes(source: str, expected: str) -> None:
    assert readme_markdown(source, BASE, include_images=False) == expected


def test_badges_stay_when_images_are_asked_for() -> None:
    source = '<p align="center"><a href="https://x.dev"><img src="l.png" alt="X logo"></a></p>'
    assert readme_markdown(source, BASE, include_images=True) == (
        "[![X logo](https://github.com/owner/repo/blob/main/l.png)](https://x.dev)"
    )


def test_readers_return_readme_html_as_markdown() -> None:
    readme = (
        '<p align="center">\n  <a href="https://x.dev"><img src="logo.png" alt="X"></a>\n</p>\n'
        '<p align="center"><em>Fast, small, typed</em></p>\n\n'
        '<p align="center"><img src="docs/flow.png" alt="Request flow"></p>\n\n'
        '## Install\n\n```html\n<script src="x.js"></script>\n```\n'
    )
    pypi = {
        "info": {
            "name": "x",
            "version": "1.0",
            "description": readme,
            # Parameters after the type are common; the description is still Markdown.
            "description_content_type": "text/markdown; charset=UTF-8; variant=GFM",
        }
    }
    npm = {"name": "x", "readme": readme, "version": "1.0.0"}
    for doc in (
        registries.parse("https://pypi.org/project/x/", "pypi", pypi, ScrapeOptions()),
        registries.parse("https://www.npmjs.com/package/x", "npm", npm, ScrapeOptions()),
        github.parse_blob(
            "https://github.com/o/r/blob/main/README.md", readme.encode(), ScrapeOptions()
        ),
    ):
        assert '<p align="center">' not in doc.markdown and "logo.png" not in doc.markdown
        assert "*Fast, small, typed*" in doc.markdown
        # The figure keeps its label, as a Markdown image alone on its line does.
        assert "[Image: Request flow]" in doc.markdown
        assert '```html\n<script src="x.js"></script>\n```' in doc.markdown


def test_a_url_as_a_link_label_is_not_linked_twice() -> None:
    doc = document(
        BASE, "README", "Visit [https://x.dev/docs](https://x.dev/docs).", ScrapeOptions()
    )
    assert doc.markdown == "Visit [https://x.dev/docs](https://x.dev/docs)."


def test_text_that_holds_the_code_marks_itself_is_left_as_it_is() -> None:
    # Code spans are set aside behind two private-use characters while tags are converted;
    # a README that contains them must not be read as holding a span that was never made.
    odd = "see 7 and `a<b>` <b>bold</b>"

    assert readme_markdown(odd, "https://example.com/", include_images=False) == odd


def test_digits_beside_inline_html_survive() -> None:
    text = "Python 3.12 and <b>version 2</b> of `x<1>`"

    assert readme_markdown(text, "https://example.com/", include_images=False) == (
        "Python 3.12 and **version 2** of `x<1>`"
    )
