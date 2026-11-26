"""Synthetic US offer cards. None of the dollar amounts are live offers."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.cars.contracts import CarQuery, Ref
from hearth.cars.manufacturers.offers import subaru, tesla

_TESLA = Ref(
    source="tesla",
    url="https://www.tesla.com/current-offers",
    read_at=datetime(2026, 11, 26, 1, tzinfo=UTC),  # November 25 Pacific
    locator="page",
)
_SUBARU = _TESLA.model_copy(
    update={"source": "subaru", "url": "https://www.subaru.com/special-offers.html"}
)
_MODEL3 = CarQuery(
    kind="value", make="Tesla", model="Model 3", trim="Performance", topic="incentives"
)
_SOLTERRA = CarQuery(
    kind="value",
    make="Subaru",
    model="Solterra",
    trim="Premium",
    zip="00000",
    years=(2026, 2026),
    topic="incentives",
)
_RATES = """# Financing offers
## Model 3 Performance
1.99% APR financing[^6]
## Model 3 Long Range
3.25% APR financing[^7]
## Financing details
[^7]: For well-qualified buyers with 12% down for 36 months.
[^6]: For buyers with excellent credit. Minimum 5% down for up to 72 months.
    Available for orders placed on or after November 23, 2026.
"""


def test_finance_footnote_binds_credit_down_term_start_and_does_not_invent_end() -> None:
    (row,) = tesla(_MODEL3, _TESLA, _RATES).rows
    facts = {c.field: c.value for c in row.claims}
    assert (
        facts.items()
        >= {
            "apr_pct": Decimal("1.99"),
            "trim": "Performance",
            "max_term_months": 72,
            "min_down_pct": 5,
            "orders_from": "2026-11-23",
            "credit_tier": "excellent credit",
        }.items()
    )
    assert "expires_on" not in facts
    for c in row.claims:
        assert all(r.url == _TESLA.url and r.read_at == _TESLA.read_at for r in c.refs)
        if c.field in {"credit_tier", "max_term_months", "orders_from"}:
            assert "6" in c.refs[0].locator


@pytest.mark.parametrize(
    "changed",
    [
        _RATES.replace("November 23", "November 26"),
        _RATES.replace("on or after November 23", "by November 23"),
        _RATES.replace("[^6]:", "[^8]:"),
        _RATES.replace("[^7]:", "[^6]:"),
        _RATES.replace("[^6]: For buyers", "[^6]: Model 3 Long Range only. For buyers"),
        _RATES.replace("Model 3 Performance\n", "Model 3 Performance Plus\n"),
        _RATES.replace("Model 3 Performance\n", "Model 3 Performance\n## Other vehicles\n"),
    ],
)
def test_unresolved_or_inapplicable_rate_is_withheld(changed: str) -> None:
    result = tesla(_MODEL3, _TESLA, changed)
    assert not result.rows
    assert result.coverage[0].reason


_SUBARU_OFFERS = """# Offers close to 00000
## 2026 Solterra Premium
Finance at 0% APR for 48 months.
Lease for $309/month for 30 months, with $1,299 due at signing.
MSRP: $45,100
$900 loyalty cash for current Subaru owners.
## 2026 Solterra Touring
Finance at 2.99% APR for 72 months.
"""


def test_zip_bound_cash_finance_and_lease_keep_distinct_bases() -> None:
    result = subaru(_SOLTERRA, _SUBARU, _SUBARU_OFFERS)
    assert len(result.rows) == 3
    assert len({r.key for r in result.rows}) == 3
    facts = {c.field: c.value for row in result.rows for c in row.claims}
    assert (
        facts.items()
        >= {
            "zip": "00000",
            "apr_pct": 0,
            "lease_monthly_usd": 309,
            "due_at_signing_usd": 1299,
            "cash_incentive_usd": 900,
            "eligibility": "current Subaru owners",
        }.items()
    )
    for row in result.rows:
        fields = {c.field: c.value for c in row.claims}
        assert fields["trim"] == "Premium"
        assert fields["year"] == 2026
        if "apr_pct" in fields:
            assert fields["term_months"] == 48
            assert "lease_monthly_usd" not in fields
        if "lease_monthly_usd" in fields:
            assert fields["term_months"] == 30
            assert 45100 not in fields.values()


@pytest.mark.parametrize(
    "display",
    ["Offers close to 98101", "Offers in your area", "[Offers](https://www.subaru.com/?zip=00000)"],
)
def test_advertised_origin_required_even_when_zip_is_in_link(display: str) -> None:
    result = subaru(_SOLTERRA, _SUBARU, _SUBARU_OFFERS.replace("Offers close to 00000", display))
    assert not result.rows
    assert "zip" in result.coverage[0].reason.lower()


@pytest.mark.parametrize(
    "other",
    [
        "2026 Solterra Premium Plus\n2.9% APR for 24 months",
        "2.9% APR for 24 months on the 2026 Solterra Touring",
        "2.9% APR for 24 months, excluding the 2026 Solterra Premium",
        "Expired offer: 2.9% APR for 24 months",
        "~~2.9% APR for 24 months~~",
    ],
)
def test_other_or_discontinued_offer_is_not_inherited(other: str) -> None:
    page = f"# Offers close to 00000\n## 2026 Solterra Premium\n{other}"
    assert not subaru(_SOLTERRA, _SUBARU, page).rows


def test_model_and_terms_can_share_a_card_heading() -> None:
    offers = """# Offers near 00000
## 2026 Subaru Solterra Touring: 5.5% APR for 60 months.
## 2026 Subaru Solterra Premium: as low as 0.9% APR for 48 months.
Offer ends on December 1, 2026. Open to well-qualified buyers.
"""
    (row,) = subaru(_SOLTERRA, _SUBARU, offers).rows
    facts = {c.field: c for c in row.claims}
    assert facts["apr_pct"].value == Decimal("0.9")
    assert "as low as" in (facts["apr_pct"].qualifier or "")
    assert facts["expires_on"].value == "2026-12-01"
    assert facts["credit_tier"].value == "well-qualified buyers"


def test_regional_offer_in_a_neighboring_card_cannot_anchor_this_offer() -> None:
    page = """## 2026 Solterra Premium
Finance at 0% APR for 48 months.
## 2026 Solterra Touring
Offers near 00000
Finance at 1% APR for 60 months.
"""
    assert not subaru(_SOLTERRA, _SUBARU, page).rows


def test_effective_window_above_both_cards_limits_them_both() -> None:
    page = """# Tesla offers valid through November 20, 2026.
## Model 3 Performance
Get 0.9% APR financing for 48 months.
## Model 3 Long Range
Get 1.5% APR financing for 60 months.
"""
    assert not tesla(_MODEL3, _TESLA, page).rows


def test_linked_terms_can_restrict_the_displayed_region() -> None:
    page = """# Offers near 00000
## 2026 Solterra Premium
Finance at 0% APR for 48 months[^2].
[^2]: Available only in ZIP 98101.
"""
    assert not subaru(_SOLTERRA, _SUBARU, page).rows


def test_finance_footnote_limitations_are_kept_when_headline_uses_an_inline_vehicle() -> None:
    page = """# Financing offers
1.99% APR financing on new Model 3 Performance[^3].
[^3]: Requires excellent credit and a minimum down payment of 5%. Terms up to 72 months.
"""
    (row,) = tesla(_MODEL3, _TESLA, page).rows
    fields = {c.field: c.value for c in row.claims}
    assert fields["min_down_pct"] == 5 and fields["max_term_months"] == 72


def test_unreferrenced_or_unresolved_symbol_cannot_strip_offer_restrictions() -> None:
    page = """# Regional finance terms
## Model 3 Performance
Get 0% APR financing* for 60 months.
## Model 3 Long Range
Get 0.9% APR financing† for 36 months.
* Qualifying orders must be placed by November 1, 2026.
† For excellent credit.
"""
    assert not tesla(_MODEL3, _TESLA, page).rows


@pytest.mark.parametrize(
    "prelude, fine_print",
    [
        ("# Offers\nEnds on November 20, 2026.", ""),
        ("", "Offer valid until Nov 20."),
        ("", "Available exclusively for Model 3 Performance Plus."),
        ("", "Only available to members of the special program."),
    ],
)
def test_scope_or_availability_cannot_be_broadened(prelude: str, fine_print: str) -> None:
    page = f"{prelude}\n## Model 3 Performance\n1.99% APR. {fine_print}"
    assert not tesla(_MODEL3, _TESLA, page).rows


def test_credit_absence_state_restriction_and_term_range() -> None:
    page = """## Model 3 Performance
2.5% APR for 36 to 72 months. Available only in California. No credit requirements.
"""
    (row,) = tesla(_MODEL3, _TESLA, page).rows
    facts = {c.field: c.value for c in row.claims}
    assert facts["min_term_months"] == 36 and facts["max_term_months"] == 72
    assert "term_months" not in facts
    assert facts["eligibility"] == "Available only in California"
    assert facts["credit_tier"] == "No credit requirements"


@pytest.mark.parametrize(
    "text",
    [
        "Lease for $199\u2013$309/month.",
        "Financing from 1.99% to 5.99% APR.",
        "Lease for CA$309/month.",
        "Lease for $309/month (CAD).",
        "Previously offered at 1.99% APR.",
        "Previously $900 loyalty cash.",
        "Lease for $309/month with $1,000 to $2,000 due at signing.",
    ],
)
def test_ranges_foreign_currency_and_prior_rates_are_not_point_offers(text: str) -> None:
    assert not tesla(_MODEL3, _TESLA, f"## Model 3 Performance\n{text}").rows


def test_cap_survives_incentive_qualifier() -> None:
    page = "## Model 3 Performance\nUp to $900 loyalty cash."
    (row,) = tesla(_MODEL3, _TESLA, page).rows
    amount = next(c for c in row.claims if c.field == "cash_incentive_usd")
    assert amount.value == 900 and "up to" in (amount.qualifier or "").lower()


@pytest.mark.parametrize("period", ["Valid 11/1 \u2013 11/20.", "Valid Nov 1 to Nov 20."])
def test_unresolved_short_date_window_cannot_create_open_ended_offer(period: str) -> None:
    page = f"## Model 3 Performance\n0% APR for 48 months. {period}"
    assert not tesla(_MODEL3, _TESLA, page).rows
