"""Category questions: rows with every asked feature, grouped into distinct products."""

from datetime import UTC, datetime
from decimal import Decimal

from hearth.offers.cars.contracts import Ref
from hearth.offers.products.category import CategoryQuery, group
from hearth.offers.products.contracts import Listing

AT = datetime(2026, 11, 26, tzinfo=UTC)


def _row(source: str, store: str, title: str, price: str, via: str | None = None) -> Listing:
    ref = Ref(source=source, url=f"https://{source}.example.com/s", read_at=AT, locator="card")
    return Listing(
        source=source,
        store=store,
        title=title,
        price=Decimal(price),
        condition_text="New",
        url=f"https://{source}.example.com/p/{abs(hash(title))}",
        ref=ref,
        via=via,
    )


# Titles read live on 2026-11-26 for "65 inch OLED TV".
ROWS = (
    _row(
        "walmart",
        "Walmart",
        'LG 65" C5 Series 4K UHD OLED evo AI Smart webOS 25 TV, OLED65C5PUA',
        "1239.95",
    ),
    _row(
        "bestbuy",
        "Best Buy",
        'LG - 65" Class C5 Series OLED evo 4K UHD Smart webOS TV (2025)',
        "1299.99",
    ),
    _row("bhphoto", "B&H Photo", 'Samsung S85H 65" 4K HDR Smart OLED TV', "1197.99"),
    _row("newegg", "Newegg", "Samsung S85H OLED 65-Inch 4K Smart TV - QN65S85HAEXZA", "1197.99"),
    _row("target", "Target", 'Roku 65" Select Series 4K QLED HDR Smart Roku TV', "349.99"),
    _row("walmart", "Walmart", "Full Motion TV Wall Mount for 65 inch OLED TVs", "39.99"),
    _row("bing", "Abt", "LG OLED Evo AI G6 4K 65-Inch Smart TV", "1999.99", via="Bing Shopping"),
    _row(
        "newegg",
        "Newegg",
        'Samsung QN65S85HAEXZA 65" 4K OLED Smart TV with a 2 Year Amber Protection Plan (2026)',
        "1197.99",
    ),
)
OLED = CategoryQuery(query="65 inch OLED TV", features=("65 inch", "OLED"))


def test_rows_group_into_distinct_products_across_stores() -> None:
    report = group(OLED, ROWS, (), ())
    names = [(p.key, p.stores, p.lowest, p.store) for p in report.products]
    assert names == [
        ("samsung s85h 65", 2, Decimal("1197.99"), "B&H Photo"),
        ("lg c5 65", 2, Decimal("1239.95"), "Walmart"),
        ("lg g6 65", 1, Decimal("1999.99"), "Abt via Bing Shopping"),
    ]
    lg = report.products[1]
    assert lg.model_number == "OLED65C5PUA"
    assert {"65 inch", "4K", "OLED"} <= set(lg.specs)
    assert report.products[2].confirmed is False
    left = dict(report.left_out)
    assert left == {"without 'OLED'": 1, "accessories": 1, "bundles": 1}


def test_price_bounds_apply_before_grouping() -> None:
    capped = OLED.model_copy(update={"max_price": Decimal(1200)})
    report = group(capped, ROWS, (), ())
    assert [p.key for p in report.products] == ["samsung s85h 65"]


def test_a_title_that_starts_with_its_size_keeps_its_brand() -> None:
    rows = (
        _row(
            "walmart", "Walmart", "65 Inch Class LG OLED AI B6 4K Smart TV OLED65B6GUA", "1199.99"
        ),
        _row("newegg", "Newegg", "LG OLED B6 4K 65-Inch Smart TV - OLED65B6GUA", "1199.99"),
    )
    report = group(OLED, rows, (), ())
    assert [(p.key, p.stores) for p in report.products] == [("lg b6 65", 2)]


def test_a_size_in_the_query_is_required_whether_or_not_features_are_given() -> None:
    rows = (
        _row(
            "walmart",
            "Walmart",
            'LG 55" C5 Series 4K UHD OLED evo AI Smart webOS 25 TV, OLED55C5PUA',
            "937.95",
        ),
        _row(
            "walmart",
            "Walmart",
            "Samsung 65 Class S90H Series OLED 4K UHD Samsung Vision AI Smart Tizen TV 2026",
            "1397.99",
        ),
    )
    for q in (
        CategoryQuery(query="65 inch OLED TV", features=("OLED",)),
        CategoryQuery(query="65 inch OLED TV"),
    ):
        report = group(q, rows, (), ())
        assert [p.key for p in report.products] == ["samsung s90h 65"]
        assert dict(report.left_out) == {"without '65 inch'": 1}


def test_a_label_is_the_brand_and_the_model_never_a_measure() -> None:
    # Titles read live on 2026-11-26 for "robot vacuum with mop" with make Roborock.
    titles = (
        "Roborock Q7 series Robot Vacuum and Mop Combo, 8000Pa Suction, Dual Anti-Tangle System",
        "Roborock Q7 L5 Robot Vacuum And Mop, 8,000Pa Suction, Dual Anti-Tangle System",
        "Roborock QV 35S Robot Vacuum And Mop, 10,000Pa Suction Vacuum Cleaner, Self-Emptying",
        "Roborock Qrevo Series 2 ProSE Robot Vacuum and Mop, 19,000Pa Suction, FlexiArm Edge",
    )
    rows = tuple(_row("walmart", "Walmart", t, str(100 + i)) for i, t in enumerate(titles))
    report = group(
        CategoryQuery(query="robot vacuum with mop", features=("Roborock",)), rows, (), ()
    )
    assert [p.label for p in report.products] == [
        "Roborock Q7",
        "Roborock Q7 L5",
        "Roborock QV 35S",
        "Roborock Qrevo Series 2 ProSE",
    ]
    assert all(p.model_number is None for p in report.products)


def test_a_model_number_joins_the_longest_series_it_holds() -> None:
    rows = (
        _row("walmart", "Walmart", 'Samsung 65" Class S85H Series OLED 4K Smart TV', "1197.99"),
        _row("bing", "Macy's", 'Samsung S85HA 65" OLED 4K Smart TV', "1199.99", via="Bing"),
        _row("bing", "Macy's", 'Samsung QN65S85HA 65" OLED 4K Smart TV', "1197.99", via="Bing"),
    )
    report = group(CategoryQuery(query="65 inch OLED TV"), rows, (), ())
    assert sorted((p.key, p.offers) for p in report.products) == [
        ("samsung s85h 65", 1),
        ("samsung s85ha 65", 2),
    ]


def test_category_quotes_require_the_requested_condition_on_the_offer() -> None:
    item = ROWS[0]
    unknown = item.model_copy(update={"condition_text": None})
    used = item.model_copy(update={"condition": "used", "condition_text": None})
    assert not group(OLED, (unknown, used), (), ()).products
    assert group(OLED.model_copy(update={"market": "used"}), (unknown, used), (), ()).matched == 1
