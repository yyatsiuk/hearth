from datetime import UTC, datetime
from decimal import Decimal

from hearth.cars.analysis import analyze
from hearth.cars.contracts import Batch, CarQuery, Claim, Ref, Row

DETAIL = "https://www.autotrader.com/cars-for-sale/vehicle/794503438"
INDEX = "https://www.truecar.com/inventory/"
SUBJECT = "VINREMOVED0000000"


def row(key: str, *, url: str = DETAIL, **fields: str | int | Decimal) -> Row:
    ref = Ref(
        source=("truecar" if url == INDEX else "autotrader"),
        url=url,
        read_at=datetime(2026, 11, 26, tzinfo=UTC),
        locator=key,
    )
    return Row(
        key=key,
        kind="listing",
        refs=(ref,),
        claims=tuple(
            Claim(
                field=field,
                value=value,
                refs=(ref,),
                unit=(
                    "USD"
                    if field.endswith("_usd")
                    else "mi"
                    if field in {"miles", "distance_mi"}
                    else None
                ),
            )
            for field, value in fields.items()
        ),
    )


def test_row_bound_origin_mileage_and_cash() -> None:
    defaults = {
        "make": "Toyota",
        "model": "Camry",
        "year": 2019,
        "condition": "Used",
        "location": "Seattle, WA",
        "distance_mi": 20,
        "origin_zip": "98101",
        "miles": 35000,
        "ask_usd": 20000,
    }
    changes = (
        {},
        {"origin_zip": "98121"},
        {"distance_mi": 51},
        {"model": "Corolla"},
        {"ask_usd": 30000},
        {"miles": 80000},
    )
    rows = tuple(row(f"autotrader/{i}", **(defaults | update)) for i, update in enumerate(changes))
    rounded = rows[-1].model_copy(
        update={
            "claims": tuple(
                c.model_copy(update={"qualifier": "80K rounded"}) if c.field == "miles" else c
                for c in rows[-1].claims
            )
        }
    )
    q = CarQuery(
        kind="listings",
        make="Toyota",
        model="Camry",
        years=(2019, 2022),
        zip="98101",
        radius_mi=50,
        miles=(25000, 80000),
        price_usd=(10000, 25000),
    )
    report = analyze(q, (Batch(rows=(*rows[:-1], rounded), coverage=()),))
    assert [r.key for r in report.rows] == ["autotrader/0"]
    assert report.excluded == (("identity", 1), ("geographic scope", 2), ("active filters", 2))


def test_comparison_retains_observations_in_url_order() -> None:
    a = row("autotrader/a", vin=SUBJECT, miles=27012, ask_usd=22807, deal_label="Good Price")
    b = row(
        "truecar/b", url=INDEX, vin=SUBJECT, miles=35112, ask_usd=22807, deal_label="Fair price"
    )
    report = analyze(
        CarQuery(kind="compare", urls=(DETAIL, INDEX), vin=SUBJECT),
        (Batch(rows=(b, a), coverage=()),),
    )
    assert report.eligible == 1
    assert report.rows[0].key == f"vin/{SUBJECT}"
    assert tuple(c.value for c in report.rows[0].claims if c.field == "miles") == (27012, 35112)
    assert report.sources == (*a.refs, *b.refs)


def test_history_companion_index_cannot_add_unrelated_vehicle() -> None:
    detail = "https://carsandbids.com/auctions/fixture/318i"
    archive = "https://carsandbids.com/past-auctions/"
    selected = row("cars_bids/bmw", url=detail, make="BMW", model="318i")
    other = row("cars_bids/g63", url=archive, make="Mercedes-AMG", model="G63")
    query = CarQuery(kind="history", topic="sale", urls=(detail, archive))
    result = analyze(query, (Batch(rows=(other, selected), coverage=()),))
    assert result.rows == (selected,)
    assert result.excluded == (("identity", 1),)


def test_shipping_distance_does_not_establish_locality() -> None:
    listing = row(
        "autotrader/a",
        country="US",
        distance_mi=3,
        origin_zip="98101",
        condition="used",
        ask_usd=10000,
    )
    delivery = listing.model_copy(
        update={
            "claims": tuple(
                c.model_copy(update={"qualifier": "shipping to 98101"})
                if c.field == "distance_mi"
                else c
                for c in listing.claims
            )
        }
    )
    q = CarQuery(kind="listings", zip="98101", radius_mi=10)
    report = analyze(q, (Batch(rows=(delivery,), coverage=()),))
    assert report.rows == ()
    assert report.excluded == (("geographic scope", 1),)
