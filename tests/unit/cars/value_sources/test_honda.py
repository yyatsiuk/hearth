"""Synthetic Honda price cards, trim tables and competing payment illustrations."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.offers.cars.contracts import CarQuery, Ref
from hearth.offers.cars.manufacturers.honda import honda

REF = Ref(
    source="honda",
    url="https://automobiles.honda.com/civic-sedan",
    read_at=datetime(2026, 9, 8, tzinfo=UTC),
    locator="model page",
)
QUERY = CarQuery(kind="value", topic="msrp", make="Honda", model="Civic Sedan", years=(2027, 2027))
CARDS = """# 2027 Honda Civic Sedan | Honda
## Trims & Specs
### LX
Lease from $259 per month for 36 months.
$24,995
Starting MSRP*
### Sport Touring Hybrid
Starting MSRP*: $32,695
## Pricing notes
* All starting MSRPs exclude the $1,175 destination charge and registration fees.
"""


def test_two_trim_prices_have_separate_refs_and_keep_destination_basis() -> None:
    result = honda(QUERY, REF, CARDS)
    assert result.coverage[0].status == "ok"
    assert len(result.rows) == 2
    assert len({r.key for r in result.rows}) == 2
    prices = {}
    for row in result.rows:
        assert row.kind == "guide"
        fields = {c.field: c for c in row.claims}
        trim, price = str(fields["trim"].value), fields["msrp_usd"]
        prices[trim] = price.value
        assert (fields["year"].value, fields["model"].value) == (2027, "Civic Sedan")
        assert price.unit == "USD" and "msrp" in (price.qualifier or "").lower()
        assert trim in price.refs[0].locator
        assert price.refs[0].read_at == REF.read_at and price.refs[0].url == REF.url
        assert "exclude the $1,175 destination" in str(fields["fee_basis"].value)
        assert fields["fee_basis"].refs != price.refs
        assert {"ask_usd", "lease_payment_usd", "vin"}.isdisjoint(fields)
    assert prices == {"LX": 24995, "Sport Touring Hybrid": 32695}


def test_price_table_uses_named_columns_and_full_trim() -> None:
    page = """# 2026 Civic Sedan
| Trim | Lease payment | Starting MSRP | Destination |
| --- | --- | --- | --- |
| Sport Hybrid | $299/month | $29,871.50 | Excludes $995 destination charge |
| Sport | $230/month | $25,400 | Includes destination charge |
"""
    query = QUERY.model_copy(update={"trim": "SPORT hybrid", "years": (None, 2027)})
    rows = honda(query, REF, page).rows
    assert len(rows) == 1
    fields = {c.field: c.value for c in rows[0].claims}
    assert fields["trim"] == "Sport Hybrid"
    assert fields["msrp_usd"] == Decimal("29871.50")
    assert fields["fee_basis"] == "Excludes $995 destination charge"


def test_visible_trim_price_beside_linked_image_and_footnote() -> None:
    page = r"""# 2027CIVIC SEDAN
## Trims \& Specs
[[Image: Studio example (Sedan).]](/trim/demo) LX $22,000 Starting MSRP [\*](#terms)
[[Image: Hybrid studio.]](/trim/hybrid) Sport Touring Hybrid $29,000 Starting MSRP [\*](#terms)
"""
    rows = honda(QUERY, REF, page).rows
    assert [c.value for r in rows for c in r.claims if c.field == "msrp_usd"] == [22000, 29000]


@pytest.mark.parametrize(
    "changed",
    [
        {"trim": "Touring"},
        {"years": (2019, 2020)},
        {"make": "Acura"},
        {"model": "Civic Hatchback"},
        {"vin": "000TEST023X000341"},
    ],
)
def test_incompatible_selector_has_only_coverage(changed: dict[str, object]) -> None:
    result = honda(QUERY.model_copy(update=changed), REF, CARDS)
    assert not result.rows and result.coverage[0].status != "ok"


def test_msrp_does_not_leak_between_models_or_pick_up_lease_or_accessories() -> None:
    page = """# 2027 Honda Civic Sedan
### LX
Starting MSRP
$299 per month
## Accessories
Cargo tray: MSRP $189
## 2027 Honda Civic Hatchback
### Sport
Starting MSRP $29,800
"""
    assert not honda(QUERY, REF, page).rows


def test_model_trim_heading_and_one_cards_fee_do_not_reprice_the_next_trim() -> None:
    page = """# 2026 Civic Sedan
### 2026 Honda Civic Sedan LX
MSRP: $24,400
MSRP includes destination.
### 2026 Honda Civic Sedan Sport
$27,700 Starting MSRP
"""
    rows = honda(QUERY.model_copy(update={"years": None}), REF, page).rows
    assert len(rows) == 2
    assert any(c.field == "fee_basis" for c in rows[0].claims)
    assert all(c.field != "fee_basis" for c in rows[1].claims)


def test_unknown_trim_names_are_never_exposed_from_headings_or_explicit_labels() -> None:
    page = """# 2026 Honda Civic Sedan
## Trims & Specs
### Horizon
MSRP $28,111
## Highlights
### Designer wheels
MSRP $980
## Trim: Skyline \u2013 Starting MSRP: $30,222
"""
    rows = honda(QUERY.model_copy(update={"years": None}), REF, page).rows
    assert not rows


def test_matching_price_footnotes_and_lease_fees_stay_separate() -> None:
    page = """# 2027 Honda Civic Sedan
### LX
$25,200 Starting MSRP*
Lease excludes a $90 document fee.
### Sport
Starting MSRP† $28,400
## Disclaimers
* MSRP excludes destination and handling.
† MSRP includes destination and handling.
"""
    rows = honda(QUERY, REF, page).rows
    assert [[c.value for c in row.claims if c.field == "fee_basis"] for row in rows] == [
        ["MSRP excludes destination and handling."],
        ["MSRP includes destination and handling."],
    ]


def test_standalone_lease_label_interrupts_missing_msrp_and_other_model_stops_scope() -> None:
    page = """# 2027 Honda Civic Sedan
### LX
Starting MSRP
Lease payment
$320
## Civic Hatchback
### Sport
Starting MSRP $28,100
"""
    assert not honda(QUERY, REF, page).rows


@pytest.mark.parametrize("foreign", ["Honda Accord", "Related vehicles", "Accessories"])
def test_foreign_parent_excludes_nested_cards_and_tables(foreign: str) -> None:
    page = f"""# 2027 Honda Civic Sedan
## {foreign}
### Sport
Starting MSRP $39,550
| Trim | MSRP |
| --- | --- |
| Touring | $49,000 |
## Trims & Specs
### LX
MSRP $24,200
"""
    result = honda(QUERY, REF, page)
    assert [c.value for row in result.rows for c in row.claims if c.field == "msrp_usd"] == [24200]


def test_private_text_in_fees_headings_and_tables_does_not_leave_parser() -> None:
    page = """# 2027 Honda Civic Sedan
## Trims & Specs
### Example Person
Starting MSRP $39,550
### LX
Starting MSRP $25,600
MSRP excludes destination fees. Contact Example Person at example@example.org.
| Trim | MSRP | Fees |
| --- | --- | --- |
| Example Person | $39,000 | Example Person includes handling |
| Touring | $28,000 | Includes $90 handling. Email example@example.org for details. |
"""
    result = honda(QUERY, REF, page)
    assert len(result.rows) == 2
    assert "example" not in result.model_dump_json().lower()
    fees = [c.value for r in result.rows for c in r.claims if c.field == "fee_basis"]
    assert fees == ["MSRP excludes destination fees.", "Includes $90 handling."]


def test_conflicting_unqualified_msrps_omit_only_the_conflicting_variant() -> None:
    page = """# 2027 Civic Sedan
### LX
MSRP $24,300
### Sport
MSRP $26,100
| Trim | Starting MSRP |
| --- | --- |
| LX | $25,200 |
| Sport | $26,100 |
"""
    result = honda(QUERY, REF, page)
    assert result.coverage[0].status == "partial"
    assert {c.value for r in result.rows for c in r.claims if c.field == "trim"} == {"Sport"}
    assert {c.value for r in result.rows for c in r.claims if c.field == "msrp_usd"} == {26100}


def test_multiple_published_fee_clauses_keep_both_bases_without_contact_suffix() -> None:
    page = """# 2027 Civic Sedan
### LX
MSRP $27,300
Includes delivery. Registration fees are extra. Contact Example Person.
2027 Honda Accord
Sport
MSRP $32,020
"""
    rows = honda(QUERY, REF, page).rows
    assert len(rows) == 1
    fees = [c.value for c in rows[0].claims if c.field == "fee_basis"]
    assert fees == ["Includes delivery. Registration fees are extra."]
