"""TeX written in page text comes out as the math Markdown the reader writes for rendered math."""

import pytest

from hearth.engine.html import html_markdown

BASE = "https://example.org/page"


def md(html: str) -> str:
    return html_markdown(html, BASE)


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (r"<p>so \(x_1^2 + y\) holds</p>", "so $x_1^2 + y$ holds"),
        (r"<p>a \( \frac{a}{b} \) b</p>", r"a $\frac{a}{b}$ b"),
        (r"<p>see \(\alpha_i\) and \(\beta\)</p>", r"see $\alpha_i$ and $\beta$"),
        (r"<p>so \(3.5\) days</p>", "so 3.5 days"),  # plain numbers read as prose, as for KaTeX
    ],
)
def test_inline_paren_delimiters(html: str, expected: str) -> None:
    assert md(html) == expected


def test_display_delimiters_become_display_blocks() -> None:
    assert md(r"<p>Then \[ a_b = \sum_i c_i \] follows.</p>") == (
        "Then\n\n$$\na_b = \\sum_i c_i\n$$\n\n follows."
    )
    assert md("<p>$$y_2 = x^2$$</p>") == "$$\ny_2 = x^2\n$$"


def test_environments_are_display_math_and_the_equation_wrapper_goes() -> None:
    assert md(r"<p>\begin{equation} E = mc^2 \end{equation}</p>") == "$$\nE = mc^2\n$$"
    assert md(r"<p>\begin{align*} a &= b \\ c &= d \end{align*}</p>") == (
        "$$\n\\begin{align*} a &= b \\\\ c &= d \\end{align*}\n$$"
    )


def test_single_dollars_need_clearly_tex_inside() -> None:
    assert md(r"<p>take $\alpha_1$ and $x^{2}$ here</p>") == r"take $\alpha_1$ and $x^{2}$ here"
    assert md("<p>costs $5 and $7_a ok</p>") == r"costs $5 and $7\_a ok"
    assert md("<p>from $5 to $10 and $x$ too</p>") == "from $5 to $10 and $x$ too"
    assert md(r"<p>pay \$5 and $x_1^2$</p>") == r"pay \\$5 and $x_1^2$"
    assert md(r"<p>$5 or $a^2$</p>") == r"$5 or $a^2$"


def test_text_that_only_looks_like_a_delimiter_is_kept() -> None:
    assert md("<p>Price level $$$ · Italian · $$$</p>") == r"Price level $$$ · Italian · $$$"
    assert md("<p>$$ cheap and cheerful $$</p>") == "$$ cheap and cheerful $$"
    assert md(r"<p>open \( but never closed</p>") == r"open \\( but never closed"


def test_code_is_never_read_as_tex() -> None:
    html = r"<p>Use <code>\(x_1\)</code> in</p><pre>\[ a_b \]</pre><p><code>$$y_2$$</code></p>"
    assert md(html) == "Use `\\(x_1\\)` in\n\n```\n\\[ a_b \\]\n```\n\n`$$y_2$$`"


def test_a_formula_split_across_inline_nodes() -> None:
    assert md(r"<p>so \(a<em>b + c</em>d\) holds</p>") == "so $a_b + c_d$ holds"
    assert md(r"<p>so \(x <span>+ y</span><b> = z</b>\) ok</p>") == "so $x + y = z$ ok"
    assert md("<p>$$<br>x = 1<br>y = 2<br>$$</p>") == "$$\nx = 1\ny = 2\n$$"
    assert md(r"<div>\[ <i>x</i> \]</div>") == "$$\n_x_\n$$"


def test_a_formula_split_across_links_blocks_or_images_stays_text() -> None:
    assert md(r"<p>\(x <a href='/a'>y</a> z\)</p>") == r"\\(x [y](https://example.org/a) z\\)"
    assert md(r"<div><p>\(x</p><p>y\)</p></div>") == "\\\\(x\n\n y\\\\)".replace(" ", "")


def test_math_beside_emphasis_and_in_a_heading_and_list() -> None:
    assert md(r"<h2>Bound \(O(n^2)\)</h2>") == "## Bound $O(n^2)$"
    assert md(r"<ul><li>\(a_1\)</li><li>\(b_2\)</li></ul>") == "- $a_1$\n- $b_2$"
    assert md(r"<p><strong>\(a_1\)</strong> done</p>") == "**$a_1$** done"


def test_a_regular_expression_in_prose_is_not_display_math() -> None:
    assert md(r"<p>Match \[0-9\]+ digits</p>") == r"Match \\\[0-9\\\]+ digits"


def test_a_tex_space_before_the_closing_dollar_keeps_the_formula() -> None:
    assert md(r"<p>so $\therefore\ $ done</p>") == r"so $\therefore\ $ done"
