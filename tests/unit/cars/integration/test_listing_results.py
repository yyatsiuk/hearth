"""Retail search preserves complete offers and reports unverifiable filters."""

from datetime import UTC, datetime

from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Ref, Report, Row
from hearth.offers.cars.marketplaces.listings import listings
from hearth.offers.cars.render import render

Q = CarQuery(
    kind="listings",
    make="Toyota",
    model="Camry",
    years=(2019, 2022),
    miles=(25000, 80000),
    zip="98101",
    radius_mi=50,
)
STAMP = datetime(2026, 11, 25, tzinfo=UTC)
VIN = "4T1B11HK6KUZZ0001"


def listing(source: str, identifier: str, price: int = 12000, **optional: str | int) -> Row:
    base = f"https://{source}.com"
    ref = Ref(source=source, url=f"{base}/inventory", locator=identifier, read_at=STAMP)
    fields = {
        "year": 2020,
        "make": "Toyota",
        "model": "Camry",
        "ask_usd": price,
        "listing_url": f"{base}/cars/{identifier}",
        "condition": "used",
        **optional,
    }
    return Row(
        key=f"{source}/{identifier}",
        kind="listing",
        refs=(ref,),
        claims=tuple(
            Claim(
                field=name,
                value=value,
                refs=(ref,),
                unit="USD"
                if name == "ask_usd"
                else "mi"
                if name in {"miles", "distance_mi"}
                else None,
            )
            for name, value in fields.items()
        ),
    )


def test_only_known_contradictions_remove_complete_offers() -> None:
    unchecked = listing("first", "1")
    passes = listing("second", "2", miles=30000, origin_zip="98101", distance_mi=29)
    mileage_fail = listing("third", "3", miles=81000)
    radius_fail = listing("fourth", "4", origin_zip="98101", distance_mi=51)
    unknown_origin = listing("fifth", "5", miles=40000, origin_zip="90001", distance_mi=55)
    result = listings(
        Q,
        (Batch(rows=(unchecked, mileage_fail, radius_fail, passes, unknown_origin), coverage=()),),
    )
    assert result.eligible == 3
    assert result.rows[0].key == passes.key
    assert dict(result.excluded) == {
        "mileage outside bound": 1,
        "50 mi from 98101 outside bound": 1,
    }
    content = render(result, Q)
    assert content.count("\n- 2020 Toyota Camry") == 3
    assert "Could not be checked against mileage, 50 mi from 98101" in content
    assert "mileage not stated" in content


def test_join_uses_confirmed_vin_and_preserves_each_price_and_listing_link() -> None:
    a = listing("autotrader", "a", 22500, vin=VIN)
    b = listing("truecar", "b", 22700, vin=VIN)
    c = listing("lithia", "c", 22500)
    result = listings(Q, (Batch(rows=(a, b, c), coverage=()),))
    assert result.eligible == 2
    joined = next(row for row in result.rows if row.key == f"vin/{VIN}")
    assert {item.value for item in joined.claims if item.field == "ask_usd"} == {22500, 22700}
    answer = render(result, Q)
    assert "[Autotrader $22,500](<https://autotrader.com/cars/a>)" in answer
    assert "[TrueCar $22,700](<https://truecar.com/cars/b>)" in answer
    assert answer.count(VIN) == 1


def test_inventory_applies_price_order_before_filling_limit() -> None:
    sites = tuple(listing("first", str(i), 15000 + i) for i in range(12))
    other = listing("second", "1", 32000)
    report = listings(
        Q.model_copy(update={"limit": 10}), (Batch(rows=(*sites, other), coverage=()),)
    )
    assert report.eligible == 13 and report.shown == 10
    assert [row.key for row in report.rows[:10]] == [row.key for row in sites[:10]]
    assert report.rows[-1].key == other.key


def test_repeated_kbb_summary_keeps_one_price_pair_and_its_provenance() -> None:
    from hearth.offers.cars.service import _guide  # noqa: PLC0415 - isolates the guide projection

    def read_row(locator: str, qualifier: str) -> Row:
        ref = Ref(
            source="kbb",
            url="https://www.kbb.com/toyota/camry/2020/",
            locator=locator,
            read_at=STAMP,
        )
        return Row(
            key=locator,
            refs=(ref,),
            kind="guide",
            claims=(
                Claim(field="year", value=2020, unit=None, refs=(ref,)),
                Claim(field="valuation_period", value="Now", unit=None, refs=(ref,)),
                Claim(
                    field="resale_usd", value=17000, unit="USD", qualifier=qualifier, refs=(ref,)
                ),
                Claim(
                    field="trade_in_usd", value=14000, unit="USD", qualifier=qualifier, refs=(ref,)
                ),
            ),
        )

    first, second = read_row("table", "current"), read_row("summary", "statement")
    result = _guide(
        Report(
            rows=(first, second),
            coverage=(),
            eligible=2,
            shown=2,
            excluded=(),
            sources=first.refs + second.refs,
        ),
        5,
    )
    assert result.eligible == 1
    row = result.rows[0]
    assert len([claim for claim in row.claims if claim.field == "resale_usd"]) == 1
    assert {ref.locator for ref in result.sources} == {"table", "summary"}
