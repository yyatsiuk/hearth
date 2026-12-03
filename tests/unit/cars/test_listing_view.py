"""Exercise the bounded listing view with synthetic, row-bound observations."""

from datetime import UTC, datetime

import pytest
from tests.unit.cars.marketplaces.fixtures import AUTO, AUTO_INDEX, parse

from hearth.offers.cars.analysis.selection import retail_listing_view
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Coverage, Ref, Report, Row
from hearth.offers.cars.marketplaces.addresses import search_url
from hearth.offers.cars.marketplaces.listings import listings, merge_inventory
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.render import render

_VIN = "000TEST023X000341"


def _listing(source: str, stock: str, **details: str | int) -> Row:
    host = source.replace("_", "-")
    ref = Ref(
        source=source,
        url=f"https://{host}.example.org/inventory",
        read_at=datetime(2026, 11, 25, tzinfo=UTC),
        locator=f"card {stock}",
    )
    fields = {
        "year": 2020,
        "make": "Toyota",
        "model": "Camry",
        "condition": "used",
        "ask_usd": 20000,
        "listing_url": f"https://{host}.example.org/offer/{stock}",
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


def _render(query: CarQuery, *rows: Row) -> str:
    return render(retail_listing_view(query, _report(*rows)), query)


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
    content = _render(q, distant, boise, unknown, nearby, unpriced_for_query, high_odometer)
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
    answer = _render(q, repeat, recent, short, near, cheap)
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
    answer = _render(CarQuery(kind="listings", zip="98101", radius_mi=50), origin, delivery)
    heading, unchecked = answer.split("Could not be checked against 50 mi from 98101")
    assert "/shipping>" not in heading and "/different-origin>" not in heading
    assert "/shipping>" in unchecked and "/different-origin>" in unchecked


def test_vin_with_conflicting_identity_does_not_combine_offers() -> None:
    first = _listing("truecar", "first", vin=_VIN)
    other = _listing("lithia", "other", vin=_VIN, model="Corolla")
    answer = _render(CarQuery(kind="listings"), first, other)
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
    answer = _render(CarQuery(kind="listings", zip="98101", radius_mi=50), row)
    assert "Showing 0 of 0" in answer
    assert "Excluded 1 source row · 1 50 mi from 98101 outside bound" in answer


def test_grouped_listing_header_counts_cars_and_price_offers() -> None:
    first = _listing("autotrader", "first", vin=_VIN, ask_usd=20000)
    other = _listing("truecar", "other", vin=_VIN, ask_usd=21000)
    query = CarQuery(kind="listings")
    report = listings(query, (Batch(rows=(first, other), coverage=()),))
    header = render(report, query).splitlines()[0]
    assert "2 price offers" in header
    assert "Showing 1 of 1 verified cars" in header


@pytest.mark.parametrize(
    ("market", "source", "url"),
    [
        (
            "used",
            "lithia",
            "https://www.lithia.com/used-inventory/index.htm?make=Toyota&model=Camry",
        ),
        ("new", "autotrader", AUTO_INDEX),
        ("used", "autotempest", "https://www.autotempest.com/results?make=toyota&model=camry"),
    ],
)
def test_uses_search_scope_for_unstated_condition(market: str, source: str, url: str) -> None:
    q = CarQuery.model_validate(
        {
            "kind": "listings",
            "make": "Toyota",
            "model": "Camry",
            "market": market,
            "zip": "98101",
            "radius_mi": 50,
            "miles": (0, 40000),
        }
    )
    if source == "autotempest":
        target_url = search_url(source, q)
        assert target_url is not None
        url = target_url
    scoped = _listing(source, "scoped", location="Seattle, WA", miles=30000)
    ref = scoped.refs[0].model_copy(update={"url": url})
    scoped = scoped.model_copy(
        update={
            "refs": (ref,),
            "claims": tuple(
                c.model_copy(update={"refs": (ref,)})
                for c in scoped.claims
                if c.field != "condition"
            ),
        }
    )
    coverage = Coverage(source=source, url=url, read_at=ref.read_at, status="ok", reason="")
    unknown = scoped.model_copy(update={"key": "unscoped"})
    batch = Batch(rows=(scoped,), coverage=(coverage,))
    if market == "new":
        inventory = InventoryDocument(
            url=url,
            final_url=url,
            fetched_at=ref.read_at,
            status="ok",
            title="New Toyota Camry for Sale in Seattle, WA - Autotrader",
            inventory=(scoped,),
        )
        batch = merge_inventory(batch.model_copy(update={"rows": ()}), inventory)
    report = listings(q, (batch,))
    answer = render(report, q)
    assert "1 in bounds · 0 unchecked" in answer
    assert answer.count("condition from the search scope") == 1
    answer_without_scope = render(listings(q, (Batch(rows=(unknown,), coverage=()),)), q)
    assert "0 in bounds · 1 unchecked" in answer_without_scope


def test_used_search_does_not_certify_a_card_with_conflicting_condition_badges() -> None:
    q = CarQuery(kind="listings", make="Toyota", model="Camry", market="used")
    result = parse(
        "autotempest",
        "https://www.autotempest.com/results?make=toyota&model=camry",
        f"""
## Autotrader Results
### [New 2020 Toyota Camry]({AUTO})
Used
$22,000
""",
        q=q,
    )
    report = listings(q, (result,))
    assert "1 in bounds" not in render(report, q)


def test_listing_report_filters_city_distance_before_json_serialization() -> None:
    nearby = _listing("lithia", "near", miles=30000, location="Tacoma, WA")
    far = _listing("lithia", "far", miles=30000, location="Portland, OR", ask_usd=18000)
    query = CarQuery(kind="listings", zip="98101", radius_mi=50, miles=(10000, 50000))
    report = listings(query, (Batch(rows=(far, nearby), coverage=()),))
    assert report.eligible == report.shown == 1
    assert report.rows[0].key == nearby.key
    assert not any(c.field == "unchecked_bound" for c in report.rows[0].claims)
    assert dict(report.excluded) == {"50 mi from 98101 outside bound": 1}


def test_inventory_binds_condition_prefixed_linked_headings() -> None:
    result = parse(
        "autotrader",
        AUTO_INDEX,
        f"""
## Results
Used[### 2020 Toyota Camry]({AUTO})
$20,000
42,300 miles
Seattle, WA
New[### 2021 Toyota Camry](/cars-for-sale/vehicle/707172)
$24,000
10 miles
Tacoma, WA
""",
    )
    assert [
        tuple(
            c.value
            for field in ("condition", "ask_usd", "miles")
            for c in row.claims
            if c.field == field
        )
        for row in result.rows
    ] == [("used", 20000, 42300), ("new", 24000, 10)]


def test_a_reply_cut_for_size_says_how_many_and_the_next_price_band() -> None:
    # 2026-11-26: "Reply shortened. Narrow the filters or supply fewer URLs." with 17 of 48 shown.
    q = CarQuery(kind="listings", make="Toyota", model="Camry", limit=20)
    rows = tuple(
        _listing("truecar", f"car{n:02d}", ask_usd=15000 + 100 * n, trim="SE", miles=30000 + n)
        for n in range(30)
    )
    report = retail_listing_view(q, _report(*rows))
    full = render(report, q, max_chars=100_000)
    budget = len(full) // 2
    clipped = render(report, q, max_chars=budget)
    head = clipped.splitlines()[0]
    shown = int(head.split()[1])
    assert 0 < shown < 20 and len(clipped) <= budget
    (line,) = [line for line in clipped.splitlines() if line.startswith("Reply shortened")]
    next_ask = 15000 + 100 * shown
    assert line == (
        f"Reply shortened: {20 - shown} of 20 rows did not fit. "
        f"Next price band: limit {shown}, min_price {next_ask}."
    )
    by_year = q.model_copy(update={"sort": "year"})
    clipped = render(retail_listing_view(by_year, _report(*rows)), by_year, max_chars=budget)
    assert "did not fit." in clipped and "--json" not in clipped
