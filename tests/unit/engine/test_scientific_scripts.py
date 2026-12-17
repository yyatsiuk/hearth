"""Scientific inline markup survives the page, paper and Markdown readers."""

from collections.abc import Callable

import pytest

from hearth.engine.adapters.arxiv import _full_text
from hearth.engine.adapters.readme_html import readme_markdown
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.html import html_markdown, html_tree
from hearth.models import ScrapeOptions

BASE = "https://example.org/paper"


@pytest.mark.parametrize("reader", [html_markdown, _full_text])
def test_numeric_and_compound_scripts_keep_their_scope(reader: Callable[[str, str], str]) -> None:
    html = (
        '<p>10<sup class="ltx_sup"><span>\u22124</span></sup> of CO<sub>2</sub> '
        "and H<sub>2</sub>O. Plain CH4 stays. 10<sup>-0.5</sup>, "
        "x<sup>n+1</sup>, K<sub>zz</sub>, cm<sup>2</sup> s<sup>-1</sup>.</p>"
    )
    assert reader(html, BASE) == (
        "10⁻⁴ of CO₂ and H₂O. Plain CH4 stays. 10<sup>-0.5</sup>, "
        "x<sup>n+1</sup>, K<sub>zz</sub>, cm² s⁻¹."
    )


def test_mathml_scripts_with_and_without_author_tex() -> None:
    html = (
        "<math><msubsup>\n <mi>v</mi> <mn>2</mn> <mrow><mi>k</mi><mo>+</mo><mn>1</mn>"
        "</mrow></msubsup></math>, "
        "<math alttext='10^{3}'><msup><mn>10</mn><mn>3</mn></msup></math>, "
        "<math><semantics><msub><mi>K</mi><mi>zz</mi></msub>"
        "<annotation encoding='text/plain'>Kzz</annotation></semantics></math>, "
        "<math><semantics><msub><mi>a</mi><mi>i</mi></msub>"
        "<annotation encoding='application/x-tex'>a_{i}</annotation></semantics></math>"
    )
    assert html_markdown(html, BASE) == "v₂<sup>k+1</sup>, 10³, K<sub>zz</sub>, a<sub>i</sub>"


def test_note_links_and_labels_remain_notes_with_links_disabled() -> None:
    html = (
        '<p>one<sup><a href="#fn1">1</a></sup>, two<a href="#fn2"><sup>2</sup></a>, '
        'three<sup>[3]</sup>, four<sup class="ltx_note_mark">4</sup>, '
        'symbol<sup role="doc-noteref">†</sup>, square x<sup>2</sup>, '
        'adjoint H<sup>†</sup>, dual V<sup>*</sup>, p<a href="#t004fn006"><sup>*</sup></a>, '
        'note<a href="#t004fn007"><b><sup>1</sup></b></a>, '
        '<a href="#section">x<sup>2</sup></a>, help<a href="/docs"><sup>?</sup></a>, '
        'source<sup><a href="/paper">9</a></sup>.</p>'
    )
    tree = html_tree(html, BASE)
    assert to_markdown(tree, ScrapeOptions(include_links=False)) == (
        r"one\[1\], two\[2\], three\[3\], four\[4\], symbol†, square x², "
        r"adjoint H<sup>†</sup>, dual V<sup>\*</sup>, p\*, note**\[1\]**, x², help?, source\[9\]."
    )
    linked = to_markdown(tree)
    assert f"({BASE}#fn1)" in linked and f"({BASE}#fn2)" in linked


def test_inline_readme_math_is_rendered_without_touching_markdown_or_code() -> None:
    md = (
        "**Inputs** H<sub>2</sub>O, 10<sup>-3</sup> and "
        "<math><msup><mi>x</mi><mn>2</mn></msup></math>. See <sup>[1]</sup>. "
        "Write `x<sup>2</sup>` literally. Ref<a href='#fn2'><i><sup>2</sup></i></a>."
    )
    assert readme_markdown(md, BASE, include_images=False) == (
        r"**Inputs** H₂O, 10⁻³ and x². See \[1\]. Write `x<sup>2</sup>` literally. "
        r"Ref[*\[2\]*](#fn2)."
    )


def test_script_elements_in_code_survive_but_literal_code_is_untouched() -> None:
    html = "<p><code>T<sub>2</sub></code></p><pre>q<sup>n-1</sup> &lt;sup&gt;2&lt;/sup&gt;</pre>"
    assert html_markdown(html, BASE) == "`T₂`\n\n```\nq<sup>n-1</sup> <sup>2</sup>\n```"


def test_unlinked_note_calls_match_numbered_definitions_and_keep_emphasis() -> None:
    html = (
        "<p>A sample<sup><strong>1</strong></sup> gives x<sup>1</sup>.</p>"
        "<hr><sub>1. See the separate technical note.</sub>"
        "<table><tr><td>Model 5<sup>2</sup></td></tr></table>"
        "<p><em><sup>2 Model limits apply across versions.</sup></em></p>"
    )
    md = html_markdown(html, BASE)
    assert r"sample\[**1**\] gives x¹" in md and r"Model 5\[2\]" in md
    assert "1. See" in md or r"1\. See" in md


def test_mixed_equation_row_keeps_every_operand() -> None:
    html = (
        '<table class="ltx_eqn_table"><tr><td><math alttext="a=b"></math> and '
        "<math><msup><mi>x</mi><mi>k</mi></msup></math></td>"
        '<td class="ltx_eqn_eqno">(1)</td></tr></table>'
    )
    assert html_markdown(html, BASE) == "$a=b$ and $x^{k}$ (1)"


def test_simple_atom_inside_authored_display_equation_stays_tex() -> None:
    html = (
        '<table class="ltx_equation"><tr><td><math alttext="x^2"></math>'
        '<math alttext="+y=z"></math></td></tr></table>'
    )
    assert html_markdown(html, BASE) == "$$\nx^2 +y=z\n$$"


def test_unit_powers_survive_near_a_table_note_with_the_same_number() -> None:
    html = (
        "<table><tr><th>Limit<sup>2</sup></th><td>Atlas 5<sup>2</sup></td><td>cm<sup>2</sup></td>"
        "<td>10<sup>2</sup></td></tr></table>"
        "<p><sup>2 Atlas limits apply across versions.</sup></p>"
    )
    md = html_markdown(html, BASE)
    assert r"Limit\[2\]" in md and r"Atlas 5\[2\]" in md and "cm²" in md and "10²" in md


def test_compound_mathml_operands_keep_their_structure() -> None:
    html = (
        "<math><msup><mstyle><mrow><mi>a</mi><mo>+</mo><mi>b</mi></mrow></mstyle>"
        "<mn>2</mn></msup></math>, "
        "<math><msup><mn>10</mn><mfrac><mn>1</mn><mn>2</mn></mfrac></msup></math>"
    )
    # A base or exponent that is more than a simple atom is written as TeX from the MathML tree.
    assert html_markdown(html, BASE) == r"${a+b}^{2}$, $10^{\frac{1}{2}}$"


def test_currency_decimals_keep_the_price_contiguous() -> None:
    html = "<p>Pay $<b>1,399</b><sup>.99</sup>. Then compute 10<sup>.99</sup>.</p>"
    assert html_markdown(html, BASE) == "Pay $**1,399**.99. Then compute 10<sup>.99</sup>."
