"""Small synthetic projections of public inventory Markdown."""

from urllib.parse import parse_qs, urlsplit

import pytest
from tests.unit.cars.marketplaces.fixtures import (
    AUTO,
    AUTO_INDEX,
    AUTOLIST,
    GURUS,
    HEMMINGS,
    LIST_VIN,
    STAMP,
    TRUE,
    VIN,
    Q,
    parse,
    values,
)

from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.marketplaces.coverage import InventoryCoverage
from hearth.offers.cars.marketplaces.listings import listings
from hearth.offers.cars.registry import providers


def test_autotempest_c01_binds_distance_cash_and_publisher() -> None:
    p = next(p for p in providers() if p.key == "autotempest")
    (target,) = p.targets(Q)
    assert parse_qs(urlsplit(target.url).query) == {
        "make": ["toyota"],
        "model": ["camry"],
        "zip": ["98101"],
        "radius": ["50"],
        "minyear": ["2019"],
        "maxyear": ["2022"],
        "minprice": ["10000"],
        "maxprice": ["25000"],
        "minmiles": ["25000"],
        "maxmiles": ["80000"],
    }
    batch = parse(
        "autotempest",
        target.url,
        """
## Carvana Results
- [Used 2022 Toyota Camry SE](/unused)
    [View vehicle](https://www.carvana.com/vehicle/717171?utm_source=synthetic)
    Auburn, WA · 22 mi from 98101
    48,964 miles
    $23,990
    $399/mo
    12 days ago

## Cars.com Results
### Used 2020 Toyota Camry SE
$20,000
43,500 miles
""",
        links=("https://www.autotrader.com/cars-for-sale/vehicle/717172",),
    )
    (row,) = batch.rows
    assert values(row, "ask_usd") == [23990]
    assert values(row, "miles") == [48964]
    assert values(row, "distance_mi") == [22]
    assert values(row, "origin_zip") == ["98101"]
    assert values(row, "condition") == ["used"]
    assert values(row, "location") == ["Auburn, WA"]
    assert values(row, "country") == ["US"]
    assert values(row, "origin_platform") == ["Carvana"]
    assert values(row, "days_listed") == []
    assert values(row, "listing_url") == ["https://www.carvana.com/vehicle/717171"]
    assert {ref.source for c in row.claims for ref in c.refs} == {"autotempest"}
    assert row.refs[0].read_at == STAMP
    assert batch.coverage[0].status == "partial"
    assert "unbound" in batch.coverage[0].reason
    assert not batch.followups


def test_autotempest_other_results_bind_by_the_card_title_link() -> None:
    provider = next(p for p in providers() if p.key == "autotempest")
    (target,) = provider.targets(Q)
    batch = parse(
        "autotempest",
        target.url,
        """
## Other Results
- [2020 Toyota Camry SE](https://www.cargurus.com/Cars/listing/787878?sourceContext=test&cgfv=1)
    $21,500
    44,319 mi.12 days on site
    Auburn, WA (22 mi. away)
- [2021 Toyota Camry LE](https://example.com/Cars/listing/717171)
    $20,000
""",
    )
    (row,) = batch.rows
    assert values(row, "listing_url") == ["https://www.cargurus.com/Cars/listing/787878"]
    assert values(row, "origin_platform") == ["CarGurus"]
    assert values(row, "ask_usd") == [21500]
    assert values(row, "miles") == [44319]
    assert values(row, "days_listed") == [12]
    assert values(row, "distance_mi") == []


def test_autotrader_card_scope_rounding_duplicate_and_beyond_radius() -> None:
    batch = parse(
        "autotrader",
        AUTO_INDEX,
        f"""
## 18 results
Search ZIP: 98101
- [Used 2019 Toyota Camry SE]({AUTO}) · Sponsored
    80K mi
    $22,807
    Lynnwood, WA · 20 mi away
    Price Drop: $450
    New arrival
- [Used 2019 Toyota Camry SE]({AUTO}?utm_source=synthetic)
    80K mi
    $22,807
    Lynnwood, WA · 20 mi away
    Price Drop: $450
- [New 2022 Toyota Corolla LE](/cars-for-sale/vehicle/302)
    $23,000
    10 mi
    Everett, WA · 26 mi away

## Beyond Radius
- [Used 2022 Toyota Camry SE](/cars-for-sale/vehicle/303)
    $22,900
    52,000 mi
    Bellingham, WA · 82 mi away
""",
    )
    by_id = {row.key.split("/")[-1]: row for row in batch.rows}
    assert len(batch.rows) == 3
    assert batch.coverage[0].source_total == 18
    assert "rounded mileage" in batch.coverage[0].reason
    assert "Beyond Radius" in batch.coverage[0].reason
    se = by_id["800000101"]
    (miles,) = [c for c in se.claims if c.field == "miles"]
    assert miles.value == 80000 and "rounded" in (miles.qualifier or "")
    assert values(se, "drop_usd") == [450]
    assert values(se, "prior_ask_usd") == []
    assert values(se, "days_listed") == []
    assert values(by_id["302"], "condition") == ["new"]
    assert values(by_id["302"], "model") == ["Corolla"]
    assert values(by_id["303"], "distance_mi") == [82]


def test_autotrader_dealer_distance_counts_from_the_zip_its_card_link_names() -> None:
    # Measured 2026-11-26 on the Dallas F-150 results: 29 cards printed "N mi. away" in the
    # dealer block after the card and no city; every card link carried zip=75201.
    vehicle = "https://www.autotrader.com/cars-for-sale/vehicle"
    markdown = f"""
## 250 Matches
Used[### 2020 Toyota Camry]({vehicle}/501?startYear=2019&zip=98101&clickType=spotlight)
- SE
- 41K mi
$22,500
---
Sponsored by Synthetic Motors
- 19 mi. away
- (555) 010-0100
Used[### 2021 Toyota Camry]({vehicle}/502?zip=98101)
- LE
- 30K mi
$23,100
---
Synthetic Auto Group
- 64 mi. away
Used[### 2021 Toyota Camry]({vehicle}/504?zip=98004)
- LE
- 31K mi
$23,300
---
- 12 mi. away
Used[## 2019 Toyota Camry]({vehicle}/503?zip=98101)
- XSE
- 55K mi
$21,000
"""
    q = CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101", radius_mi=50)
    batch = parse("autotrader", AUTO_INDEX, markdown, q=q)
    by_id = {row.key.split("/")[-1]: row for row in batch.rows}
    assert values(by_id["501"], "distance_mi") == [19]
    assert values(by_id["501"], "origin_zip") == ["98101"]
    assert values(by_id["501"], "location") == []
    assert values(by_id["502"], "distance_mi") == [64]
    assert values(by_id["504"], "origin_zip") == ["98004"]
    assert values(by_id["503"], "distance_mi") == []
    (read,) = listings(q, (batch,)).coverage
    assert isinstance(read, InventoryCoverage)
    # 501 is within 50 miles; 502 is outside; 504's distance is from another ZIP; 503 has none.
    assert (read.cards_read, read.in_bounds, read.unchecked) == (4, 1, 2)


def test_c15_c17_c18_comparison_rows_keep_bases_and_conflicts() -> None:
    q = CarQuery(kind="compare", vin=VIN)
    auto = parse(
        "autotrader",
        AUTO,
        f"""
# Used 2019 Toyota Camry SE
**Price:** $22,807
Good Price
Mileage: 35,112
VIN: {VIN}
Dealer location: Lynnwood, WA
Price includes $200 dealer fee. Tax and license excluded.

## Dealer Description
This sedan has 27,012 miles. Contact the seller at 202-555-0141.
""",
        q=q,
    )
    true = parse(
        "truecar",
        TRUE,
        f"""
# Used Toyota Camry
## [2019 Toyota Camry](/used-cars-for-sale/listing/{VIN}/2019-toyota-camry/)
SE Automatic
$22,807
Fair price
35,112 miles
Lynnwood, WA
Clean title · No accidents · 1 owner
Dealer fees and add-ons included
""",
        q=q,
    )
    (a,), (b,) = auto.rows, true.rows
    assert a.key != b.key
    assert values(a, "vin") == values(b, "vin") == [VIN]
    assert values(a, "ask_usd") == values(b, "ask_usd") == [22807]
    assert values(a, "deal_label") == ["Good Price"]
    assert values(b, "deal_label") == ["Fair price"]
    assert values(b, "trim") == ["SE Automatic"]
    assert values(b, "title_label") == ["Clean title"]
    assert values(b, "accident_label") == ["No accidents"]
    assert values(b, "owners") == [1]
    assert values(a, "doc_fee_usd") == [200]
    assert values(a, "tax_basis") == ["Tax and license excluded"]
    assert values(a, "fee_basis") == ["Price includes $200 dealer fee"]
    assert [(c.value, c.qualifier) for c in a.claims if c.field == "miles"] == [
        (35112, "listing field"),
        (27012, "dealer description"),
    ]
    assert len({c.refs for c in a.claims if c.field == "miles"}) == 2
    assert "555-0141" not in auto.model_dump_json()


def test_truecar_shipped_vehicle_stays_physical_and_origin_is_visible() -> None:
    batch = parse(
        "truecar",
        TRUE,
        f"""
## Shipping to 98101
- [2019 Toyota Camry SE Automatic](/used-cars-for-sale/listing/{VIN}/2019-toyota-camry/)
    $15,200
    71,500 miles
    Miami, FL
    Delivery to Seattle, WA · 2,732 mi away
    Shipping: $699
""",
    )
    (row,) = batch.rows
    assert values(row, "location") == ["Miami, FL"]
    assert values(row, "shipping_usd") == [699]
    assert values(row, "origin_zip") == []
    assert "requested ZIP" in batch.coverage[0].reason


def test_autolist_same_path_fragment_and_price_history() -> None:
    url = AUTOLIST + "#limit=20&radius=50&vin=" + LIST_VIN
    inventory = parse(
        "autolist",
        AUTOLIST,
        f"""
### [Used 2025 Toyota Camry SE](#limit=20&radius=50&vin={LIST_VIN})
$29,088
15,402 mi
Seattle, WA
""",
    )
    assert values(inventory.rows[0], "listing_url") == [url]
    detail = parse(
        "autolist",
        url,
        """
# Used 2025 Toyota Camry SE
$29,088
$647 above average
15,402 mi
Seattle, WA

## Price History
5
Days on market
No price change history
""",
        q=CarQuery(kind="history", vin=LIST_VIN),
    )
    (row,) = detail.rows
    assert values(row, "vin") == [LIST_VIN]
    assert values(row, "days_listed") == [5]
    assert values(row, "price_history_label") == ["No price change history"]
    assert values(row, "market_delta_usd") == [647]
    assert values(row, "prior_ask_usd") == values(row, "drop_usd") == []
    assert row.refs[0].url == url


def test_autotrader_subject_uses_h1_and_keeps_fields_across_sections() -> None:
    reply = parse(
        "autotrader",
        AUTO,
        f"""
Used 2019 Toyota Camry SE
Gallery image
# Used 2019 Toyota Camry SE
30,000 mi
## Highlights
Good Price
## Pricing
Asking price: $20,000
Stock #ABC123 VIN: {VIN}
## Dealer Description
This Camry has 25,000 miles.
## Similar vehicles
### [Used 2019 Toyota Camry SE](/cars-for-sale/vehicle/123456789)
Asking price: $5,000
""",
        q=CarQuery(kind="history", vin=VIN),
    )
    (row,) = reply.rows
    assert values(row, "vin") == [VIN]
    assert values(row, "ask_usd") == [20000]
    assert set(values(row, "miles")) == {25000, 30000}


def test_cargurus_keeps_card_bound_zip_distinct_from_requested_zip() -> None:
    batch = parse(
        "cargurus",
        GURUS,
        """
# 21 listings
### [2019 Toyota Camry SE](/details/58012?zip=98121)
$20,999
55,501 mi
Great Deal
Seattle, WA (8 mi away)
### 2020 Toyota Camry LE
$19,900
69,980 mi
""",
        links=("https://www.cargurus.com/details/58013",),
    )
    (row,) = batch.rows
    assert values(row, "origin_zip") == ["98121"]
    assert values(row, "distance_mi") == [8]
    assert values(row, "listing_url") == ["https://www.cargurus.com/details/58012"]
    assert batch.coverage[0].source_total == 21
    assert "requested ZIP" in batch.coverage[0].reason
    assert not batch.followups


def test_hemmings_filter_is_not_seller_evidence_and_make_offer_is_unpriced() -> None:
    batch = parse(
        "hemmings",
        HEMMINGS,
        """
## 230 results
Private Seller
### [1965 Ford Mustang GT Convertible](/classifieds/listing/1965-ford-mustang-88002005)
Gaylordsville, CT
Asking price: $50,925
Seller: Synthetic Name · 202-555-0142

### [1964 Chevrolet Impala](/classifieds/listing/1964-chevrolet-impala-88002006)
Dayton, OH
Make Offer
""",
        q=CarQuery(kind="listings", market="enthusiast", years=(1960, 1969)),
    )
    first, second = batch.rows
    assert values(first, "ask_usd") == [50925]
    assert values(first, "location") == ["Gaylordsville, CT"]
    assert values(first, "seller_type") == ["unknown"]
    assert values(second, "ask_usd") == []
    assert batch.coverage[0].source_total == 230
    assert not any(x in batch.model_dump_json() for x in ("Synthetic Name", "555-0142"))


@pytest.mark.parametrize(
    ("key", "url", "http", "markdown", "expected"),
    [
        ("cars_com", "https://www.cars.com/shopping/results/?stock_type=used", 403, "", "refused"),
        (
            "iseecars",
            "https://www.iseecars.com/used_cars-t5989-used-toyota-camry-seattle",
            404,
            "",
            "not_found",
        ),
        (
            "craigslist",
            "https://seattle.craigslist.org/search/cta?query=toyota+camry",
            200,
            "",
            "empty",
        ),
        (
            "truecar",
            f"https://www.truecar.com/used-cars-for-sale/listing/{VIN}/2019-toyota-camry/",
            403,
            "",
            "refused",
        ),
        (
            "cargurus",
            "https://www.cargurus.com/details/800000201",
            200,
            "# Verification failed\n\nPlease verify you are human.",
            "refused",
        ),
        ("autotrader", AUTO, 200, "# Sign in to continue", "refused"),
    ],
)
def test_coverage_is_from_the_read(
    key: str, url: str, http: int, markdown: str, expected: str
) -> None:
    batch = parse(key, url, markdown, http_status=http)
    assert not batch.rows and not batch.followups
    (coverage,) = batch.coverage
    assert coverage.url == url
    assert coverage.read_at == STAMP
    assert coverage.status == expected
    if expected == "refused":
        assert coverage.human_action == "Open this public page in your browser."


def test_unproven_routes_and_private_parameters_are_not_scheduled() -> None:
    by_key = {p.key: p for p in providers()}
    for key in ("cars_com", "craigslist", "cargurus", "iseecars", "carsforsale"):
        assert not by_key[key].targets(Q)
    assert not by_key["autotrader"].targets(Q.model_copy(update={"zip": "02108"}))
    p = by_key["autotrader"]
    for url in (
        AUTO + "?seller_name=hidden",
        AUTO + "?redirect=https://example.com",
        AUTO.replace("www.autotrader.com", "www.autotrader.com.example.com"),
        AUTO.replace("https://", "https://user@"),
        AUTO.replace("/vehicle/", "/checkout/"),
    ):
        assert not p.matches(url)
