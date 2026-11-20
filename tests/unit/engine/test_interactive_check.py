import pytest

from hearth.engine.checks import with_unlock_hint
from tests.support.shop_page import FORM, PROMPT, URL, reading


def test_one_button_check_gets_the_human_next_step() -> None:
    doc = with_unlock_hint(reading("<title>Store</title>" + PROMPT + FORM), URL)
    assert doc.status == "blocked" and doc.block
    assert doc.block.kind == "waf_generic"
    assert "button" in doc.block.evidence and "form" in doc.block.evidence
    assert f"hearth unlock {URL}" in doc.block.suggestion
    assert doc.markdown == "" and doc.stats.words == 0


@pytest.mark.parametrize(
    "body",
    [
        PROMPT + FORM.replace("/visitor/challenge", "/go"),
        "<title>Cookie preferences</title>"
        + PROMPT
        + FORM.replace("/visitor/challenge", "/consent"),
        "<h1>Welcome to the shop</h1>" + FORM,
        PROMPT + FORM.replace("<form ", "<form hidden "),
        PROMPT + FORM.replace('type="hidden"', 'type="text"'),
        "<article><h1>How to recognize a security check</h1><p>A sample form follows.</p>"
        + PROMPT
        + FORM
        + "</article>",
        "<h1>Payment options</h1>"
        + PROMPT
        + FORM.replace("/visitor/challenge", "/pay?next=/challenge"),
    ],
)
def test_a_short_page_with_a_button_can_be_read(body: str) -> None:
    assert reading(body).ok


def test_http_rate_limit_with_check_controls_still_means_wait() -> None:
    doc = reading(PROMPT + FORM, 429)
    assert doc.block and doc.block.kind == "http_429"
