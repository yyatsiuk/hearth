"""Exercise the fitted prices through the public analysis and rendering paths."""

from datetime import UTC, datetime
from itertools import pairwise
from math import exp

from hearth.offers.cars.analysis import analyze
from hearth.offers.cars.analysis.evidence import numeric
from hearth.offers.cars.analysis.selection import retail_listing_view
from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Ref, Row
from hearth.offers.cars.render import render

INDEX = "https://www.truecar.com/inventory/"


def row(key: str, *, url: str, **fields: str | int) -> Row:
    ref = Ref(source="truecar", url=url, read_at=datetime(2026, 11, 26, tzinfo=UTC), locator=key)
    units = {"ask_usd": "USD", "miles": "mi", "distance_mi": "mi"}
    return Row(
        key=key,
        kind="listing",
        refs=(ref,),
        claims=tuple(
            Claim(field=name, value=value, unit=units.get(name), refs=(ref,))
            for name, value in fields.items()
        ),
    )


def _listing(index: int, **changes: str | int) -> Row:
    year = 2018 + index % 5
    miles = 20311 + index * 1901
    ask = round(30000 * exp(-0.04 * miles / 10000 - 0.06 * (2026 - year)))
    link = f"https://www.truecar.com/listing/fixture-{index}"
    fields = {
        "year": year,
        "make": "Toyota",
        "model": "Camry",
        "trim": "SE",
        "miles": miles,
        "ask_usd": ask,
        "location": "Seattle, WA",
        "country": "US",
        "origin_zip": "98101",
        "distance_mi": 175,
        "condition": "used",
        "listing_url": link,
    }
    return row(f"fixture/{index}", url=INDEX, **(fields | changes))


def test_fuzzy_join_keeps_price_links_and_requires_exact_nonrounded_odometer() -> None:
    source = _listing(0)
    second = _listing(1, miles=20311, year=2018, trim="se Automatic", ask_usd=19000)
    rounded = (_listing(2, miles=22000, year=2018), _listing(3, miles=22000, year=2018))
    different = _listing(4, miles=20311, year=2018, trim="LE")
    q = CarQuery(kind="listings", market="used", limit=10)
    report = retail_listing_view(
        q, analyze(q, (Batch(rows=(source, second, *rounded, different), coverage=()),))
    )
    assert report.eligible == 4
    joined = next(r for r in report.rows if len(r.refs) == 2)
    assert [c.value for c in joined.claims if c.field == "listing_url"] == [
        "https://www.truecar.com/listing/fixture-0",
        "https://www.truecar.com/listing/fixture-1",
    ]
    output = render(report, q)
    assert "same car (matching year and odometer)" in output
    assert "[TrueCar $19,000](<https://www.truecar.com/listing/fixture-1>)" in output
    assert "](<https://www.truecar.com/listing/fixture-0>)" in output
    assert "typical error" not in output


def test_value_sort_uses_the_adjusted_residual_and_displays_accuracy() -> None:
    rows = tuple(_listing(i) for i in range(36))
    rows = (*rows, _listing(40, miles=53001, ask_usd=10000))
    q = CarQuery(kind="listings", make="Toyota", model="Camry", market="used", sort="value")
    report = retail_listing_view(q, analyze(q, (Batch(rows=rows, coverage=()),)))
    assert report.rows[0].key == "fixture/40"
    scores = [numeric(r, "market_residual_pct") for r in report.rows]
    assert all(a <= b for a, b in pairwise(scores) if a is not None and b is not None)
    output = render(report, q)
    assert "% below expected" in output
    assert "typical error about " in output
    assert "37 distinct cars" in output


def test_compare_shares_wide_sample_and_discloses_unsupported_inputs() -> None:
    rows = tuple(_listing(i) for i in range(32))
    urls = tuple(f"https://www.truecar.com/listing/subject-{i}" for i in range(3))
    subjects = tuple(
        row(
            f"subject/{i}",
            url=url,
            year=2020 + i,
            miles=2000 if i == 0 else 42000,
            make="Toyota",
            model="Camry",
            trim="Base" if i == 0 else "SE",
            ask_usd=22000,
            listing_url=url,
            location="Seattle, WA",
            condition="used",
        )
        for i, url in enumerate(urls)
    )
    q = CarQuery(kind="compare", urls=urls, zip="98101", radius_mi=50)
    report = analyze(q, (Batch(rows=(*subjects, *rows), coverage=()),), selected=subjects)
    assert tuple(numeric(r, "unique_vehicles") for r in report.rows) == (32, 32, 32)
    assert len({numeric(r, "market_typical_error_pct") for r in report.rows}) == 1
    output = render(report, q)
    # 2026-11-26: one car's expected ask differed between a check and a compare because the
    # comparables were searched around different places; each position now names its place.
    assert output.count("32 cars within 200 mi of ZIP 98101") == 3
    assert "rough estimate" in output
    assert "mileage adjustment beyond the sample not applied" in output
    assert "fewer than five cars with that trim, priced at the sample's mix of trims" in output
    assert output.count("asking prices, not sale prices") == 1


def test_value_sort_leaves_missing_and_rounded_mileage_untagged() -> None:
    training = tuple(_listing(i) for i in range(36))
    unknown_trim = training[0].model_copy(
        update={"claims": tuple(c for c in training[0].claims if c.field != "trim")}
    )
    missing = _listing(36, ask_usd=1000)
    missing = missing.model_copy(
        update={"claims": tuple(c for c in missing.claims if c.field != "miles")}
    )
    rounded = _listing(37, ask_usd=2000, miles=45000)
    rounded = rounded.model_copy(
        update={
            "claims": tuple(
                c.model_copy(update={"qualifier": "45K"}) if c.field == "miles" else c
                for c in rounded.claims
            )
        }
    )
    q = CarQuery(kind="listings", market="used", sort="value", limit=3)
    batch = Batch(rows=(unknown_trim, *training[1:], missing, rounded), coverage=())
    report = retail_listing_view(q, analyze(q, (batch,)))
    assert {r.key for r in report.rows[-2:]} == {missing.key, rounded.key}
    assert all(numeric(r, "market_residual_pct") is None for r in report.rows[-2:])
    assert (
        numeric(next(r for r in report.rows if r.key == unknown_trim.key), "market_residual_pct")
        is not None
    )
    answer = render(report, q)
    assert "36 ranked · 2 could not be ranked" in answer
    assert answer.count("unknown or rare trims priced at the sample's mix of trims") == 1
