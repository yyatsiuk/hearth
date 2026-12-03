"""Pay as posted, the yearly comparison, and the words titles and features are matched on."""

from decimal import Decimal

import pytest

from hearth.offers.jobs.pay import meets, midpoint, parse_pay, top
from hearth.offers.jobs.pay_words import stated_pay
from hearth.offers.jobs.text import employer_key, shows, title_key, title_matches


@pytest.mark.parametrize(
    ("text", "low", "high", "period"),
    [
        ("$180,000 - $240,000 a year", "180000", "240000", "year"),
        ("$48.08 - $62.50 an hour", "48.08", "62.50", "hour"),
        ("173K-255K Annually", "173000", "255000", "year"),
        ("$144K - $190K/yr", "144000", "190000", "year"),
        ("$80/hr", "80", "80", "hour"),
        ("$200K - $250K/mo", "200000", "250000", "month"),
        ("$5,000 a month", "5000", "5000", "month"),
        ("From $95,000 a year", "95000", None, "year"),
        ("Up to $70 an hour", None, "70", "hour"),
    ],
)
def test_pay_keeps_the_posted_numbers_and_period(
    text: str, low: str | None, high: str | None, period: str
) -> None:
    pay = parse_pay(text)
    assert pay is not None
    assert pay.text == text
    assert pay.low == (Decimal(low) if low else None)
    assert pay.high == (Decimal(high) if high else None)
    assert pay.period == period


def test_starting_at_states_only_the_low_end() -> None:
    pay = parse_pay("Starting at $89,508 Per year (GS 13)")
    assert pay is not None and pay.low == Decimal(89508) and pay.high is None and pay.open_top


@pytest.mark.parametrize("text", ["Competitive salary", "Senior level", "401(k) matching", ""])
def test_text_without_an_amount_is_not_pay(text: str) -> None:
    assert parse_pay(text) is None


def test_hourly_pay_is_compared_at_2080_hours_a_year() -> None:
    hourly = parse_pay("$70 - $75 an hour")
    assert hourly is not None
    assert top(hourly) == Decimal(156000)
    assert midpoint(hourly) == Decimal(150800)
    assert meets(hourly, Decimal(150000)) is True
    assert meets(hourly, Decimal(160000)) is False


def test_the_floor_is_met_by_the_top_of_the_range_and_unknown_without_one() -> None:
    ranged = parse_pay("$120,000 - $160,000 a year")
    starting = parse_pay("Starting at $121,785 Per year (GS 13)")
    assert ranged is not None and starting is not None
    assert meets(ranged, Decimal(150000)) is True
    assert meets(starting, Decimal(100000)) is True
    # The top is not stated: a floor above the low end cannot be settled.
    assert meets(starting, Decimal(150000)) is None
    assert midpoint(starting) is None
    assert meets(None, Decimal(1)) is None


def test_pay_in_free_text_takes_the_stated_range() -> None:
    text = "Benefits are great.\nThe annual base salary for this role is $212,000 - $280,000 USD."
    pay = stated_pay(text)
    assert pay is not None and (pay.low, pay.high) == (Decimal(212000), Decimal(280000))
    assert stated_pay("We raised $50M in 2024 and have 401(k).") is None


def test_titles_match_every_query_word_with_common_spellings() -> None:
    assert title_matches("senior backend engineer", "Senior Software Engineer, Back-End")
    assert title_matches("senior backend engineer", "Sr. Backend Engineer - Commerce")
    assert not title_matches("senior backend engineer", "Backend Engineer")
    assert title_matches("IT specialist", "INFORMATION TECHNOLOGY SPECIALIST (INFOSEC)")
    assert title_matches("IT specialist", "IT Cybersecurity Specialist")
    assert not title_matches("IT specialist", "Courtroom Technology Specialist")


def test_features_are_whole_words_or_phrases() -> None:
    assert shows("AI", ("Senior AI Backend Engineer",))
    assert not shows("AI", ("ClearAI Platform Engineer", "Shanghai office"))
    assert shows("new grad", ("Software Engineer, New Grad 2027",))
    assert shows("2210", ("series 2210",))
    assert not shows("staff", ("Senior Software Engineer",))


def test_keys_fold_punctuation_suffixes_and_abbreviations() -> None:
    assert employer_key("Kestrel Analytics, PBC") == employer_key("kestrel analytics")
    assert employer_key("Gamma Inc.") == "gamma"
    assert title_key("Senior Software Engineer, Backend") == title_key(
        "Sr. Software Engineer - Backend"
    )
