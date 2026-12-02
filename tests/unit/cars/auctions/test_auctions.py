"""Synthetic Documents exercising row ownership, amount basis and safe admission."""

from datetime import UTC, datetime
from textwrap import dedent

import pytest

from hearth.cars.analysis import analyze
from hearth.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.cars.registry import providers
from hearth.models import Document, Status

BAT = "https://bringatrailer.com/auctions/"
CAB = "https://carsandbids.com/past-auctions/"
BMW = "https://carsandbids.com/auctions/demo48aZ/1989-bmw-318i-touring"
COPART = "https://www.copart.com/lot/70000001/clean-title-2023-toyota-camry-xse-ca-van-nuys"
IAA = "https://www.iaai.com/VehicleListing/Toyota/Camry"
ARCHIVE = "https://bid.cars/en/lot/1-70000002/2014-Tesla-Model-S-VINREMOVED0000000"
IAA_ARCHIVE = "https://autoauctionhistory.com/automobile/tesla/model-3/demo123-tesla_model_3/"
CLASSIC = "https://www.classic.com/m/toyota/land-cruiser/60-series/"
AT = datetime(2026, 11, 26, 0, 47, tzinfo=UTC)


def parse(
    key: str,
    url: str,
    body: str,
    q: CarQuery,
    *,
    status: Status = "ok",
    http_status: int = 200,
    final_url: str | None = None,
    fetched_at: datetime = AT,
) -> Batch:
    provider = next((item for item in providers() if item.key == key), None)
    assert provider is not None, f"missing auction provider {key}"
    target = ReadTarget(source=key, url=url, role="subject")
    return provider.parse(
        q,
        target,
        Document(
            url=url,
            final_url=final_url or url,
            status=status,
            http_status=http_status,
            markdown=dedent(body).strip(),
            fetched_at=fetched_at,
        ),
    )


def values(batch: Batch, index: int = 0) -> dict[str, object]:
    return {claim.field: claim.value for claim in batch.rows[index].claims}


def test_active_bid_does_not_establish_sale() -> None:
    query = CarQuery(kind="listings", market="enthusiast", make="Ferrari", model="F12berlinetta")
    result = parse(
        "bat",
        BAT,
        """
        ### [8k-Mile 2014 Ferrari F12berlinetta](https://bringatrailer.com/listing/2014-ferrari-f12berlinetta-fixture-3/)
        Location: Van Nuys, CA, USA
        High Bid: $300,000 · 2 hours left
        No Reserve

        ### [2014 Ferrari F12berlinetta](https://bringatrailer.com/listing/2014-ferrari-f12berlinetta-fixture-2/)
        Location: Toronto, ON, Canada
        Current Bid: $50,000
    """,
        query,
    )
    assert len(result.rows) == 1
    row = values(result)
    assert row["current_bid_usd"] == 300000
    assert row["auction_state"] == "active"
    assert row["time_remaining"] == "2 hours left"
    assert "sold_price_usd" not in row


@pytest.mark.parametrize("kind", ["history", "listings"])
def test_sold_for_and_reserve_high_bid_remain_separate(kind: str) -> None:
    query = CarQuery.model_validate(
        {
            "kind": kind,
            "market": "enthusiast",
            "state": "sold" if kind == "listings" else None,
            "urls": (CAB,),
        }
    )
    result = parse(
        "cars_bids",
        CAB,
        f"""
        ### [1989 BMW 318i Touring M42 Swap]({BMW})
        Sold for $25,250
        11/25/26
        Vehicle Location: Van Nuys, CA

        ### [2021 Mercedes-AMG G63 Brabus Widestar](https://carsandbids.com/auctions/demo49aZ/2021-mercedes-amg-g63)
        Bid to $120,500
        11/25/26
        Reserve not met
        Vehicle Location: Orlando, FL
    """,
        query,
    )
    assert values(result)["sold_price_usd"] == 25250
    assert values(result)["event_date"] == "2026-11-25"
    assert len(result.rows) == 2
    assert values(result, 1)["high_bid_usd"] == 120500
    assert values(result, 1)["auction_state"] == "ended"
    assert "sold_price_usd" not in values(result, 1)


def test_detail_retains_service_record_and_odometer_qualifier_without_seller_text() -> None:
    result = parse(
        "cars_bids",
        BMW,
        """
        1989 BMW 318i Touring M42 Swap
        # 1989 BMW 318i Touring M42 Swap
        | VIN | VINREMOVED0000000 |
        | Mileage | 107,700 (Indicated) |
        | Title Status | Clean (CA) |
        | Seller Type | Private Party |
        | Seller | sample-handle |
        | Vehicle Location | Sacramento, CA |
        Sold for $25,250 on November 25, 2026
        ## Other Items Included
        - Service records
        ## Seller Notes
        - A mileage inconsistency was reported in June 2026. Call 202-555-0149.
        ## Comments
        [example-bidder](https://carsandbids.com/user/example-bidder) says it sold for $98,000.
    """,
        CarQuery(kind="history", urls=(BMW,)),
    )
    row = values(result)
    assert row["vin"] == "VINREMOVED0000000"
    assert row["indicated_miles"] == 107700
    assert row["service_records_label"] == "Service records"
    assert row["mileage_inconsistency_month"] == "2026-06"
    assert row["seller_type"] == "private"
    assert row["sold_price_usd"] == 25250
    assert row["event_date"] == "2026-11-25"
    assert all(
        private not in result.model_dump_json()
        for private in (
            "sample-handle",
            "202-555-0149",
            "example-bidder",
            "98,000",
        )
    )


def test_copart_schema_price_is_unclassified_and_zero_is_a_bid() -> None:
    read_at = datetime(2026, 11, 25, 19, tzinfo=UTC)
    result = parse(
        "copart",
        COPART,
        """
        **Product** 2023 Toyota Camry XSE
        - **Price** USD 90.00
        *Product facts from JSON-LD.*

        # 2023 Toyota Camry XSE
        Lot number: 70000001
        VIN: 4T1K61AK0PU******
        Sale Date: Wed. Nov 25, 2026 12:00 PM PST
        Current Bid:
        $0 USD
        Sale Location: CA - VAN NUYS
        Odometer: 98,439 mi (Actual)
        Title Code: CA - CERTIFICATE OF TITLE
        Estimated Retail Value: $23,980.00 USD
        Primary Damage: Front End
        Seller: sample private seller
    """,
        CarQuery(kind="value", market="salvage", topic="price", urls=(COPART,)),
        fetched_at=read_at,
    )
    row = values(result)
    assert row["current_bid_usd"] == 0
    assert row["unclassified_product_price_usd"] == 90
    assert row["retail_estimate_usd"] == 23980
    assert row["miles"] == 98439
    assert row["odometer_qualifier"] == "Actual"
    assert row["vin_completeness"] == "masked"
    assert row["event_date"] == "2026-11-25"
    assert "PST" in str(row["event_time"])
    assert "vin" not in row and "sold_price_usd" not in row
    refs = {claim.field: claim.refs[0] for claim in result.rows[0].claims}
    assert refs["current_bid_usd"].locator != refs["unclassified_product_price_usd"].locator
    assert refs["retail_estimate_usd"].read_at == read_at


def test_iaa_table_filters_model_year_trim_and_country() -> None:
    body = (
        "| Vehicle | Stock # | VIN | Branch | Odometer | Primary Damage | Pre-Bid |\n"
        "| --- | --- | --- | --- | --- | --- | --- |\n"
        "| 2019 Toyota Camry SE | [46000001](/VehicleDetail/46000001) | 4T1B11HK5KU****** | "
        "Seattle (WA) | 71,907 mi | Left Rear | $0 |\n"
        "| 2019 Toyota Camry SE | [46000002](/VehicleDetail/46000002) | | "
        "Toronto (ON) | 62,000 mi | Unknown | $800 |\n"
        "| 2019 Honda Civic SE | [46000003](/VehicleDetail/46000003) | | "
        "Seattle (WA) | 20,000 mi | Unknown | $450 |\n"
        "| 2019 Toyota Camry XSE | [46000004](/VehicleDetail/46000004) | | "
        "Seattle (WA) | 21,000 mi | Unknown | $200 |\n"
        "| 2019 Toyota Camry SE | [46000005](/VehicleDetail/46000005) | | "
        "Seattle (WA) | 22,000 mi | Unknown | |"
    )
    query = CarQuery(
        kind="listings",
        market="salvage",
        make="Toyota",
        model="Camry",
        years=(2019, 2019),
        trim="SE",
        urls=(IAA,),
    )
    batch = parse("iaa", IAA, body, query)
    result = analyze(query, (batch,))
    assert result.eligible == 1
    assert result.excluded == (("incompatible price basis", 1),)
    row = {c.field: c.value for c in result.rows[0].claims}
    assert row["stock_id"] == "46000001"
    assert row["damage"] == "Left Rear"
    assert row["miles"] == 71907
    assert "vin" not in row
    assert row["current_bid_usd"] == 0


def test_hidden_bid_does_not_pick_up_other_auctions_or_calculator() -> None:
    result = parse(
        "bidcars",
        ARCHIVE,
        """
        # 2014 Tesla Model S
        Auction: Copart
        Lot: 70000002
        Location: Philadelphia, PA
        VIN: VINREMOVED0000000
        Auction ended: 2022-06-21
        Final bid: Hidden
        ## Cost Calculator
        Final bid: $4,000
        ## Similar Lots
        ### 2015 Tesla Model S
        Final bid: $12,500
    """,
        CarQuery(kind="history", topic="salvage", vin="VINREMOVED0000000"),
    )
    assert len(result.rows) == 1
    row = values(result)
    assert row["event_date"] == "2022-06-21"
    assert row["venue"] == "Copart"
    assert row["vin"] == "VINREMOVED0000000"
    assert row["final_bid_visibility"] == "Hidden"
    assert "final_bid_usd" not in row and "sold_price_usd" not in row
    assert "Hidden" in result.coverage[0].reason


def test_archived_iaa_blanks_stay_blank_and_events_survive_vin_join() -> None:
    result = parse(
        "autoauctionhistory",
        IAA_ARCHIVE,
        """
        # 2018 Tesla Model 3
        ## Basic Information
        | VIN | VINREMOVED0000000 |
        | Lot # | 52176493 |
        | Auction | IAA |
        | Auction Date | 11/25/2026 |
        | Title Brand | Salvage |
        | Retail Value | $22,900 |
        | Final Bid | |
        ## Vehicle Details
        | Primary Damage | |
        | Odometer | |
        ## Similar Lots
        | Primary Damage | Front End |
        | Odometer | 56,920 mi |
        | Final Bid | $10,000 |
    """,
        CarQuery(kind="history", topic="salvage", vin="VINREMOVED0000000"),
    )
    row = values(result)
    assert row["title_label"] == "Salvage"
    assert row["retail_estimate_usd"] == 22900
    assert not set(row).intersection({"primary_damage", "miles", "final_bid_usd", "sold_price_usd"})

    # Same checksum-valid VIN appeared on another lot at a different venue and date.
    other_url = "https://bid.cars/en/lot/1-70000003/2018-Tesla-Model-3-VINREMOVED0000000"
    other = parse(
        "bidcars",
        other_url,
        """
        # 2018 Tesla Model 3
        VIN: VINREMOVED0000000
        Auction: Copart
        Auction ended: 2024-04-02
        Final bid: $9,800
    """,
        CarQuery(kind="history", vin="VINREMOVED0000000"),
    )
    assert values(other)["final_bid_usd"] == 9800
    assert "sold_price_usd" not in values(other)
    assert result.rows[0].key != other.rows[0].key
    assert values(other)["event_date"] != row["event_date"]
    assert values(other)["vin"] == row["vin"]


def test_classic_only_uses_dated_individual_sale() -> None:
    result = parse(
        "classic",
        CLASSIC,
        """
        # Toyota Land Cruiser 60 Series
        Average Sale: $24,000
        Highest Sale: $60,000
        ### 1988 Toyota Land Cruiser FJ62
        Sold $31,000 · Nov 22, 2026 · Van Nuys, CA, USA
        ### 1985 Toyota Land Cruiser FJ60
        For Sale $21,000 · Dec 5, 2026 · Austin, TX, USA
    """,
        CarQuery(kind="history", topic="sale", make="Toyota", model="Land Cruiser"),
    )
    assert len(result.rows) == 1
    assert values(result)["sold_price_usd"] == 31000
    assert values(result)["event_date"] == "2026-11-22"


@pytest.mark.parametrize(
    ("key", "url", "status", "code", "body", "expected"),
    [
        (
            "bidhistory",
            "https://en.bidhistory.org/",
            "ok",
            200,
            "# Verification failed\nPlease verify that you are human.",
            "refused",
        ),
        (
            "salvagesale",
            "https://www.salvagesale.com/jsp/s/search.ips?mode=closed",
            "blocked",
            405,
            "",
            "refused",
        ),
        (
            "salvagebid",
            "https://www.salvagebid.com/auction-results",
            "not_found",
            404,
            "",
            "not_found",
        ),
    ],
)
def test_explicit_refusals_and_not_found_are_current_coverage(
    key: str,
    url: str,
    status: Status,
    code: int,
    body: str,
    expected: str,
) -> None:
    result = parse(
        key, url, body, CarQuery(kind="history", urls=(url,)), status=status, http_status=code
    )
    assert result.rows == () and result.followups == ()
    assert result.coverage[0].status == expected
    assert result.coverage[0].read_at == AT
    if expected == "refused":
        assert result.coverage[0].human_action == "Open this public page in your browser."


def test_only_validated_routes_and_safe_automatic_sources() -> None:
    by_key = {p.key: p for p in providers()}
    q = CarQuery(kind="listings", market="salvage", make="Toyota", model="Camry")
    assert by_key["copart"].targets(q)[0].url.endswith("/vehicle-search-model/toyota/camry")
    assert by_key["iaa"].targets(q)[0].url == IAA
    assert by_key["iaa"].targets(q.model_copy(update={"zip": "98101"}))[0].url == IAA
    sold = q.model_copy(update={"state": "sold"})
    assert not any(
        by_key[key].targets(sold)
        for key in (
            "copart",
            "iaa",
            "bidcars",
            "autoauctionhistory",
            "statvin",
            "bidfax",
            "bidhistory",
            "salvagesale",
            "salvagebid",
            "abetter",
        )
    )
    assert by_key["salvagesale"].matches("https://www.salvagesale.com/jsp/s/search.ips?mode=closed")
    assert not by_key["salvagesale"].matches(
        "https://www.salvagesale.com/jsp/s/search.ips?mode=closed&redirect=https://example.com",
    )
    for url in (
        "http://www.copart.com/lot/70000001/demo",
        "https://www.copart.com.evil.com/lot/70000001/demo",
        "https://user@www.copart.com/lot/70000001/demo",
        "https://www.copart.com/lot/70000001/demo?token=secret",
        "https://www.copart.com/lot/70000001/demo#payment",
        "https://www.copart.com/lot/70000001/demo/bid",
    ):
        assert not by_key["copart"].matches(url)
