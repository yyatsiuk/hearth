"""MathML without a TeX annotation is written as TeX from its tree, or not at all."""

# ruff: noqa: RUF001 - the inputs are the characters pages write

import pytest

from hearth.engine.content import ContentNode
from hearth.engine.extract.mathml_tex import mathml_tex
from hearth.engine.html import html_markdown, html_tree


def math(markup: str) -> ContentNode:
    return html_tree(f"<math>{markup}</math>", "https://example.org/").root.children[0]


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("<mi>x</mi><mo>=</mo><mn>2</mn>", "x=2"),
        ("<msup><mi>x</mi><mn>2</mn></msup>", "x^{2}"),
        ("<msub><mi>a</mi><mrow><mi>i</mi><mo>+</mo><mn>1</mn></mrow></msub>", "a_{i+1}"),
        ("<msubsup><mi>v</mi><mn>2</mn><mi>k</mi></msubsup>", "v_{2}^{k}"),
        ("<msup><mrow><mi>a</mi><mo>+</mo><mi>b</mi></mrow><mn>2</mn></msup>", "{a+b}^{2}"),
        ("<mfrac><mi>a</mi><mrow><mi>b</mi><mo>+</mo><mn>1</mn></mrow></mfrac>", r"\frac{a}{b+1}"),
        ("<msqrt><mi>n</mi><mo>/</mo><mn>3</mn></msqrt>", r"\sqrt{n/3}"),
        ("<mroot><mi>a</mi><mn>3</mn></mroot>", r"\sqrt[3]{a}"),
        ("<mn>2.5</mn><mo>×</mo><mn>10</mn>", r"2.5\times 10"),
        ("<mi>a</mi><mo>≤</mo><mi>b</mi><mo>−</mo><mn>1</mn>", r"a\leq b-1"),
        ("<mi>θ</mi><mi>x</mi><mi>γ</mi>", r"\theta x\gamma"),
        ("<mtext>kg</mtext><mo>/</mo><mi>m</mi>", r"\text{kg}/m"),
        ("<mi>sin</mi><mo>⁡</mo><mi>x</mi>", r"\sin x"),
        ("<mi>Re</mi>", r"\mathrm{Re}"),
        ("<mo>{</mo><mi>x</mi><mo>}</mo>", r"\{x\}"),
    ],
)
def test_common_elements(markup: str, expected: str) -> None:
    assert mathml_tex(math(markup)) == expected


def test_whitespace_padded_tokens_are_trimmed() -> None:
    markup = "<msub> <mi>   Q   </mi> <mn>  3 </mn> </msub> <mo>  =  </mo> <mn> 4 </mn>"
    assert mathml_tex(math(markup)) == "Q_{3}=4"


def test_sums_limits_accents_fences_and_matrices() -> None:
    assert (
        mathml_tex(
            math(
                "<munderover><mo>∑</mo><mrow><mi>i</mi><mo>=</mo><mn>1</mn></mrow><mi>n</mi></munderover><msub><mi>x</mi><mi>i</mi></msub>"
            )
        )
        == r"\sum_{i=1}^{n}x_{i}"
    )
    assert mathml_tex(math("<mover><mi>x</mi><mo>¯</mo></mover>")) == r"\bar{x}"
    assert mathml_tex(math("<mover><mi>x</mi><mo>→</mo></mover>")) == r"\vec{x}"
    assert mathml_tex(math("<mfenced><mi>a</mi><mi>b</mi></mfenced>")) == "(a,b)"
    assert mathml_tex(math("<mfenced open='[' close=']'><mi>a</mi></mfenced>")) == "[a]"
    row = "<mtr><mtd><mn>{}</mn></mtd><mtd><mn>{}</mn></mtd></mtr>"
    table = f"<mtable>{row.format(1, 2)}{row.format(3, 4)}</mtable>"
    assert mathml_tex(math(table)) == r"\begin{matrix}1&2\\3&4\end{matrix}"


def test_the_first_child_of_semantics_is_the_formula() -> None:
    markup = "<semantics><mi>x</mi><annotation encoding='text/plain'>ex</annotation></semantics>"
    assert mathml_tex(math(markup)) == "x"


@pytest.mark.parametrize(
    "markup",
    [
        "<menclose notation='box'><mi>x</mi></menclose>",
        "<mi>a</mi><mo>+</mo><mmultiscripts><mi>b</mi></mmultiscripts>",
        "<mfrac><mi>a</mi><mfoo><mi>b</mi></mfoo></mfrac>",
        "<mrow><mi>a</mi><span>b</span></mrow>",
        "",
    ],
)
def test_one_unknown_element_gives_up_the_whole_formula(markup: str) -> None:
    assert mathml_tex(math(markup)) is None


def test_the_reader_writes_unannotated_mathml_as_tex() -> None:
    html = (
        "<p>Rate <math><mfrac><mi>a</mi><mi>b</mi></mfrac></math> and "
        "<math><msqrt><mi>n</mi></msqrt></math>.</p>"
    )
    assert html_markdown(html, "https://example.org/") == r"Rate $\frac{a}{b}$ and $\sqrt{n}$."
    block = "<math display='block'><mfrac><mn>1</mn><mn>2</mn></mfrac></math>"
    assert html_markdown(block, "https://example.org/") == "$$\n\\frac{1}{2}\n$$"


def test_a_formula_with_an_unknown_element_keeps_todays_reading() -> None:
    html = "<p>See <math><mi>a</mi><menclose><mi>b</mi></menclose></math>.</p>"
    assert html_markdown(html, "https://example.org/") == "See ab."
