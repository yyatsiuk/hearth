"""The summary, variants, aggregator join and price check on synthetic listings."""

from datetime import UTC, datetime
from decimal import Decimal

from hearth.cars.contracts import Coverage, Ref
from hearth.products.contracts import Listing
from hearth.products.join import assemble
from hearth.products.query import ProductQuery
from hearth.products.render import render

AT = datetime(2026, 11, 26, tzinfo=UTC)


def _row(source: str, store: str, title: str, price: str, **extra: object) -> Listing:
    ref = Ref(source=source, url=f"https://{source}.example.com/s", read_at=AT, locator="card")
    fields: dict[str, object] = {
        "source": source,
        "store": store,
        "title": title,
        "price": Decimal(price),
        "condition_text": "New",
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


def test_lowest_is_a_store_page_price_and_an_aggregator_only_price_is_a_clause() -> None:
    rows = (
        _row("shopb", "Shop B", BLACK, "348.00"),
        _row("shopc", "Shop C", BLACK, "350.00"),
        _row("agg", "Walmart", BLACK, "295.99", via="Aggregator"),
        _row("agg", "Shop D", BLACK, "359.99", via="Aggregator"),
    )
    report = assemble(SONY, rows, (), ())
    summary = report.summary
    assert summary is not None
    assert (summary.lowest, summary.lowest_store) == (Decimal("348.00"), "Shop B")
    assert (summary.median, summary.median_of) == (Decimal("349.00"), 2)
    assert (summary.unconfirmed, summary.unconfirmed_store, summary.unconfirmed_via) == (
        Decimal("295.99"),
        "Walmart",
        "Aggregator",
    )
    assert (summary.stores, summary.store_pages) == (4, 2)
    assert [o.listing.via for o in report.offers] == [None, None, "Aggregator", "Aggregator"]


def test_an_aggregator_price_the_store_page_contradicts_gives_way_with_a_note() -> None:
    own = _row("walmart", "Walmart", BLACK, "348.00")
    via = _row("agg", "Walmart", BLACK, "295.99", via="Aggregator")
    report = assemble(SONY, (own, via), (), ())
    assert [(o.listing.price, o.note) for o in report.offers] == [
        (Decimal("348.00"), "Aggregator lists $295.99; Walmart's page says $348.00")
    ]
    assert report.summary is not None and report.summary.unconfirmed is None


def test_only_aggregator_prices_leave_no_confirmed_lowest() -> None:
    via = _row("agg", "Shop D", BLACK, "359.99", via="Aggregator")
    report = assemble(SONY, (via,), (), ())
    assert report.summary is not None
    assert (report.summary.lowest, report.summary.unconfirmed) == (None, Decimal("359.99"))


def test_a_carrier_price_is_left_out_unless_asked() -> None:
    q = ProductQuery(model="iPhone 17", features=("256GB",))
    rows = (
        _row("agg", "Walmart", "Verizon iPhone 17 256Gb Black", "25.81", via="Aggregator"),
        _row("agg", "NFM", "Apple iPhone 17 256GB - Black", "929.00", via="Aggregator"),
    )
    report = assemble(q, rows, (), ())
    assert [o.listing.price for o in report.offers] == [Decimal("929.00")]
    assert dict(report.left_out) == {"locked to a carrier": 1}


def test_versions_give_a_lowest_each_and_no_single_lowest() -> None:
    dyson = ProductQuery(model="Dyson V15 Detect")
    rows = (
        _row("a", "A", "Dyson V15 Detect Absolute Cordless Vacuum", "649.99"),
        _row("b", "B", "Dyson V15 Detect Extra Cordless Vacuum", "599.99"),
        _row("c", "C", "Dyson V15 Detect Cordless Vacuum", "549.99"),
    )
    report = assemble(dyson, rows, (), ())
    assert report.summary is not None
    assert (report.summary.lowest, report.summary.by_version) == (None, True)
    assert {v.name: v.lowest for v in report.variants}["absolute"] == Decimal("649.99")


def _coverage(source: str, status: str, reason: str) -> Coverage:
    url = f"https://{source}.example.com/search?q=x"
    return Coverage(source=source, url=url, read_at=AT, status=status, reason=reason)


def test_stores_not_read_are_named_in_the_first_line() -> None:
    coverage = (
        _coverage("walmart", "refused", "Refused 6 minutes ago, not asked again."),
        _coverage("target", "refused", "Refused 6 minutes ago, not asked again."),
        _coverage("bestbuy", "error", "Public read failed: read timed out."),
        _coverage("shopb", "ok", "1 offers."),
    )
    report = assemble(SONY, (_row("shopb", "Shop B", BLACK, "348.00"),), coverage, ())
    assert (report.stores_asked, len(report.not_read)) == (4, 3)
    first, second = render(report).splitlines()[:2]
    assert "1 of 4 stores read; Walmart and Target not asked: refused 6 minutes ago" in first
    assert "Best Buy: read timed out" in first
    assert "lowest $348.00 at Shop B of the stores read" in second


def test_a_console_with_a_game_the_call_also_found_is_a_bundle() -> None:
    switch = ProductQuery(model="Nintendo Switch 2")
    rows = (
        _row("walmart", "Walmart", "Nintendo Switch 2 System", "499.00"),
        _row("target", "Target", "Mario Kart World - Nintendo Switch 2", "79.99"),
        _row(
            "walmart",
            "Walmart",
            "Nintendo Switch 2 Gaming Console with Mario Kart World & Super Mario Party Jamboree",
            "668.95",
        ),
    )
    report = assemble(switch, rows, (), ())
    assert [o.listing.price for o in report.offers] == [Decimal("499.00")]
    assert dict(report.left_out) == {"bundles": 1, "other products": 1}


def test_a_store_with_no_condition_cannot_consume_a_labeled_aggregator_lead() -> None:
    own = _row("shop", "Shop", BLACK, "199.99", condition_text=None)
    via = _row("bing", "Shop", BLACK, "199.99", condition="new", via="Bing Shopping")
    report = assemble(SONY, (own, via), (), ())
    assert report.matched == 1 and report.offers[0].listing.via == "Bing Shopping"
    assert report.summary is not None and report.summary.lowest is None
