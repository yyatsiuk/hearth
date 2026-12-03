"""Adversarial synthetic auction pages."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError
from tests.unit.cars.auctions.test_auctions import ARCHIVE, BAT, BMW, COPART, IAA, parse, values

from hearth.offers.cars.contracts import CarQuery


def test_stock_number_without_a_bound_vehicle_link_is_not_an_offer() -> None:
    result = parse(
        "iaa",
        IAA,
        """
        ### 2019 Toyota Camry SE
        Stock #: 46000001
        VIN: 4T1B11HK5KU\\*\\*\\*\\*\\*\\*
        Auction Branch: Seattle (WA)
        Odometer: 71,907 mi (Actual)
        Primary Damage: Left Rear
        Pre-Bid: $300

        ### 2019 Toyota Camry SE
        Stock #: 46000002
        Branch: Toronto (ON)
        Odometer: 30,000 mi
        Pre-Bid: $400
        """,
        CarQuery(kind="listings", market="salvage", make="Toyota", model="Camry"),
    )
    assert not result.rows


def test_seller_notes_cannot_supply_the_official_sale() -> None:
    result = parse(
        "cars_bids",
        BMW,
        """
        # 1989 BMW 318i Touring
        Bid to $9,000
        Nov 25, 2026
        ## Seller Notes
        Sold for $25,250
        ## Other Items Included
        - Service records
    """,
        CarQuery(kind="history", topic="sale", urls=(BMW,)),
    )
    assert values(result)["high_bid_usd"] == 9000
    assert values(result)["service_records_label"] == "Service records"
    assert "sold_price_usd" not in values(result)


def test_closed_salvage_card_is_not_active_even_with_a_visible_old_bid() -> None:
    index = "https://www.copart.com/vehicle-search-model/toyota/camry"
    result = parse(
        "copart",
        index,
        f"""
        ### [2023 Toyota Camry XSE]({COPART})
        Lot #: 70000001
        Yard: CA - VAN NUYS
        Auction Ended
        Current Bid: $7,200
        """,
        CarQuery(kind="listings", market="salvage"),
    )
    assert result.rows == ()


def test_lot_url_only_supplies_id_to_matching_visible_subject() -> None:
    batch = parse(
        "copart",
        COPART,
        """
        ## 2020 Honda Civic
        Current Bid: $600

        # 2023 Toyota Camry XSE
        Lot Number: 70000001
        Current Bid: $0
        Yard: CA - VAN NUYS
    """,
        CarQuery(kind="value", topic="price", urls=(COPART,)),
    )
    assert values(batch)["model"] == "Camry"
    assert values(batch)["current_bid_usd"] == 0


def test_neighbor_without_markdown_heading_never_supplies_final_bid() -> None:
    batch = parse(
        "bidcars",
        ARCHIVE,
        """
        # 2014 Tesla Model S
        VIN: 5YJSA1H15EFZZ0001
        Auction: Copart
        Auction ended: 2022-06-21
        ## More vehicles from this auction
        2015 Tesla Model S
        Final bid: $10,000
    """,
        CarQuery(kind="history", vin="5YJSA1H15EFZZ0001"),
    )
    assert "final_bid_usd" not in values(batch)


def test_explicit_reserve_status_blocks_conflicting_sale_label() -> None:
    batch = parse(
        "cars_bids",
        BMW,
        """
        # 1989 BMW 318i Touring
        Sold for $25,250 on November 25, 2026
        Reserve Status: Reserve Not Met
    """,
        CarQuery(kind="history", topic="sale", urls=(BMW,)),
    )
    assert "sold_price_usd" not in values(batch)


def test_past_scheduled_lot_cannot_enter_active_inventory() -> None:
    batch = parse(
        "copart",
        COPART,
        """
        # 2023 Toyota Camry XSE
        Lot Number: 70000001
        Yard: CA - VAN NUYS
        Sale Date: June 21, 2022
        Current Bid: $600
    """,
        CarQuery(kind="listings", market="salvage", urls=(COPART,)),
    )
    assert not batch.rows


def test_explicit_non_us_country_overrides_apparent_us_state() -> None:
    batch = parse(
        "bat",
        BAT,
        """
        ### [2014 Ferrari F12berlinetta](/listing/2014-ferrari-f12berlinetta-fixture-3/)
        Location: Windsor, CA
        Country: Canada
        Current Bid: $50,000
    """,
        CarQuery(kind="listings", market="enthusiast"),
    )
    assert not batch.rows


def test_bat_flattened_card_pairs_bid_with_clock_and_us_marker() -> None:
    batch = parse(
        "bat",
        BAT,
        """
        ## [2014 Ferrari F12berlinetta](/listing/2014-ferrari-f12berlinetta-fixture-3/)

        USA

        Bid: USD $300,000   1 day
    """,
        CarQuery(kind="listings", market="enthusiast"),
    )
    row = values(batch)
    assert row["current_bid_usd"] == 300000
    assert row["time_remaining"] == "1 day"
    assert row["country"] == "US"


def test_cars_bids_leading_outcome_links_bind_to_their_own_vehicle() -> None:
    batch = parse(
        "cars_bids",
        "https://carsandbids.com/past-auctions/",
        f"""
        - [Sold for $25,250]({BMW})

          [1989 BMW 318i Touring]({BMW})

          Ended 11/25/26

        - [Bid to $120,500](/auctions/sample83/2021-mercedes-amg-g63)

          [2021 Mercedes-AMG G63](/auctions/sample83/2021-mercedes-amg-g63)

          Ended 11/24/26
    """,
        CarQuery(kind="history", topic="sale", urls=(BMW,)),
    )
    assert values(batch)["sold_price_usd"] == 25250
    assert values(batch)["event_date"] == "2026-11-25"
    assert values(batch, 1)["high_bid_usd"] == 120500
    assert values(batch, 1)["event_date"] == "2026-11-24"
    assert "sold_price_usd" not in values(batch, 1)


def test_cars_bids_stats_after_notes_and_miles_shown_are_scoped() -> None:
    batch = parse(
        "cars_bids",
        BMW,
        """
        # 1989 BMW 318i Touring
        Mileage
        107,700 Miles Shown
        #### Other Items Included in Sale
        - Service records
        #### Seller Notes
        - A mileage discrepancy was reported in June 2026.
        ### Closed Auction Stats
        #### Sold to

        $25,250

        - example-handle
    """,
        CarQuery(kind="history", urls=(BMW,)),
    )
    row = values(batch)
    assert row["indicated_miles"] == 107700
    assert row["service_records_label"] == "Service records"
    assert row["mileage_inconsistency_month"] == "2026-06"
    assert row["sold_price_usd"] == 25250
    assert "example-handle" not in batch.model_dump_json()


def test_closed_archive_banner_records_date_and_ignores_estimator() -> None:
    batch = parse(
        "bidcars",
        ARCHIVE,
        """
        ## 2014 Tesla Model S
        # 5YJSA1H15EFZZ0001
        [Copart](https://www.copart.com/)
        - Location: Philadelphia (PA)
        **You are watching archived offer.** Auction ended on Tuesday, June 21, 2022.
        Bidding

        Vehicle information

        Final bid

        Hidden
        #### Final Price Estimator
        Final Bid: $10,000
    """,
        CarQuery(kind="history", vin="5YJSA1H15EFZZ0001"),
    )
    assert values(batch)["event_date"] == "2022-06-21"
    assert values(batch)["final_bid_visibility"] == "Hidden"
    assert values(batch)["location"] == "Philadelphia, PA"
    assert "final_bid_usd" not in values(batch)


def test_archive_basic_information_retains_embedded_venue_and_date() -> None:
    url = "https://autoauctionhistory.com/automobile/tesla/model-3/demo123-tesla_model_3/"
    batch = parse(
        "autoauctionhistory",
        url,
        """
        ## Similar Lots
        ### 2017 Tesla Model S
        | Primary Damage | Left Rear |

        | Basic Information | Basic Information |
        | --- | --- |
        | Lot | iaai #88002004 |
        | Auction Date | 2026/11/25, Wednesday |
        | VIN | **5YJ3E1EB7JFZZ0002** |
        | Primary Damage | |
        | Odometer | |
        | Title State/Type: | Salvage |
        | Retail Value | $22,900 |
        | Vehicle Details | |
        | Brand | TESLA |
        | Model | MODEL 3 |
        | Year | 2018 |
    """,
        CarQuery(kind="history", vin="5YJ3E1EB7JFZZ0002"),
    )
    assert values(batch)["venue"] == "IAA"
    assert values(batch)["lot_id"] == "88002004"
    assert values(batch)["title_label"] == "Salvage"
    assert values(batch)["event_date"] == "2026-11-25"
    assert "primary_damage" not in values(batch)


def test_copart_retains_its_compact_label_values() -> None:
    batch = parse(
        "copart",
        COPART,
        """
        # 2023 Toyota Camry XSE
        Lot number:70000001Lane/Item: -/-
        Estimated retail value:$23,980.00USD
        Title code:

        CA - Dis/dlr/exp Only Clean Title - Clean Title
        Sale date: Tue. Dec 01, 2026 09:00 AM PST
        Current Bid: $0
    """,
        CarQuery(kind="value", topic="price", urls=(COPART,)),
    )
    assert values(batch)["retail_estimate_usd"] == 23980
    assert values(batch)["title_label"] == "CA - Dis/dlr/exp Only Clean Title - Clean Title"
    assert values(batch)["current_bid_usd"] == 0


def test_classic_standalone_sold_label_attaches_amount_and_date_on_separate_lines() -> None:
    url = "https://www.classic.com/m/toyota/land-cruiser/60-series/"
    batch = parse(
        "classic",
        url,
        """
        ### 1990 Toyota Land Cruiser FJ62

        Van Nuys, California, USA

        Sold

        $31,000

        Nov 22, 2026

        4 days ago

        [Bring a Trailer](https://bringatrailer.com/)
    """,
        CarQuery(kind="history", topic="sale", urls=(url,)),
    )
    assert values(batch)["sold_price_usd"] == 31000
    assert values(batch)["event_date"] == "2026-11-22"
    assert values(batch)["location"] == "Van Nuys, CA"
    assert values(batch)["venue"] == "Bring a Trailer"
    assert batch.rows[0].refs[0].source == "classic"


def test_iaa_flattened_lists_preserve_stock_and_leave_unlabelled_currency_unclassified() -> None:
    batch = parse(
        "iaa",
        IAA,
        """
        #### [2019 TOYOTA CAMRY SE](/VehicleDetail/70001111~US)

        - 46000001
        -
        -
        - Left Rear
        -
        - Other

        - 71,907 mi
        - Run & Drive
        - Intact
        - Key Available

        - 4T1B11HK0KU\\*\\*\\*\\*\\*\\*

        - ACE - Perris (California)
        - A - #304
        - H - 3
        - IAA United States

        - $10,511 USD
        - Pre-Bid
        """,
        CarQuery(kind="history", topic="listing", make="Toyota", model="Camry", trim="SE"),
    )
    row = values(batch)
    assert row["stock_id"] == "46000001"
    assert row["location"] == "Perris, CA"
    assert row["primary_damage"] == "Left Rear"
    assert row["miles"] == 71907
    assert row["vin_completeness"] == "masked"
    assert not set(row).intersection({"vin", "current_bid_usd", "sold_price_usd"})


def test_copart_ephemeral_landing_query_is_never_returned_or_admitted_as_input() -> None:
    url = "https://www.copart.com/vehicle-search-model/toyota/camry"
    batch = parse(
        "copart",
        url,
        f"""
        ### [2023 Toyota Camry XSE]({COPART})
        Lot Number: 70000001
        Current Bid: $0 USD
        Yard: CA - VAN NUYS
        """,
        CarQuery(kind="listings", market="salvage"),
        final_url=f"{url}?qId=ephemeral",
    )
    assert values(batch)["current_bid_usd"] == 0
    assert "qId" not in batch.model_dump_json()


def test_seller_name_on_the_next_line_is_not_a_location() -> None:
    batch = parse(
        "bat",
        BAT,
        """
        ### [2014 Ferrari F12berlinetta](/listing/2014-ferrari-f12berlinetta-fixture-3/)
        Seller
        Jane Example, WA
        Current Bid: $10,000
        """,
        CarQuery(kind="listings", market="enthusiast"),
    )
    assert values(batch)["current_bid_usd"] == 10000
    assert "Jane Example" not in batch.model_dump_json()
    assert "location" not in values(batch)


@pytest.mark.parametrize(
    "contact", ["call-202-555-0119", "202-555-0119", "contact-jane-example", "jane%40example.test"]
)
def test_contact_bearing_auction_slug_never_becomes_evidence(contact: str) -> None:
    slug = f"2014-ferrari-f12berlinetta-{contact}"
    link = f"https://bringatrailer.com/listing/{slug}/"
    q = CarQuery(kind="listings", market="enthusiast")
    batch = parse("bat", BAT, f"### [2014 Ferrari F12berlinetta]({link})\nCurrent Bid: $10,000", q)
    assert slug not in batch.model_dump_json()
    assert batch.rows == ()
    with pytest.raises(ValidationError, match="remove contact text"):
        CarQuery(kind="history", topic="sale", urls=(link,))


def test_auction_bid_respects_currency_context() -> None:
    batch = parse(
        "bat",
        BAT,
        """
        ### [2014 Ferrari F12berlinetta](/listing/2014-ferrari-f12berlinetta-fixture-3/)
        Currency: CAD
        Current Bid: $10,000
        Time Remaining: 1 day left
        """,
        CarQuery(kind="listings", market="enthusiast"),
    )
    assert values(batch)["auction_state"] == "active"
    assert "current_bid_usd" not in values(batch)


@pytest.mark.parametrize(("at_hour", "active"), [(3, True), (4, False)])
def test_salvage_uses_auction_time_zone_for_expiration(at_hour: int, active: bool) -> None:
    batch = parse(
        "copart",
        COPART,
        """
        # 2023 Toyota Camry XSE
        Lot Number: 70000001
        Sale Date: Nov 25, 2026 11 PM EST
        Current Bid: $600
        """,
        CarQuery(kind="value", topic="price", urls=(COPART,)),
        fetched_at=datetime(2026, 11, 26, at_hour, tzinfo=UTC),
    )
    row = values(batch)
    assert row["event_time"] == "11 PM EST"
    assert (row.get("auction_state") == "active") is active
    assert ("current_bid_usd" in row) is active
    assert "sold_price_usd" not in row


def test_closed_stats_use_the_auction_currency() -> None:
    batch = parse(
        "cars_bids",
        BMW,
        """
        # 1989 BMW 318i Touring
        Currency: CAD
        ### Closed Auction Stats
        #### Sold to
        $10,000
        """,
        CarQuery(kind="value", topic="price", urls=(BMW,)),
    )
    assert "sold_price_usd" not in values(batch)


def test_sale_table_cannot_copy_a_seller_name_from_the_location_column() -> None:
    index = "https://www.copart.com/vehicle-search-model/toyota/camry"
    batch = parse(
        "copart",
        index,
        f"""
        | Vehicle | Current Bid | Seller | Yard |
        | --- | --- | --- | --- |
        | [2023 Toyota Camry XSE]({COPART}) | $600 | Jane Example | Jane Example, WA |
        """,
        CarQuery(kind="listings", market="salvage"),
    )
    assert values(batch)["current_bid_usd"] == 600
    assert "Jane Example" not in batch.model_dump_json()
