"""Trims past a known model boundary, and VINs a card carries only in its attributes."""

import json

from tests.unit.cars.marketplaces.fixtures import AUTO, STAMP, parse, values

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.marketplaces.autotrader_state import state_cards
from hearth.offers.cars.marketplaces.card_vins import CardVinDocument, with_card_vins
from hearth.offers.cars.marketplaces.cards import identity
from hearth.offers.cars.marketplaces.structured import InventoryDocument, project
from hearth.offers.cars.marketplaces.trims import title_trim
from hearth.offers.cars.registry import providers

F150 = CarQuery(kind="listings", make="Ford", model="F-150", zip="75201", radius_mi=50)
AT = "https://www.autotempest.com/results?make=ford&model=f150&zip=75201&radius=50"
GURUS = "https://www.cargurus.com/Cars/listing/800000203"
CARS = "https://www.cars.com/vehicledetail/00000000-0000-4000-8000-000000000401/"
VIN = "000TEST02LX000310"  # passes the check digit
OTHER_VIN = "000TEST03MX000320"


def test_title_after_a_known_model_keeps_trims_outside_the_word_list() -> None:
    def trim(title: str, q: CarQuery = F150) -> str | None:
        found = identity(title, q)
        return found.trim if found else None

    assert trim("2019 Ford F-150 Lariat") == "Lariat"
    assert trim("2021 Ford F-150 King Ranch") == "King Ranch"
    assert trim("2022 Ford F150 SuperCrew Cab XLT 5 1/2 ft") == "XLT"
    assert trim("2019 Ford F-150 PLATINUM ECOBOOST 4X4") == "PLATINUM ECOBOOST"
    assert trim("2019 Ford F-150 SUPERCREW") is None
    hybrid = CarQuery(kind="listings", make="Honda", model="CR-V")
    assert trim("2023 Honda CR-V Hybrid Sport Touring AWD", hybrid) == "Hybrid Sport Touring"
    # An asked variant's base model still marks the boundary.
    variant = CarQuery(kind="listings", make="Honda", model="CR-V Hybrid")
    assert trim("2022 Honda CR-V EX-L", variant) == "EX-L"
    # Without a known model boundary only known trim words are kept.
    unknown = CarQuery(kind="listings", make="Ford", model="Ranger")
    assert trim("2019 Ford F-150 Lariat", unknown) is None
    assert trim("2019 Ford F-150 XLT", unknown) == "XLT"


def test_title_trim_drops_only_configuration_words() -> None:
    assert title_trim("Long Range All-Wheel Drive") == "Long Range"
    assert title_trim("EX-L 4dr SUV") == "EX-L"
    assert title_trim("King Ranch Crew Cab Short Bed") == "King Ranch"
    assert title_trim("4WD") is None


def _card(*children: Node) -> Node:
    return Node("section", attrs={"data-listing-id": "cgu-1"}, children=children)


def _share(vin: str) -> Node:
    return Node(
        "button", attrs={"onclick": f"window.AT.shareListing(`cgu`, `{vin}`, `Ford`, `f150`)"}
    )


def _parse(*cards: Node) -> list[object]:
    markdown = f"""
## Other Results
- [2020 Ford F-150 XLT]({GURUS}?sourceContext=autotempest)

  $31,000

  52,775 mi.3 days ago
- [2021 Ford F-150 Lariat]({CARS}?aff=atempest)

  $35,500

  40,100 mi.4 days ago
"""
    doc = Document(url=AT, final_url=AT, status="ok", markdown=markdown, fetched_at=STAMP)
    snapshot = PageSnapshot(AT, AT, Node("html", children=cards), captured_at=STAMP)
    target = ReadTarget(source="autotempest", url=AT, role="inventory")
    provider = next(p for p in providers() if p.key == "autotempest")
    batch = provider.parse(F150, target, with_card_vins(doc, snapshot))
    return [values(row, "vin") for row in batch.rows]


def test_aggregator_card_vin_comes_from_its_share_button_and_drawer() -> None:
    link = Node("a", attrs={"href": f"{GURUS}?sourceContext=autotempest&cgfv=0.5"})
    drawer = Node("div", attrs={"data-vin": VIN})
    assert _parse(_card(_share(VIN), drawer, link)) == [[VIN], []]


def test_aggregator_card_vin_needs_one_valid_vin_and_one_link() -> None:
    link = Node("a", attrs={"href": GURUS})
    other = Node("a", attrs={"href": CARS})
    bad_check_digit = VIN[:8] + "0" + VIN[9:]
    assert _parse(_card(_share(VIN), Node("div", attrs={"data-vin": OTHER_VIN}), link)) == [
        [],
        [],
    ]
    assert _parse(_card(_share(bad_check_digit), link)) == [[], []]
    assert _parse(_card(_share(VIN), link, other)) == [[], []]


def test_aggregator_mileage_survives_every_listing_age_shape() -> None:
    def miles(age: str) -> list[object]:
        markdown = f"""
## Other Results
- [2020 Ford F-150 XLT]({GURUS})

  $31,000

  52,775 mi.{age}
"""
        doc = Document(url=AT, final_url=AT, status="ok", markdown=markdown, fetched_at=STAMP)
        target = ReadTarget(source="autotempest", url=AT, role="inventory")
        provider = next(p for p in providers() if p.key == "autotempest")
        (row,) = provider.parse(F150, target, doc).rows
        return values(row, "miles")

    for age in ("3 days ago", "Today", "Yesterday", "Sep 2nd", "Oct 12th", "Oct 3rd"):
        assert miles(age) == [52775], age


def test_structured_names_with_packages_or_a_long_model_field_keep_vin_and_trim() -> None:
    url = "https://www.autotrader.com/cars-for-sale/ford/f150/dallas-tx?zip=75201"

    def item(name: str, model: str, vin: str, listing: int) -> dict[str, object]:
        link = f"https://www.autotrader.com/cars-for-sale/vehicle/{listing}"
        return {
            "@type": "Car",
            "name": name,
            "brand": {"@type": "Brand", "name": "Ford"},
            "model": model,
            "url": link,
            "vehicleIdentificationNumber": vin,
            "offers": {"@type": "Offer", "price": "26503.00", "priceCurrency": "USD", "url": link},
        }

    items = [
        item("Used 2019 Ford F150 XL w/ Equipment Group 101A Mid", "F150", VIN, 800000105),
        item("2021 Ford F150 SuperCrew Cab XLT", "F150 SuperCrew Cab", OTHER_VIN, 800000106),
    ]
    script = Node(
        "script",
        attrs={"type": "application/ld+json"},
        children=(Node("#text", text=json.dumps(items)),),
    )
    snapshot = PageSnapshot(url, url, Node("html", children=(script,)), captured_at=STAMP)
    doc = Document(url=url, final_url=url, status="ok", fetched_at=STAMP)
    target = ReadTarget(source="autotrader", url=url, role="inventory")
    projected = project(F150, target, doc, snapshot)
    assert isinstance(projected, InventoryDocument)
    found = {
        str(values(row, "vin")[0]): (values(row, "model"), values(row, "trim"))
        for row in projected.inventory
    }
    assert found == {VIN: (["F-150"], ["XL"]), OTHER_VIN: (["F-150"], ["XLT"])}


def test_autotrader_page_state_names_vin_and_trim_for_cards_without_json_ld() -> None:
    url = "https://www.autotrader.com/cars-for-sale/ford/f150/dallas-tx?zip=75201"
    text = "Confidence at every turn — ✓"  # a text row's length counts UTF-8 bytes
    listings = {
        "listings": [
            {"id": 800000103, "trim": {"name": "XLT"}, "vin": VIN},
            {"id": 800000104, "vin": VIN[:8] + "0" + VIN[9:]},  # fails the check digit
        ]
    }
    payload = (
        f'1:"$Sreact.fragment"\n3e:T{len(text.encode()):x},{text}'
        f':HL["/fonts/a.woff2","font"]\n4:{json.dumps(listings)}\n'
    )
    pushes = (payload[:40], payload[40:])  # a row may continue in the next push
    scripts = tuple(
        Node(
            "script",
            children=(Node("#text", text=f"self.__next_f.push({json.dumps([1, part])})"),),
        )
        for part in pushes
    )
    snapshot = PageSnapshot(url, url, Node("html", children=scripts), captured_at=STAMP)
    facts = state_cards(snapshot, url)
    card = "https://www.autotrader.com/cars-for-sale/vehicle/800000103"
    assert facts.vins == ((card, VIN),)
    assert facts.trims == ((card, "XLT"),)
    markdown = f"""
## 18 results
- [Used 2022 Ford F150]({card})
    96K mi
    $28,201
"""
    doc = CardVinDocument(
        url=url,
        final_url=url,
        status="ok",
        markdown=markdown,
        fetched_at=STAMP,
        card_vins=facts.vins,
        card_trims=facts.trims,
    )
    provider = next(p for p in providers() if p.key == "autotrader")
    target = ReadTarget(source="autotrader", url=url, role="inventory")
    (row,) = provider.parse(F150, target, doc).rows
    assert (values(row, "vin"), values(row, "trim")) == ([VIN], ["XLT"])


def test_a_structured_name_without_trim_takes_it_from_the_item_description() -> None:
    # Carvana's JSON-LD name stops at the cab; its description repeats the full title.
    url = "https://www.carvana.com/cars/filters?cvnaid=synthetic"
    item = {
        "@type": "Vehicle",
        "name": "2022 Ford F150 SuperCrew Cab",
        "model": "F150 SuperCrew Cab",
        "description": "Used 2022 Ford F150 SuperCrew Cab XL 5 1/2 ft with 85973 miles - $24,990",
        "vehicleIdentificationNumber": VIN,
        "mileageFromOdometer": 85973,
        "offers": {
            "@type": "Offer",
            "price": 24990,
            "priceCurrency": "USD",
            "url": "https://www.carvana.com/vehicle/8000301",
        },
    }
    script = Node(
        "script",
        attrs={"type": "application/ld+json"},
        children=(Node("#text", text=json.dumps(item)),),
    )
    snapshot = PageSnapshot(url, url, Node("html", children=(script,)), captured_at=STAMP)
    doc = Document(url=url, final_url=url, status="ok", fetched_at=STAMP)
    target = ReadTarget(source="carvana", url=url, role="inventory")
    projected = project(F150, target, doc, snapshot)
    assert isinstance(projected, InventoryDocument)
    (row,) = projected.inventory
    assert (values(row, "model"), values(row, "trim")) == (["F-150"], ["XL"])


def test_a_model_spelled_without_its_hyphen_takes_the_asked_spelling() -> None:
    # Autotrader and Carvana write "F150"; other sites "F-150". With VINs on both, the two
    # spellings kept 17 Dallas cars apart as separate cars (2026-11-26).
    found = identity("2021 Ford F150 SuperCrew Cab XLT", F150)
    assert found is not None
    assert (found.make, found.model, found.trim) == ("Ford", "F-150", "XLT")
    other = identity("2021 Ford Ranger XLT", F150)
    assert other is not None and other.model == "Ranger"


def test_a_detail_history_list_keeps_its_owner_and_recall_badges() -> None:
    # Autotrader's detail lists "Safety Recall" beside "Single Owner" (2026-11-26).
    vin = "000TEST06MX000330"
    markdown = f"""
# Used 2021 Ford F150 XLT
$15,600
130,863 mi
## More from the seller
Stock#: PL1|VIN: {vin}
A clean truck.
## Vehicle History Report
- Single Owner
- Safety Recall
"""
    q = CarQuery(kind="history", urls=(AUTO,))
    (row,) = parse("autotrader", AUTO, markdown, q=q).rows
    assert values(row, "recall_label") == ["Safety Recall"]
    assert values(row, "owners") == [1]


def test_aggregator_distance_is_read_when_a_dealer_name_follows_it() -> None:
    # 117 of 155 Dallas F-150 cards printed the dealer after the distance (2026-11-26).
    markdown = f"""
## Other Results
- [2022 Ford F-150 XLT]({CARS}?aff=atempest)

  $24,129

  122,541 mi.Today

  Terrell, TX (28 mi. from 75201) Platinum Chevrolet
"""
    doc = Document(url=AT, final_url=AT, status="ok", markdown=markdown, fetched_at=STAMP)
    target = ReadTarget(source="autotempest", url=AT, role="inventory")
    provider = next(p for p in providers() if p.key == "autotempest")
    (row,) = provider.parse(F150, target, doc).rows
    assert values(row, "location") == ["Terrell, TX"]
    assert (values(row, "distance_mi"), values(row, "origin_zip")) == ([28], ["75201"])
