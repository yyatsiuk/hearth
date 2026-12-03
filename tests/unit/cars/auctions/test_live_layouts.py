"""Synthetic regressions for the layouts the anonymous browser actually returned."""

import json
from datetime import UTC, datetime

import pytest
from tests.unit.cars.auctions.test_auctions import parse, values

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.cars.analysis import analyze
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.enthusiast import PROVIDERS
from hearth.offers.cars.marketplaces.structured import project
from hearth.offers.cars.registry import providers
from hearth.offers.cars.render import render


@pytest.mark.parametrize("reserve", ["Reserve Not Met", "Reserve Status: Reserve Not Met"])
def test_cars_bids_query_binds_outcomes_to_canonical_card_links(reserve: str) -> None:
    url = "https://carsandbids.com/search?q=bmw+m3"
    session = "00000000-1111-2222-3333-444444444444"
    first = "https://carsandbids.com/auctions/demo48aZ/2011-bmw-m3"
    second = "https://carsandbids.com/auctions/demo49aZ/2015-bmw-m3"
    demo = f"""
        # BMW M3
        ## Results (21)
        - [FeaturedSold for $32,000]({first}?ss_id={session}&ref=pr_1_1)

          [2011 BMW M3]({first}?ss_id={session}&ref=pr_1_1)

          54k Miles, 300 Miles Since Rebuild, Manual

          Ended 11/23/26
        - [Bid to $26,000]({second}?ss_id={session}&ref=pr_1_2)

          [2015 BMW M3]({second}?ss_id={session}&ref=pr_1_2)

          {reserve}

          Ended 11/22/26
    """
    q = CarQuery(kind="listings", market="enthusiast", state="sold", make="BMW", model="M3")
    provider = next(p for p in providers() if p.key == "cars_bids")
    assert provider.targets(q)[0].url == url
    assert not provider.matches(f"{url}&ss_id={session}")
    batch = parse("cars_bids", url, demo, q, final_url=f"{url}&ss_id={session}")
    assert batch.coverage[0].source_total == 21
    assert len(batch.rows) == 2
    assert values(batch)["sold_price_usd"] == 32000
    assert values(batch)["event_date"] == "2026-11-23"
    assert values(batch)["miles"] == 54000
    assert values(batch)["listing_url"] == first
    assert values(batch, 1)["listing_url"] == second
    assert values(batch, 1)["high_bid_usd"] == 26000
    assert values(batch, 1)["event_date"] == "2026-11-22"
    assert values(batch, 1)["auction_state"] == "ended"
    assert values(batch, 1)["reserve_label"] == "Reserve Not Met"
    assert "sold_price_usd" not in values(batch, 1)
    assert session not in batch.model_dump_json()
    pretty = "https://carsandbids.com/search/bmw/m3"
    alias = parse("cars_bids", pretty, demo, q, final_url=f"{url}&ss_id={session}")
    assert len(alias.rows) == 2
    other = parse("cars_bids", pretty, demo, q, final_url=url.replace("m3", "m4"))
    assert not other.rows and other.coverage[0].status == "unsupported"


def test_cars_bids_active_search_uses_the_bid_on_the_same_card() -> None:
    url = "https://carsandbids.com/search?q=mazda+miata"
    lot = "https://carsandbids.com/auctions/demo48aZ/2011-mazda-mx-5-miata"
    q = CarQuery(kind="listings", market="enthusiast", make="Mazda", model="Miata")
    batch = parse(
        "cars_bids",
        url,
        f"""
        ## Auctions (1)
        - [Time Left2 DaysBid$5,000]({lot})

          [2011 Mazda MX-5 Miata]({lot})

          No Reserve 67k Miles, Manual

          Portland, OR 97201
        """,
        q,
    )
    assert batch.coverage[0].source_total == 1
    assert values(batch)["model"] == "Miata"
    assert values(batch)["current_bid_usd"] == 5000
    assert values(batch)["time_remaining"] == "2 Days left"
    assert values(batch)["miles"] == 67000
    assert values(batch)["listing_url"] == lot


def test_classic_sold_market_requires_a_price_on_the_same_vehicle() -> None:
    url = "https://www.classic.com/m/porsche/911/?status=sold"
    sold = "https://www.classic.com/veh/1996-porsche-911-carrera-Abc1234/"
    missing = "https://www.classic.com/veh/2025-porsche-911-gt3-rs-Abc5678/"
    dealer = "https://www.classic.com/veh/2002-porsche-911-carrera-Abc4321/"
    no_date = "https://www.classic.com/veh/2003-porsche-911-carrera-Abc8765/"
    q = CarQuery(kind="listings", market="enthusiast", state="sold", make="Porsche", model="911")
    result = parse(
        "classic",
        url,
        f"""
        ### [2025 Porsche 911 GT3 RS]({missing})

        Sold

        Nov 22, 2026
        ### [1996 Porsche 911 Carrera]({sold})

        43k mi TMU

        Fresno, California, USA

        Sold

        $57,510

        Nov 21, 2026

        ### [2002 Porsche 911 Carrera]({dealer})
        Sold
        $27,000
        Nov 21, 2026
        Fixed-price

        ### [2003 Porsche 911 Carrera]({no_date})
        Sold
        $39,000
        Auction
        """,
        q,
    )
    assert len(result.rows) == 2
    assert values(result)["sold_price_usd"] == 57510
    assert values(result)["event_date"] == "2026-11-21"
    assert values(result)["miles"] == 43000
    assert values(result)["odometer_qualifier"] == "TMU"
    assert values(result)["listing_url"] == sold
    assert values(result, 1)["listing_url"] == no_date
    assert "event_date" not in values(result, 1)


def test_salvage_shells_report_the_public_evidence() -> None:
    q = CarQuery(kind="listings", market="salvage", make="Tesla", model="Model 3")
    providers_by_key = {p.key: p for p in providers()}
    copart, iaa, bidcars = (
        providers_by_key[key].targets(q)[0].url for key in ("copart", "iaa", "bidcars")
    )
    assert copart.endswith("/tesla/model-3")
    assert iaa.endswith("/Tesla/Model-3")
    copart_read = parse(
        "copart",
        copart,
        """
        **Sign in** to save your searches

        ### Used, wholesale and salvage Tesla MODEL 3 vehicles for sale

        **Sort by:**

        Showing 0 to 0 of 0 entries
        """,
        q,
    )
    assert "Showing 0 to 0 of 0 entries" in copart_read.coverage[0].reason
    assert copart_read.coverage[0].source_total is None
    assert "HTTP 200" in parse("iaa", iaa, "", q).coverage[0].reason
    archive_url = bidcars.replace("/results", "/archived/results")
    shell = parse(
        "bidcars",
        bidcars,
        f"[All (0)]({bidcars})\n[Archived Auctions]({archive_url})",
        q,
    )
    assert "All (0)" in shell.coverage[0].reason
    assert "Archived Auctions" in shell.coverage[0].reason


def test_bat_embedded_completed_cards_keep_their_own_outcome_and_hide_empty_fields():
    url = "https://bringatrailer.com/bmw/m3/"
    now = datetime(2026, 11, 26, tzinfo=UTC)
    target = ReadTarget(source="bat", url=url, role="inventory")
    q = CarQuery(kind="listings", market="enthusiast", state="sold", make="BMW", model="M3")
    listings = [
        {
            "title": "2008 BMW M3 Coupe",
            "url": "https://bringatrailer.com/listing/2008-bmw-m3-coupe-fixture-4/",
            "currency": "USD",
            "current_bid": 21000,
            "noreserve": False,
            "sold_text": "Bid to USD $21,000 <span> on 11/25/2026 </span>",
        },
        {
            "title": "2011 BMW M3 Sedan",
            "url": "https://bringatrailer.com/listing/2011-bmw-m3-sedan-fixture-5/",
            "currency": "USD",
            "current_bid": 32000,
            "sold_text": "Sold for USD $32,000 <span> on 11/24/2026 </span>",
        },
    ]
    data = "var auctionsCompletedInitialData = " + json.dumps({"listings": listings}) + ";"
    script = Node(
        "script",
        attrs={"id": "bat-theme-auctions-completed-initial-data"},
        children=(Node("#text", text=data),),
    )
    doc = Document(
        url=url,
        final_url=url,
        fetched_at=now,
        status="ok",
        markdown="# BMW M3\nIntroduction and navigation",
    )
    bat = next(p for p in PROVIDERS if p.key == "bat")
    projected = project(
        q, target, doc, PageSnapshot(url, url, Node("html", children=(script,)), captured_at=now)
    )
    answer = render(analyze(q, (bat.parse(q, target, projected),)), q)
    assert "Bid to $21,000 · Reserve not met" in answer
    assert "Sold for $32,000" in answer and "2026-11-24" in answer
    assert "not stated" not in answer
