"""Pay as a posting states it: a range by place, a ceiling apart, the body over a site's chip."""

from decimal import Decimal

from hearth.offers.jobs.pay_words import statements
from hearth.offers.jobs.ranges import body_text, for_place

# Synthetic text in the shapes read on 2026-11-26 (Microsoft, Expedia, an electrician).
_BY_PLACE = (
    "Software Engineering IC4 - The typical base pay range for this role across the U.S. is "
    "USD $100,000 - $200,000 per year. There is a different range applicable to specific work "
    "locations, within the San Francisco Bay area and New York City metropolitan area, and the "
    "base pay range for this role in those locations is USD $130,000 - $230,000 per year."
)
_CEILING = (
    "The total cash range for this position in Seattle is $150,000.00 to $210,000.00. "
    "Employees in this role have the potential to increase their pay up to $250,000.00, "
    "which is the top of the range, based on sustained performance."
)


def test_a_us_range_and_a_metro_range_are_kept_apart_and_the_place_picks_one() -> None:
    redmond = for_place(_BY_PLACE, (("Redmond", "WA"),), None)
    assert redmond is not None and (redmond.low, redmond.high) == (100000, 200000)
    assert redmond.from_posting and not redmond.several
    sf = for_place(_BY_PLACE, (("San Francisco", "CA"),), None)
    assert sf is not None and (sf.low, sf.high) == (130000, 230000)
    both = for_place(_BY_PLACE, (("San Francisco", "CA"), ("Seattle", "WA")), None)
    assert both is not None and both.low is None and len(both.several) == 2
    assert "$100,000 - $200,000 a year" in both.several[0]


def test_a_ceiling_is_its_own_value_never_the_top_of_the_range() -> None:
    kinds = [(s.pay.low, s.pay.high, s.ceiling) for s in statements(_CEILING)]
    assert kinds == [(150000, 210000, False), (None, 250000, True)]
    seattle = for_place(_CEILING, (("Seattle", "WA"),), None)
    assert seattle is not None and seattle.high == Decimal(210000)
    assert seattle.ceiling == "up to $250,000 a year"
    alone = for_place("Local contract pay in the area ranges up to $71/hr by shift.", (), None)
    assert alone is not None and alone.low is None and alone.ceiling == "up to $71 an hour"


def test_a_bare_range_with_its_period_is_pay_and_benefits_are_not() -> None:
    text = "### What we offer:\n\n- **$38\u2013$70/hr**\n\nDOE\n\n- **$150+/day per diem**"
    pay = for_place(text, (("Phoenix", "AZ"),), None)
    assert pay is not None and (pay.low, pay.high, pay.period) == (38, 70, "hour")
    assert for_place("Earn up to $850 for each referral.", (), None) is None


def test_a_job_site_page_body_leaves_out_the_chip_and_other_jobs() -> None:
    page = (
        "# Senior Software Engineer\n## Job Details\n- $100,000 - $230,000 a year\n"
        "## Full Job Description\nWe build things. " + _BY_PLACE + "\n"
        "### Our Most Similar Jobs\n- [Other](https://example.com)\n  $90,000 - $95,000 a year\n"
    )
    body = body_text("posting_page", "https://www.simplyhired.com/job/abc", page)
    assert "We build things" in body and "Job Details" not in body and "$90,000" not in body
    assert body_text("posting_page", "https://careers.example.com/1", "whole page") == "whole page"
