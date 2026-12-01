"""Mixed README Markdown keeps the HTML context that identifies a script."""

import pytest

from hearth.engine.adapters.readme_html import readme_markdown


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "**Math:** <var>2<sup>nd</sup></var>, <span class='math'>3<sup>rd</sup></span>.",
            "**Math:** 2<sup>nd</sup>, 3<sup>rd</sup>.",
        ),
        (
            "Order <span lang='it'>3<i><sup>a</sup></i></span>, then 3<sup>a</sup>.",
            "Order 3*a*, then 3<sup>a</sup>.",
        ),
        (
            "Pay $5<a href='#n99'><sup>99</sup></a>; see <a href='#x'>x<sup>2</sup></a>.",
            r"Pay $5[\[99\]](#n99); see [x²](#x).",
        ),
        ("two<sup> first three words </sup>continue", "two first three words continue"),
        (
            "Pay **$5**<sup>99</sup> or $<strong>6</strong><sup>05</sup>.",
            "Pay **$5**.99 or $**6**.05.",
        ),
        (
            "Term 2<sup>e</sup> + x; fee $5<br><sup>99</sup> people attended.",
            "Term 2<sup>e</sup> + x; fee $5\n⁹⁹ people attended.",
        ),
    ],
)
def test_inline_readme_scripts_keep_their_surroundings(source: str, expected: str) -> None:
    result = readme_markdown(source, "https://example.org/README.md", include_images=False)
    assert result == expected
