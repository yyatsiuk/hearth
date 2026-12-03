import pytest

from hearth.engine.detect.verdict import detect


@pytest.mark.parametrize("separator", [" ", " \n          "])
def test_named_subscription_prompt_warns_about_partial_content(separator: str) -> None:
    verdict = detect(
        200,
        {},
        "https://example.com/story",
        "Public article preview",
        "Visible article preview. " * 100
        + f"Subscribe to Example Daily{separator}to continue reading.",
        "article",
    )
    assert verdict.status == "ok"
    assert "possible_paywall" in verdict.warnings


def test_a_paywall_class_on_a_complete_page_is_not_a_wall() -> None:
    # stockanalysis.com transcripts: 1,500-9,000 words with a "paywall" class in the markup.
    verdict = detect(
        200,
        {},
        "https://example.com/transcript",
        "Q3 Earnings Call Transcript",
        "Operator remarks and answers. " * 400,
        "article paywall-container",
    )
    assert "possible_paywall" not in verdict.warnings


def test_a_short_page_with_a_paywall_class_warns() -> None:
    # finance.yahoo.com premium transcripts: a 200-word teaser and an upgrade prompt.
    verdict = detect(
        200,
        {},
        "https://example.com/transcript",
        "Q1 Earnings Call Transcript",
        "A teaser paragraph about the call. " * 30,
        "article paywall-container",
    )
    assert "possible_paywall" in verdict.warnings


def test_subscription_mention_without_a_reading_requirement_is_not_a_wall() -> None:
    verdict = detect(
        200,
        {},
        "https://example.com/story",
        "Public article",
        "Subscribe to Example Daily. Learn where to continue reading about the topic.",
        "article",
    )
    assert "possible_paywall" not in verdict.warnings
