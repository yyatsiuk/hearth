"""Pay a posting's own words state, and how a range that starts below the floor is told."""

import json
from decimal import Decimal

import pytest
from tests.unit.jobs.fixtures import STAMP

from hearth.cars.contracts import ReadTarget
from hearth.cars.source_reads import REDIRECT_LEFT
from hearth.jobs.pay import parse_pay, starts_below
from hearth.jobs.pay_words import stated_pay
from hearth.jobs.posting_pay import pay_from, why_not
from hearth.models import BlockInfo, Document


@pytest.mark.parametrize(
    ("text", "low", "high", "period"),
    [
        (
            "Benefits.\nThe annual US base salary range for this role is $224,000 - $336,000.",
            "224000",
            "336000",
            "year",
        ),
        ("Local Pay Range $180,500\u2014$203,025 USD", "180500", "203025", "year"),
        ("Hourly pay: $25.00 - $32.50 for this role.", "25.00", "32.50", "hour"),
        ("The U.S. base pay range is $150K to $190K.", "150000", "190000", "year"),
        ("The pay for this position is $45 per hour.", "45", "45", "hour"),
        ("Compensation: $264K \u2013 $330K \u2022 Offers Equity", "264000", "330000", "year"),
    ],
)
def test_pay_words_state_a_range_or_an_amount_with_its_period(
    text: str, low: str, high: str, period: str
) -> None:
    pay = stated_pay(text)
    assert pay is not None
    assert (pay.low, pay.high, pay.period) == (Decimal(low), Decimal(high), period)


@pytest.mark.parametrize(
    "text",
    [
        "A learning budget of $1,500 annually.",
        "401(k) match on 6% of earnings (up to $1,500 annually).",
        "A $3,000 sign-on bonus per year of service.",
        "We raised $580 million and the salary is competitive.",
        "Salary range: $20 - $30.",  # small figures without a period
        "Base salary $90,000.",  # one figure without a period
        "",
    ],
)
def test_words_that_do_not_state_pay_give_none(text: str) -> None:
    assert stated_pay(text) is None


def test_other_currencies_are_kept_and_a_stipend_beside_the_salary_is_skipped() -> None:
    pay = stated_pay("Learning stipend $1,000 a year; the base salary is $140,000 - $170,000 CAD.")
    assert pay is not None and pay.currency == "CAD" and pay.low == Decimal(140000)


def test_a_range_that_starts_below_the_floor_says_where_it_starts() -> None:
    wide, whole = parse_pay("$120,000 - $180,000 a year"), parse_pay("$160,000 - $180,000 a year")
    hourly = parse_pay("$45 - $80 an hour")
    floor = Decimal(150000)
    assert starts_below(wide, floor) == Decimal(120000)
    assert starts_below(whole, floor) is None
    assert starts_below(hourly, floor) == Decimal(93600)
    assert starts_below(parse_pay("$100,000 - $140,000 a year"), floor) is None  # below: out


def test_a_greenhouse_record_states_pay_in_cents_or_in_its_escaped_content() -> None:
    url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1?pay_transparency=true"
    target = ReadTarget(source="greenhouse_posting", url=url, role="detail")

    def record(body: dict[str, object]) -> Document:
        text = json.dumps(body)
        return Document(
            url=url,
            final_url=url,
            status="ok",
            markdown=text,
            content_type="json",
            fetched_at=STAMP,
        )

    ranged = {
        "pay_input_ranges": [
            {
                "min_cents": 32000000,
                "max_cents": 48500000,
                "currency_type": "USD",
                "title": "Annual Salary:",
            }
        ]
    }
    pay = pay_from(target, record(ranged))
    assert pay is not None and (pay.low, pay.high, pay.period) == (320000, 485000, "year")
    assert pay.text == "$320,000 - $485,000 a year"
    escaped = "&lt;p&gt;The base salary range is $150,000 &amp;mdash; $190,000.&lt;/p&gt;"
    described = pay_from(target, record({"content": escaped, "pay_input_ranges": []}))
    assert described is not None and described.high == Decimal(190000)
    assert pay_from(target, record({"content": "&lt;p&gt;About us.&lt;/p&gt;"})) is None


def test_figures_under_a_short_pay_label_on_the_line_above_are_pay() -> None:
    # Airbnb's posting pages (2026-11-26): the label and the range are separate lines.
    text = (
        "This role may also be eligible for bonus, equity, benefits.\n\nPay Range\n\n"
        "$212,000—$265,000 USD\n\n**Reasonable Accommodations:** We are committed"
    )
    pay = stated_pay(text)
    assert pay is not None and (pay.low, pay.high, pay.currency) == (212000, 265000, "USD")
    sentence = "We offer a generous package and many perks to every member of our team.\n\n"
    assert stated_pay(sentence + "$212,000 - $265,000 USD") is None
    assert stated_pay("Signing bonus\n\n$10,000 - $20,000") is None


def test_a_posting_page_that_gave_no_pay_says_why_in_a_few_words() -> None:
    url = "https://careers.example.com/jobs/1"
    target = ReadTarget(source="posting_page", url=url, role="detail")

    def doc(**fields: object) -> Document:
        values: dict[str, object] = {"url": url, "final_url": url, "fetched_at": STAMP}
        return Document.model_validate({**values, **fields})

    timeout = BlockInfo(kind="timeout", evidence="t", suggestion="s")
    wall = BlockInfo(kind="cloudflare_challenge", evidence="c", suggestion="s")
    assert (
        why_not(target, doc(status="error", error=REDIRECT_LEFT), "Engineer")
        == "redirected off the site"
    )
    assert why_not(target, doc(status="error", block=timeout), "Engineer") == "timeout"
    assert (
        why_not(target, doc(status="blocked", http_status=403, block=wall), "Engineer") == "refused"
    )
    shell = doc(status="ok", markdown="Loading careers", content_type="html")
    assert why_not(target, shell, "Staff Software Engineer") == "the employer's page is an app"
    page = doc(status="ok", markdown="Staff Software Engineer. " * 80, content_type="html")
    assert why_not(target, page, "Staff Software Engineer") is None
