"""Attribution, validation and bounded replies from synthetic car observations."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from importlib.machinery import ModuleSpec
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from hearth.offers.cars import registry
from hearth.offers.cars.contracts import CarQuery, Claim, Coverage, Ref, Report, Row, report_json
from hearth.offers.cars.render import render
from hearth.offers.cars.vin import join_vin, normalize_vin

VIN = "4T1B11HK6KUZZ0001"
OTHER_VIN = "000TEST023X000341"
AT = datetime.fromisoformat("2026-11-26T00:45:49.575005+00:00")
TC = datetime.fromisoformat("2026-11-26T00:44:47.653+00:00")
AD_URL = "https://autotrader.example.com/cars-for-sale/vehicle/800000101"
INDEX_URL = (
    "https://truecar.example.com/used-cars/toyota/camry/?searchRadius=50&yearHigh=2022&yearLow=2019"
)
LOT_URL = "https://auction.example.com/lot/88002001"


def _report(*rows: Row, coverage: tuple[Coverage, ...] = ()) -> Report:
    sources = tuple(
        dict.fromkeys(
            ref for row in rows for ref in (*row.refs, *(r for c in row.claims for r in c.refs))
        )
    )
    return Report(
        rows=rows,
        coverage=coverage,
        eligible=len(rows),
        shown=len(rows),
        excluded=(),
        sources=sources,
    )


def _claim(
    ref: Ref,
    field: str,
    value: int | str | Decimal,
    unit: str | None = None,
    qualifier: str | None = None,
) -> Claim:
    return Claim.model_validate(
        {"field": field, "value": value, "unit": unit, "refs": (ref,), "qualifier": qualifier}
    )


def _c15() -> tuple[CarQuery, Row]:
    ad = Ref(source="autotrader", url=AD_URL, read_at=AT, locator="vehicle 800000101")
    prose = ad.model_copy(update={"locator": "dealer description"})
    index = Ref(source="truecar", url=INDEX_URL, read_at=TC, locator="2019 SE card")
    row = Row(
        key=f"vin/{VIN}",
        kind="listing",
        refs=(ad, index),
        claims=(
            _claim(ad, "year", 2019),
            _claim(ad, "make", "Toyota"),
            _claim(ad, "model", "Camry"),
            _claim(ad, "trim", "SE"),
            _claim(ad, "vin", VIN),
            _claim(ad, "location", "Lynnwood, WA"),
            _claim(ad, "ask_usd", 22807, "USD"),
            _claim(index, "ask_usd", 22807, "USD"),
            _claim(ad, "deal_label", "Good Price"),
            _claim(index, "deal_label", "Fair price"),
            _claim(ad, "fee_basis", "$200 dealer fee included"),
            _claim(ad, "tax_basis", "tax and license excluded"),
            _claim(index, "fee_basis", "dealer fees/add-ons included"),
            _claim(ad, "miles", 35112, "mi", "listing field"),
            _claim(index, "miles", 35112, "mi", "listing field"),
            _claim(prose, "miles", 27012, "mi", "dealer description"),
            _claim(index, "title_label", "clean title"),
            _claim(index, "owners", 1, "count"),
            _claim(index, "accident_label", "no reported accidents"),
        ),
    )
    return CarQuery(kind="compare", vin=VIN, urls=(AD_URL, INDEX_URL)), row


def test_vin_join_keeps_observed_chassis_identity_separate() -> None:
    assert normalize_vin(f" {VIN.lower()}\n") == join_vin(VIN) == VIN
    mutated = VIN[:8] + "0" + VIN[9:]
    assert normalize_vin(mutated) == mutated
    assert join_vin(mutated) is None
    assert join_vin("4T1DAACK6SUZZ0001") == "4T1DAACK6SUZZ0001"
    for masked in ("4T1B11HK6KUZZ****", "4T1B11HK1KU2XXXXX", "FJ40-12345", "4T1B11HK6KUZZ000Q"):
        assert normalize_vin(masked) is None

    ref = Ref(source="hemmings", url=AD_URL, read_at=AT, locator="classified")
    vintage = Row(
        key="classifieds/42",
        kind="listing",
        refs=(ref,),
        claims=(
            _claim(ref, "year", 1968),
            _claim(ref, "vin", "FJ40-12345"),
        ),
    )
    assert "Observed chassis ID FJ40-12345" in render(_report(vintage), CarQuery(kind="listings"))


def test_query_validates_bounds_defaults_and_url_identity() -> None:
    detail = f"https://market.example.com/camry#radius=50&vin={VIN}&utm_source=mail"
    q = CarQuery.model_validate(
        {
            "kind": "listings",
            "model": " Camry Hybrid ",
            "trim": " SE Nightshade ",
            "years": [2019, None],
            "price_usd": [0, 25000],
            "zip": "02108",
            "urls": [detail],
        }
    )
    assert (q.years, q.price_usd, q.zip, q.radius_mi) == ((2019, None), (0, 25000), "02108", None)
    assert (q.model, q.trim, q.urls) == (
        "Camry Hybrid",
        "SE Nightshade",
        (detail.split("&utm_source", maxsplit=1)[0],),
    )
    assert (q.market, q.state, q.limit) == (None, None, 5)
    assert (q.effective_market, q.effective_state) == ("used", "active")
    assert CarQuery(kind="facts", vin=VIN).effective_topic == "decode"
    assert CarQuery(kind="value", make="Toyota", model="Camry").effective_topic == "guide"
    assert CarQuery(kind="value", urls=(AD_URL,)).effective_topic == "fair"
    assert CarQuery(kind="history", topic="reports").vin is None

    with pytest.raises(ValidationError, match="change vin or urls"):
        CarQuery(kind="history", vin=OTHER_VIN, urls=(detail,))
    # Only the first fair-value URL identifies the subject.
    assert CarQuery(kind="value", vin=OTHER_VIN, urls=(AD_URL, detail)).effective_topic == "fair"


@pytest.mark.parametrize(
    "arguments",
    (
        {"years": [None, None]},
        {"years": [1885, 2019]},
        {"miles": [2, 1]},
        {"price_usd": [-1, None]},
        {"miles": [True, 500]},
        {"zip": 2108},
        {"radius_mi": 50},
        {"topic": "recalls"},
        {"limit": "5"},
        {"kind": "compare", "urls": [AD_URL]},
        {"kind": "history"},
        {"kind": "facts", "make": "Toyota", "model": "Camry", "years": [2019, 2020]},
        {"urls": [AD_URL, AD_URL + "?utm_source=advertising"]},
        {"unrecognized": True},
    ),
)
def test_query_rejects_invalid_selectors(arguments: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CarQuery.model_validate({"kind": "listings", **arguments})


@pytest.mark.parametrize(
    "url",
    (
        "http://market.example.com/1",
        "https://u:p@market.example.com/1",
        "https://market.example.com:8443/1",
        "https://sales.local/1",
        "https://127.0.0.1/1",
        "https://2130706433/1",
        "https://market.example.com/%0aheader",
        "https://market.example.com/1?access_token=example",
        "https://market.example.com/1#phone=example",
    ),
)
def test_query_rejects_unsafe_url_syntax(url: str) -> None:
    with pytest.raises(ValidationError) as error:
        CarQuery(kind="listings", urls=(url,))
    assert url not in str(error.value)


def test_registry_skips_absence_and_surfaces_broken_families(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    families: dict[str, tuple[SimpleNamespace, ...]] = {
        "hearth.offers.cars.marketplaces": (SimpleNamespace(key="shop"),),
        "hearth.offers.cars.enthusiast": (SimpleNamespace(key="auction"),),
    }

    def discover(name: str) -> ModuleSpec | None:
        return ModuleSpec(name, None) if name in families else None

    def load(name: str) -> SimpleNamespace:
        if not families[name]:
            raise ModuleNotFoundError("broken provider dependency", name="missing_dependency")
        return SimpleNamespace(PROVIDERS=families[name])

    monkeypatch.setattr(registry, "find_spec", discover)
    monkeypatch.setattr(registry, "import_module", load)
    assert tuple(p.key for p in registry.providers()) == ("shop", "auction")
    with pytest.raises(ValueError, match="Missing car provider families: classifieds"):
        registry.require_providers()
    families["hearth.offers.cars.enthusiast"] = families["hearth.offers.cars.marketplaces"]
    with pytest.raises(ValueError, match="Duplicate car provider keys: shop"):
        registry.providers()
    families["hearth.offers.cars.enthusiast"] = ()
    with pytest.raises(ModuleNotFoundError, match="broken provider dependency"):
        registry.providers()


def test_c11_zero_bid_estimate_and_unknown_mileage_remain_distinct() -> None:
    ref = Ref(source="copart", url=LOT_URL, read_at=AT, locator="lot 88002001")
    lot = Row(
        key="copart/88002001",
        kind="lot",
        refs=(ref,),
        claims=(
            _claim(ref, "current_bid_usd", 0, "USD"),
            _claim(ref, "unclassified_product_price_usd", 90, "USD"),
            _claim(ref, "retail_estimate_usd", 23980, "USD"),
            _claim(ref, "miles", 98439, "mi"),
            _claim(ref, "odometer_qualifier", "Actual"),
        ),
    )
    q = CarQuery(kind="value", topic="price", market="salvage", urls=(LOT_URL,))
    result = render(_report(lot), q)
    assert "Current bid $0 [1] · fees not stated · taxes not stated" in result
    assert "Retail estimate · $23,980" in result
    assert "Unclassified product price · $90" in result
    assert "Mileage · 98,439 mi" in result
    assert "VIN · not stated" in result
    assert "Sold price" not in result
    without_miles = lot.model_copy(
        update={
            "claims": tuple(
                c for c in lot.claims if c.field not in {"miles", "odometer_qualifier"}
            ),
        }
    )
    assert "Mileage · not stated" in render(_report(without_miles), q)


def test_c15_same_ask_keeps_platform_ratings_and_both_odometer_claims() -> None:
    q, row = _c15()
    result = render(_report(row), q)
    assert "Showing 1 of 1 verified vehicles" in result
    assert f"| VIN | {VIN} |" in result
    assert "$22,807 [1,2] ask" in result
    assert "$200 dealer fee included [1]" in result
    assert "tax and license excluded [1]" in result
    assert "dealer fees/add-ons included [2]" in result
    assert "Good Price [1] / Fair price [2]" in result
    assert "35,112 mi / 27,012 mi" in result
    assert AD_URL in result and INDEX_URL in result
    assert result.count("2026-11-25") == 2


def test_clip_preserves_first_row_terms_citations_count_and_safe_text() -> None:
    q, first = _c15()
    ref = Ref(source="example", url=LOT_URL, read_at=AT, locator="second candidate")
    second = Row(
        key="example/2",
        kind="listing",
        refs=(ref,),
        claims=(
            _claim(ref, "make", "Second candidate"),
            _claim(ref, "seller_type", "private"),
            _claim(ref, "title_label", "Clean\n[See details](https://example.com/) <iframe>"),
            _claim(ref, "selling_usd", 25172, "USD"),
        ),
    )
    coverage = Coverage(
        source="truecar", url=INDEX_URL, read_at=TC, status="ok", reason="", source_total=18
    )
    one = _report(first, coverage=(coverage,))
    full = _report(first, second, coverage=(coverage,))
    uncut = render(full, q)
    assert "| Vehicle |" in uncut and "| Price |" in uncut and "| Mileage |" in uncut
    assert "\\[See details\\]" in uncut and "<iframe>" not in uncut
    budget = len(render(one, q)) + 70
    clipped = render(full, q, max_chars=budget)
    assert len(clipped) <= budget < len(uncut)
    assert "Showing 1 of 2 verified vehicles" in clipped
    assert "Reply shortened" in clipped
    assert "27,012 mi" in clipped
    assert "$200 dealer fee included [1]" in clipped
    assert AD_URL in clipped and INDEX_URL in clipped
    assert "Second candidate" not in clipped and LOT_URL not in clipped
    assert full.rows == (first, second)
    with pytest.raises(ValidationError, match="omit private seller"):
        _claim(ref, "seller_name", "Synthetic Private Seller")


def test_refused_only_reply_links_human_path_without_inventory_claim() -> None:
    coverage = Coverage(
        source="copart", url=LOT_URL, read_at=AT, status="refused", reason="HTTP 403"
    )
    result = render(_report(coverage=(coverage,)), CarQuery(kind="listings"))
    assert "1 source reads · 1 refused" in result
    assert "No usable rows from these reads" in result
    assert "source total unknown" in result
    assert f"Open this public page in your browser. · <{LOT_URL}>" in result


def test_listing_sort_is_optional_and_scoped_to_listings() -> None:
    assert CarQuery(kind="listings").sort is None
    assert CarQuery(kind="listings", sort="distance").sort == "distance"
    with pytest.raises(ValidationError, match="sort is available for listings"):
        CarQuery(kind="history", vin=VIN, sort="price")


def test_usd_json_numbers_are_exact_and_require_evidence() -> None:
    ref = Ref(source="example", url=LOT_URL, read_at=AT, locator="anonymous report menu")
    amount = Decimal("12345.6789012345678901234")
    claim = _claim(ref, "report_price_usd", amount, "USD")
    row = Row(key="example/menu", kind="offer", refs=(ref,), claims=(claim,))
    encoded = report_json(_report(row))
    decoded = json.loads(encoded, parse_float=Decimal)
    assert decoded["rows"][0]["claims"][0]["value"] == amount
    assert decoded["rows"][0]["claims"][0]["refs"][0]["read_at"] == AT.isoformat()
    with pytest.raises(ValidationError):
        _claim(ref, "report_price_usd", "29.99", "USD")
    with pytest.raises(ValidationError):
        _claim(ref, "report_price_usd", Decimal("NaN"), "USD")
    with pytest.raises(ValidationError):
        Claim(field="ask_usd", value=0, unit="USD", refs=())
    with pytest.raises(ValidationError):
        Ref(source="example", url=LOT_URL, locator="menu", read_at=AT.replace(tzinfo=None))
    assert ref.read_at.tzinfo is UTC


def test_compare_keeps_five_vehicle_columns_under_default_budget() -> None:
    urls = tuple(f"https://www.autotrader.com/cars-for-sale/vehicle/{90000 + i}" for i in range(5))
    rows = []
    for i, url in enumerate(urls):
        ref = Ref(source="autotrader", url=url, read_at=AT, locator=f"vehicle {90000 + i}")
        rows.append(
            Row(
                key=f"autotrader/{90000 + i}",
                kind="listing",
                refs=(ref,),
                claims=(
                    _claim(ref, "make", "Toyota"),
                    _claim(ref, "model", "Camry"),
                    _claim(ref, "ask_usd", 20000 + i, "USD"),
                ),
            )
        )
    reply = render(_report(*rows), CarQuery(kind="compare", urls=urls))
    assert "Showing 5 of 5 verified vehicles" in reply
    price = next(line for line in reply.splitlines() if line.startswith("| Price |"))
    assert price.count(" ask |") == 5
    assert all(url in reply for url in urls)
