"""Formulas drawn with no text of their own, beside the hidden MathML they were drawn from."""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Mode, ScrapeOptions


def read(body: str, mode: Mode = "main") -> str:
    url = "https://example.org/report"
    prose = "The orchard keeper wrote down every measurement of the season. " * 4
    html = f"<main><h1>Field guide</h1><p>{prose}</p>{body}<p>The end.</p></main>"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode)).markdown


def _math(left: str, right: str, attrs: str = "") -> str:
    return f"<math {attrs}><mrow><mi>{left}</mi><mo>=</mo><mi>{right}</mi></mrow></math>"


def _hidden(math: str) -> str:
    return f'<span class="a11y" style="display: none;">{math}</span>'


LAZY = "<mjx-container><mjx-lazy></mjx-lazy></mjx-container>"
SHAPES = '<mjx-container><svg><path d="M0 0"></path></svg></mjx-container>'


@pytest.mark.parametrize("mode", ["main", "full"])
@pytest.mark.parametrize("drawing", [LAZY, SHAPES])
def test_inline_formula_is_read_once_between_its_words(mode: Mode, drawing: str) -> None:
    text = read(f"<p>We use the rule {_hidden(_math('q', 'z'))}{drawing}, then stop.</p>", mode)

    assert "We use the rule $q=z$, then stop." in text
    assert text.count("q=z") == 1


def test_display_formula_is_a_block() -> None:
    block = _hidden(_math("w", "k", 'display="block"'))

    text = read(f"<p>{block}<mjx-container display='true'></mjx-container></p>")

    assert "$$\nw=k\n$$" in text or "$$w=k$$" in text
    assert text.count("w=k") == 1


def test_formulas_in_a_table_cell_and_a_list_item() -> None:
    body = (
        "<table><tr><th>Name</th><th>Rule</th></tr>"
        f"<tr><td>First</td><td>{_hidden(_math('a', 'b'))}{LAZY}</td></tr></table>"
        f"<ul><li>Take {_hidden(_math('c', 'd'))}{LAZY} here</li><li>Other</li></ul>"
    )

    text = read(body)

    assert "| First | $a=b$ |" in text
    assert "Take $c=d$ here" in text
    assert text.count("a=b") == text.count("c=d") == 1


def test_neighbouring_drawings_each_take_their_own_source() -> None:
    pairs = f"{_hidden(_math('a', 'b'))}{LAZY} and {_hidden(_math('c', 'd'))}{LAZY}"

    assert "Both $a=b$ and $c=d$ hold." in read(f"<p>Both {pairs} hold.</p>")


@pytest.mark.parametrize(
    "body",
    [
        _math("a", "b", 'style="display: none"') + LAZY,
        LAZY + _hidden(_math("a", "b")),
    ],
)
def test_bare_or_following_source_is_read_once(body: str) -> None:
    assert read(f"<p>Then {body} holds.</p>").count("a=b") == 1


@pytest.mark.parametrize(
    "drawing",
    [
        f"<mjx-container><mjx-assistive-mml>{_math('a', 'b')}</mjx-assistive-mml></mjx-container>",
        "<mjx-container><mjx-math>a = b</mjx-math></mjx-container>",
    ],
)
def test_a_drawing_with_content_of_its_own_brings_nothing_back(drawing: str) -> None:
    text = read(f"<p>Then {_hidden(_math('h', 'j'))}{drawing} holds.</p>")

    assert "h=j" not in text


def test_hidden_math_without_a_drawing_stays_out() -> None:
    text = read(f"<p>Then {_hidden(_math('h', 'j'))} holds. {LAZY}</p><p>{_hidden('secret')}</p>")
    far = read(f"<p>{_hidden(_math('h', 'j'))}<b>bold</b>{LAZY}</p>")
    mixed = read(f"<p>{_hidden('secret ' + _math('h', 'j'))}{LAZY}</p>")

    assert "secret" not in text + mixed
    assert "h=j" not in far + mixed


def test_image_fallback_is_unchanged() -> None:
    image = '<img src="/f.svg" alt="{\\displaystyle u=v}" class="fallback">'

    text = read(f"<p>Then {_hidden(_math('u', 'v'))}{image} holds.</p>")

    assert "u=v" not in text  # images are left out, and no formula comes in their place
    assert text == read(f"<p>Then {image} holds.</p>")
