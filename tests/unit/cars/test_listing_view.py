"""Exercise the bounded listing view with synthetic, row-bound observations."""

from datetime import UTC, datetime

import pytest

from hearth.cars.contracts import CarQuery, Claim, Ref, Report, Row
from hearth.cars.render import render

_VIN = "VINREMOVED0000000"


def _listing(source: str, stock: str, **details: str | int) -> Row:
    ref = Ref(
        source=source,
        url=f"https://{source}.example.org/inventory",
        read_at=datetime(2026, 11, 25, tzinfo=UTC),
        locator=f"card {stock}",
    )
    fields = {
        "year": 2020,
        "make": "Toyota",
        "model": "Camry",
        "condition": "used",
        "ask_usd": 20000,
        "listing_url": f"https://{source}.example.org/offer/{stock}",
        **details,
    }
    units = {"ask_usd": "USD", "drop_usd": "USD", "miles": "mi", "distance_mi": "mi"}
    return Row(
        key=f"{source}/{stock}",
        kind="listing",
        refs=(ref,),
        claims=tuple(
            Claim.model_validate(
                {"field": field, "value": value, "refs": (ref,), "unit": units.get(field)}
            )
            for field, value in fields.items()
        ),
    )


def _report(*rows: Row) -> Report:
    return Report(
        rows=rows, excluded=(), coverage=(), sources=(), eligible=len(rows), shown=len(rows)
    )


def test_listing_view_checks_city_and_filters_before_shown_limit() -> None:
    nearby = _listing(
        "lithia",
        "local",
        trim="SE",
        miles=36000,
        location="Tacoma, WA",
        seller_type="dealer",
        days_listed=3,
        drop_usd=500,
        deal_label="Good Price",
        vin=_VIN,
    )
    distant = _listing("truecar", "far", miles=36000, location="Portland, OR", ask_usd=18500)
    boise = _listing("lithia", "boise", miles=46000, location="Boise, ID")
    unpriced_for_query = _listing("truecar", "too-expensive", ask_usd=26000)
    high_odometer = _listing("truecar", "too-many-miles", miles=81000)
    unknown = _listing("autotrader", "unknown", ask_usd=19000)
    q = CarQuery(
        kind="listings",
        zip="98101",
        radius_mi=50,
        miles=(25000, 80000),
        price_usd=(10000, 25000),
    )
    content = render(_report(distant, boise, unknown, nearby, unpriced_for_query, high_odometer), q)
    assert "Showing 2 of 2" in content
    lines = content.splitlines()
    local = next(line for line in lines if "/local>" in line)
    assert local == (
        "- 2020 Toyota Camry SE · [Lithia $20,000](<https://lithia.example.org/offer/local>)"
        " · 36,000 mi · Tacoma, WA, about 25 mi (city centre) · dealer"
        " · 3 days listed · $500 drop · Good Price · VIN " + _VIN
    )
    assert "/far>" not in content
    assert "/boise>" not in content
    assert "2 50 mi from 98101 outside bound" in content
    assert "1 asking price outside bound" in content
    assert "1 mileage outside bound" in content
    assert content.index(local) < content.index("Could not be checked") < content.index("/unknown>")
    assert all("not stated" not in line for line in lines if line.startswith("- 2020"))
    assert any("not stated" in line and "Autotrader" in line for line in lines)


@pytest.mark.parametrize(
    ("sort", "first"),
    [(None, "cheap"), ("mileage", "short"), ("year", "recent"), ("distance", "near")],
)
def test_listing_sort_and_vin_link_attribution(sort: str | None, first: str) -> None:
    cheap = _listing("truecar", "cheap", ask_usd=15000, miles=44000, location="Tacoma, WA")
    short = _listing("lithia", "short", miles=10000, location="Kent, WA", vin=_VIN)
    repeat = _listing("autotrader", "repeat", ask_usd=21000, vin=_VIN)
    recent = _listing("truecar", "recent", year=2022, miles=50000, location="Lynnwood, WA")
    near = _listing("truecar", "near", miles=49000, location="Seattle, WA")
    q = CarQuery.model_validate({"kind": "listings", "zip": "98101", "radius_mi": 50, "sort": sort})
    answer = render(_report(repeat, recent, short, near, cheap), q)
    assert "Showing 4 of 4" in answer
    rows = [line for line in answer.splitlines() if line.startswith("- 20")]
    assert f"/{first}>" in rows[0]
    both = next(line for line in rows if "/short>" in line)
    assert "[Lithia $20,000]" in both and "[Autotrader $21,000]" in both
    assert answer.count(_VIN) == 1
    assert "Could not be checked" not in answer


def test_other_origin_and_delivery_distances_cannot_establish_radius() -> None:
    origin = _listing("truecar", "different-origin", origin_zip="90001", distance_mi=8)
    delivery = _listing("lithia", "shipping", origin_zip="98101", distance_mi=3)
    delivery = delivery.model_copy(
        update={
            "claims": tuple(
                claim.model_copy(update={"qualifier": "delivery estimate"})
                if claim.field == "distance_mi"
                else claim
                for claim in delivery.claims
            )
        }
    )
    answer = render(_report(origin, delivery), CarQuery(kind="listings", zip="98101", radius_mi=50))
    heading, unchecked = answer.split("Could not be checked against 50 mi from 98101")
    assert "/shipping>" not in heading and "/different-origin>" not in heading
    assert "/shipping>" in unchecked and "/different-origin>" in unchecked


def test_vin_with_conflicting_identity_does_not_combine_offers() -> None:
    first = _listing("truecar", "first", vin=_VIN)
    other = _listing("lithia", "other", vin=_VIN, model="Corolla")
    answer = render(_report(first, other), CarQuery(kind="listings"))
    assert "Showing 2 of 2" in answer
    assert "2020 Toyota Camry · [TrueCar" in answer
    assert "2020 Toyota Corolla · [Lithia" in answer


def test_exact_distance_survives_structured_card_with_supplementary_refs() -> None:
    row = _listing("truecar", "exact", origin_zip="98101", distance_mi=65, location="Seattle, WA")
    supplemental = row.refs[0].model_copy(update={"locator": "visible offer"})
    row = row.model_copy(
        update={
            "claims": tuple(
                c.model_copy(update={"refs": (supplemental,)})
                if c.field in {"origin_zip", "distance_mi"}
                else c
                for c in row.claims
            )
        }
    )
    answer = render(_report(row), CarQuery(kind="listings", zip="98101", radius_mi=50))
    assert "Showing 0 of 0" in answer
    assert "Excluded 1 source row · 1 50 mi from 98101 outside bound" in answer
