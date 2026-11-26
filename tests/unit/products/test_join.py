"""The summary, variants, aggregator join and price check on synthetic listings."""

from datetime import UTC, datetime
from decimal import Decimal

from hearth.cars.contracts import Ref
from hearth.products.contracts import Listing
from hearth.products.join import assemble
from hearth.products.query import ProductQuery

AT = datetime(2026, 11, 26, tzinfo=UTC)


def _row(source: str, store: str, title: str, price: str, **extra: object) -> Listing:
    ref = Ref(source=source, url=f"https://{source}.example.com/s", read_at=AT, locator="card")
    fields: dict[str, object] = {
        "source": source,
        "store": store,
        "title": title,
        "price": Decimal(price),
        "url": f"https://{source}.example.com/p/{abs(hash((title, price, store)))}",
        "ref": ref,
    }
    return Listing.model_validate({**fields, **extra})


SONY = ProductQuery(model="Sony WH-1000XM6", features=("black",))
BLACK = "Sony WH-1000XM6 Headphones - Black"


def test_summary_counts_only_confirmed_offers_cheapest_first() -> None:
    rows = (
        _row("shopa", "Shop A", BLACK, "399.99"),
        _row(
            "shopb",
            "Shop B",
            BLACK,
            "348.00",
            regular=Decimal("458.00"),
            regular_label="was",
            sale=True,
        ),
        _row("shopc", "Shop C", BLACK, "379.00"),
        _row("shopc", "Shop C", "Earpads for Sony WH-1000XM6 - Black", "39.99"),
        _row("shopc", "Shop C", "Sony WH-1000XM6 Headphones - Silver", "300.00"),
        _row("shopa", "Shop A", "Restored Sony WH-1000XM6 Headphones - Black", "266.00"),
    )
    report = assemble(SONY, rows, (), ())
    assert [o.listing.price for o in report.offers] == [
        Decimal("348.00"),
        Decimal("379.00"),
        Decimal("399.99"),
    ]
    assert report.summary is not None
    assert (report.summary.stores, report.summary.lowest, report.summary.lowest_store) == (
        3,
        Decimal("348.00"),
        "Shop B",
    )
    assert report.summary.median == Decimal("379.00")
    left = dict(report.left_out)
    assert left["accessories"] == 1
    assert left["without 'black'"] == 1
    assert left["refurbished, open box or used"] == 1
    assert (report.offers_read, report.matched, report.stores) == (6, 3, 3)


def test_variants_are_named_not_mixed() -> None:
    dyson = ProductQuery(model="Dyson V15 Detect")
    rows = (
        _row("a", "A", "Dyson V15 Detect Absolute Cordless Vacuum", "649.99"),
        _row("b", "B", "Dyson V15 Detect Absolute Cordless Vacuum", "699.99"),
        _row("b", "B", "Dyson V15 Detect Extra Cordless Vacuum", "599.99"),
    )
    report = assemble(dyson, rows, (), ())
    assert {(v.name, v.offers, v.lowest) for v in report.variants} == {
        ("absolute", 2, Decimal("649.99")),
        ("extra", 1, Decimal("599.99")),
    }
    assert report.summary is not None and report.summary.median is None


def test_aggregator_row_joins_the_merchants_own_row() -> None:
    own = _row("shopb", "Shop B", BLACK, "348.00")
    via = _row("agg", "Shop B", BLACK, "348.00", via="Aggregator")
    other = _row("agg", "Shop D", BLACK, "359.99", via="Aggregator")
    report = assemble(SONY, (own, via, other), (), ())
    assert [(o.listing.store, o.also_via) for o in report.offers] == [
        ("Shop B", ("Aggregator",)),
        ("Shop D", ()),
    ]


def test_far_below_price_is_flagged_and_kept_out_of_the_summary() -> None:
    rows = tuple(
        _row(s, s.upper(), BLACK, p)
        for s, p in (("a", "348.00"), ("b", "352.00"), ("c", "360.00"), ("d", "120.00"))
    )
    report = assemble(SONY, rows, (), ())
    flagged = [o for o in report.offers if o.flags]
    assert [o.listing.price for o in flagged] == [Decimal("120.00")]
    assert flagged[0].flags == ("check: far below the others",)
    assert report.summary is not None and report.summary.lowest == Decimal("348.00")


def test_nothing_found_has_no_summary() -> None:
    report = assemble(
        ProductQuery(model="Zorbix QX-9000"), (_row("a", "A", BLACK, "348.00"),), (), ()
    )
    assert (report.matched, report.summary, report.offers) == (0, None, ())


def test_aggregator_row_takes_the_store_rows_condition() -> None:
    q = ProductQuery(model="iPad Air 11 M3")
    own = _row("shop", "Shop", "Pre-Owned Apple iPad Air 11-inch M3 128GB Space Gray", "640.00")
    via = _row("agg", "Shop", "Apple iPad Air 11-inch M3 128GB", "640.00", via="Aggregator")
    report = assemble(q, (own, via), (), ())
    assert report.offers == ()
    assert dict(report.left_out) == {"refurbished, open box or used": 1}
