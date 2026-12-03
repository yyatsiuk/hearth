"""Numeric facts keep their source label and unit within the passage budget."""

from hearth.answers.passages.select import select


def test_extracted_amount_answers_price_even_when_the_asked_currency_is_absent() -> None:
    template = "**Product** Parcel\n- **Price** {}\n- **SKU** 394\n\n*Product facts from JSON-LD.*"
    for price in ("KWD 0.750", "From 16.50", "0"):
        result = select(template.format(price), "Parcel price EGP", 1000)
        assert f"- **Price** {price}" in result.text
        assert result.absent.endswith('does not contain "EGP".')
        assert not select(template.format(price), "cost", 1000).absent
    denied = template.format("No identifiable price on this page.")
    assert select(denied, "Parcel price EGP", 1000).absent.endswith(
        'does not contain "EGP" and a price.'
    )


def test_selection_keeps_bold_label_and_split_range() -> None:
    page = (
        "## Key metrics\n\n**Market Capitalization**\n\n**$3.14 trillion**\n\n"
        "**52-Week Range**\n\n$23.42\n\n▼\n\n$56.78\n\n"
        "**Travel Range**\n\n400 miles\n\n"
        + "Other analysts discuss market capitalization and the 52-week range.\n\n"
        * 20
    )
    extract = select(page, "Market cap and 52-week range?", 190).text
    assert "**Market Capitalization**\n\n**$3.14 trillion**" in extract
    assert "**52-Week Range**\n\n$23.42\n\n▼\n\n$56.78" in extract


def test_price_question_keeps_each_sibling_plan_and_its_billing_unit() -> None:
    page = "# Plans\n\n" + "\n\n".join(
        f"### {name}\n\n{about}\n\n{price}\n\n{unit}\n\n- {filler}"
        for name, about, price, unit, filler in (
            ("Free", "For individuals.", "$0", "Free forever", "Personal projects. " * 35),
            (
                "Team",
                "For small teams.",
                "$12",
                "Per seat per month billed annually",
                "Unlimited projects. " * 35,
            ),
            (
                "Business",
                "For growing companies.",
                "$23",
                "Per seat per month billed annually",
                "Advanced controls. " * 35,
            ),
        )
    )
    extract = select(page, "plan names and prices per seat per month billed annually", 300).text
    for name, price in (("Free", "$0"), ("Team", "$12"), ("Business", "$23")):
        assert f"### {name}" in extract and price in extract
    assert extract.count("Per seat per month billed annually") == 2


def test_figure_caption_stays_with_its_data_labels() -> None:
    page = (
        "## Survey\n\nFigure 3: Satisfaction with city transport\n\n"
        "Diagram text: All respondents · Very satisfied · 32.1% · Neutral · 17.3%\n\n"
        + "Other city transport satisfaction questions use different samples.\n\n"
        * 20
    )
    extract = select(page, "city transport satisfaction figure", 160).text
    assert "Figure 3: Satisfaction with city transport\n\nDiagram text:" in extract
    assert "Very satisfied · 32.1%" in extract


def test_plain_labels_and_metric_headings_keep_their_measurements() -> None:
    page = (
        "## Overview\n\nMedian wait\n\n25%\n\n"
        "**Median latency**\n\n180\n\nmilliseconds\n\n"
        "### Monthly active users\n\n1.4 million\n\n"
        + "The other estimates use a smaller sample.\n\n"
        * 20
    )
    assert "Median wait\n\n25%" in select(page, "Median wait", 90).text
    assert "**Median latency**\n\n180\n\nmilliseconds" in select(page, "Median latency", 90).text
    assert (
        "### Monthly active users\n\n1.4 million" in select(page, "Monthly active users", 90).text
    )
