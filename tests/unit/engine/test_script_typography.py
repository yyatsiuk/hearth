"""Only meaningful script positioning belongs in the scientific reading."""

from datetime import UTC, datetime

import pytest

from hearth.engine.adapters.common import html_markdown
from hearth.engine.adapters.readme_html import readme_markdown
from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import ScrapeOptions

BASE = "https://example.org/article"


@pytest.mark.parametrize(
    ("markup", "expected"),
    [
        ("1<sup>st</sup>, 2<sup>nd</sup>, 3<sup>rd</sup>, 4<sup>th</sup>", "1st, 2nd, 3rd, 4th"),
        ("1<sup>er</sup>, 1<sup>re</sup>, 21<sup>e</sup>, 2<sup>ème</sup>", "1er, 1re, 21e, 2ème"),
        (
            "M<sup>lle</sup> Dupont, N<sup>o</sup> 5, D<sup>r</sup> Smith",
            "Mlle Dupont, No 5, Dr Smith",
        ),
        (
            "2<sup>n</sup>, x<sup>n</sup>, e<sup>x</sup>, Q<sup>xy</sup>",
            "2<sup>n</sup>, x<sup>n</sup>, e<sup>x</sup>, Q<sup>xy</sup>",
        ),
        (
            "<sup>Thanks to all our sponsors for their support</sup>",
            "Thanks to all our sponsors for their support",
        ),
        (
            "Heading<br><sub>Image credit: <i>Example Agency</i><br>Used with permission.</sub>",
            "Heading\nImage credit: *Example Agency*\nUsed with permission.",
        ),
        ("Brand<sup>TM</sup>, Name<sup>SM</sup>, Logo<sup>®</sup>", "Brand™, Name℠, Logo®"),
        (
            "word<sup>*</sup>, note<sup>†</sup>, note<sup>‡</sup>, note<sup>§</sup>",
            r"word\*, note†, note‡, note§",
        ),
        ("$5<sup>99</sup>, €12<sup>05</sup>, GBP 2<sup>00</sup>", "$5.99, €12.05, GBP 2.00"),
        ("$5<sup>.99</sup>, 5<sup>99</sup>, $5 + 2<sup>99</sup>", "$5.99, 5⁹⁹, $5 + 2⁹⁹"),
        ("<span>1</span><i><sup>st</sup></i><br>2<sup>nd</sup>", "1*st*\n2nd"),
        ("<math><msup><mn>2</mn><mi>nd</mi></msup></math>", "2<sup>nd</sup>"),
        ("<span lang='nl'>8<sup>ste</sup>, 2<sup>de</sup></span>", "8ste, 2de"),
        ("<span lang='fr-CA'>XX<sup>e</sup>, 2<sup>ds</sup></span>", "XXe, 2ds"),
        ("2.<sup>as</sup>, 4<sup>º</sup>, 1<sup>ª</sup>", r"2\.as, 4º, 1ª"),
        ("11-<sup>го</sup>, 8<sup>-му</sup>, 90-<sup>х</sup>", "11-го, 8-му, 90-х"),  # noqa: RUF001
        ("<span lang='de'>4<sup>.</sup></span>, 第4, <span lang='pl'>4.</span>", r"4., 第4, 4\."),
        ("<span lang='pt'>3<sup>a</sup></span>, 3<sup>a</sup>", "3a, 3<sup>a</sup>"),
        (
            "<var>2<sup>nd</sup></var>, X<sup>e</sup>, CO2<sup>e</sup>",
            "2<sup>nd</sup>, X<sup>e</sup>, CO2<sup>e</sup>",
        ),
        ("R<sub>(<i>q</i> + 3<i>v</i> \u2212 7)/5</sub>", "R<sub>(*q* \\+ 3*v* \u2212 7)/5</sub>"),
        (
            "y<sup>i + j + k</sup>, A<sub>two words</sub>",
            "y<sup>i + j + k</sup>, A<sub>two words</sub>",
        ),
        ("Acme<sup><a href='/mark'>TM</a></sup>", "Acme[TM](https://example.org/mark)"),
        ("$5<sup><a href='#fn99'>99</a></sup>", r"$5\[[99](https://example.org/article#fn99)\]"),
        ("€5<sup>,05</sup>, £1,000<sup>09</sup>, $5.20<sup>10</sup>", "€5,05, £1,000.09, $5.20¹⁰"),
        ("1<sup>ère</sup> édition. Voir la note.<sup>‡</sup>", "1ère édition. Voir la note.‡"),
        (
            "A<sub>q - v - r</sub> x<sup>log n + k</sup>",
            "A<sub>q - v - r</sub> x<sup>log n + k</sup>",
        ),
        ("f = D<sup>r</sup> + 2<sup>e</sup>", "f = D<sup>r</sup> \\+ 2<sup>e</sup>"),
        ("2<sup>e</sup> + 1", "2<sup>e</sup> \\+ 1"),
        ("<span class='math'>D<sup>r</sup>2<sup>nd</sup></span>", "D<sup>r</sup>2<sup>nd</sup>"),
        (
            "<sub>Terms/conditions may apply</sub><br><sup>© 2026 Example Corp.</sup>",
            "Terms/conditions may apply\n© 2026 Example Corp.",
        ),
    ],
)
def test_styled_text_and_semantic_scripts(markup: str, expected: str) -> None:
    assert html_markdown("<p>" + markup + "</p>", BASE) == expected


def test_inline_readme_script_uses_its_preceding_text() -> None:
    text = "Edition 21<sup>st</sup>, M<sup>lle</sup>, $5<sup>99</sup>, x<sup>n</sup>."
    assert (
        readme_markdown(text, BASE, include_images=False)
        == "Edition 21st, Mlle, $5.99, x<sup>n</sup>."
    )


def test_article_uses_the_page_language_after_distillation() -> None:
    html = (
        "<html lang='it'><body><article><h1>Articolo</h1>"
        "<p>Edizione 3<sup>a</sup>.</p></article></body></html>"
    )
    raw = RawResource(
        BASE, BASE, 200, {"content-type": "text/html"}, html.encode(), datetime.now(UTC)
    )
    doc = from_snapshot(layout_free_snapshot(raw), ScrapeOptions())
    assert "Edizione 3a." in doc.markdown
