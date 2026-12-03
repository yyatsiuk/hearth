import pytest

from hearth.engine.detect.checks import with_unlock_hint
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


def test_a_welcome_heading_alone_is_not_a_visitor_check() -> None:
    doc = reading("<h1>Welcome to the shop</h1>" + FORM)
    assert doc.status == "error" and doc.block and doc.block.kind == "not_rendered"


def test_http_rate_limit_with_check_controls_still_means_wait() -> None:
    doc = reading(PROMPT + FORM, 429)
    assert doc.block and doc.block.kind == "http_429"


@pytest.mark.parametrize(
    "body",
    [
        '<h2>Are you a robot?</h2><label>No <input type="checkbox"></label>',
        "<form><p>Are you a robot?</p><button>Yes</button><button>No</button></form>",
        '<form><p>Are you a robot?</p><label>Yes<input type="radio" name="r"></label>'
        '<label>No<input type="radio" name="r"></label></form>',
    ],
)
def test_standalone_robot_question_offers_a_human_next_step(body: str) -> None:
    doc = with_unlock_hint(reading(body), URL)
    assert doc.status == "blocked" and doc.block and doc.block.kind == "waf_generic"
    assert f"hearth unlock {URL}" in doc.block.suggestion and not doc.markdown


@pytest.mark.parametrize(
    "body",
    [
        "<form>Do you want a receipt? <button>Yes</button><button>No</button></form>",
        "<form>Are you a robot? <label>Describe your project <textarea></textarea></label></form>",
        '<main><h1>Quiz</h1>Are you a robot? <label>No<input type="checkbox"></label></main>',
        '<article>Are you a robot? <label>No<input type="checkbox"></label></article>',
        "<p>Are you a robot?</p><p>No</p>",
    ],
)
def test_robot_words_or_short_forms_alone_are_readable(body: str) -> None:
    assert reading(body).ok
