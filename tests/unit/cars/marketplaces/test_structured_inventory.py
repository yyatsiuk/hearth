"""Synthetic models of the original public inventory payloads."""

import json
from datetime import UTC, datetime

from hearth.engine.snapshot.model import Node, PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.marketplaces.structured import InventoryDocument, project

URL = "https://www.autotrader.com/cars-for-sale/toyota/camry/seattle-wa?zip=98101"
VDP = "https://www.autotrader.com/cars-for-sale/vehicle/100001"
STAMP = datetime(2026, 11, 25, tzinfo=UTC)
TARGET = ReadTarget(source="autotrader", url=URL, role="inventory")
QUERY = CarQuery(kind="listings", make="Toyota", model="Camry")
BASE = Document(url=URL, final_url=URL, fetched_at=STAMP, status="ok")


def json_ld(data: object) -> PageSnapshot:
    root = Node(
        "html",
        children=(
            Node(
                "script",
                attrs={"type": "application/ld+json"},
                children=(Node("#text", text=json.dumps(data)),),
            ),
        ),
    )
    return PageSnapshot(URL, URL, root, captured_at=STAMP)


def test_collection_offer_uses_its_own_vin_price_and_url() -> None:
    raw = {
        "@type": "CollectionPage",
        "about": {
            "offers": {
                "itemOffered": [
                    {
                        "@type": ["Product", "Car"],
                        "name": "2020 Toyota Camry SE",
                        "url": VDP,
                        "itemCondition": "https://schema.org/UsedCondition",
                        "vehicleIdentificationNumber": "4T1B11HK6KUZZ0001",
                        "mileageFromOdometer": {"value": 47812, "unitCode": "SMI"},
                        "offers": {
                            "@type": "Offer",
                            "price": "18731.00",
                            "priceCurrency": "USD",
                            "url": VDP,
                            "seller": {
                                "@type": "AutoDealer",
                                "name": "Private Example",
                                "telephone": "202-555-0119",
                            },
                        },
                    },
                    {
                        "@type": "Car",
                        "name": "2021 Toyota Camry LE",
                        "url": VDP,
                        "offers": {
                            "price": 11000,
                            "priceCurrency": "USD",
                            "url": "https://www.autotrader.com/cars-for-sale/vehicle/999999",
                        },
                    },
                ]
            }
        },
    }
    doc = project(QUERY, TARGET, BASE, json_ld(raw))
    assert isinstance(doc, InventoryDocument)
    (row,) = doc.inventory
    fields = {c.field: c.value for c in row.claims}
    assert fields["listing_url"] == VDP
    assert fields["ask_usd"] == 18731
    assert fields["miles"] == 47812
    assert fields["vin"] == "4T1B11HK6KUZZ0001"
    assert "Private Example" not in doc.model_dump_json()
    assert "202-555-0119" not in doc.model_dump_json()


def test_truecar_uses_primary_search_nodes_when_the_client_failed() -> None:
    url = "https://www.truecar.com/used-cars-for-sale/listings/toyota/camry/location-seattle-wa/"
    vin = "4T1B11HK6KUZZ0001"
    listing = {
        "__typename": "ConsumerSummaryListing",
        "pricing": {"listPrice": 19950, "offerPrice": 325},
        "vehicle": {
            "year": 2020,
            "vin": vin,
            "condition": "Used",
            "make": {"slug": "toyota"},
            "model": {"slug": "camry"},
            "style": {"trimName": "SE"},
            "mileage": 35300,
        },
    }
    state = {
        "props": {
            "pageProps": {
                "__APOLLO_STATE__": {
                    "ROOT_QUERY": {
                        "marketplaceListingSearch({})": {
                            "totalCount": 1,
                            "edges": [{"node": {"__ref": "sample1"}}],
                        },
                        "marketplaceListingSearch({recommendations})": {
                            "edges": [{"node": {"__ref": "sample2"}}],
                        },
                    },
                    "sample1": listing,
                    "sample2": listing | {"pricing": {"listPrice": 1225}},
                }
            }
        },
    }
    target = ReadTarget(source="truecar", url=url, role="inventory")
    doc = Document(
        url=url,
        final_url=url,
        fetched_at=STAMP,
        status="ok",
        markdown="Application error: a client-side exception has occurred.",
    )
    snapshot = PageSnapshot(
        url,
        url,
        Node(
            "script",
            attrs={"id": "__NEXT_DATA__", "type": "application/json"},
            text=json.dumps(state),
        ),
    )
    output = project(QUERY, target, doc, snapshot)
    assert isinstance(output, InventoryDocument)
    (row,) = output.inventory
    fields = {c.field: c.value for c in row.claims}
    assert fields["ask_usd"] == 19950 and fields["miles"] == 35300
    assert (
        fields["listing_url"]
        == f"https://www.truecar.com/used-cars-for-sale/listing/{vin}/2020-toyota-camry/"
    )


def test_carvana_numeric_odometer_and_offer_url_keep_the_delivery_card() -> None:
    url = "https://www.carvana.com/cars/toyota-camry"
    target = ReadTarget(source="carvana", url=url, role="inventory")
    doc = BASE.model_copy(update={"url": url, "final_url": url})
    projected = project(
        QUERY,
        target,
        doc,
        json_ld(
            {
                "@type": "Vehicle",
                "name": "2022 Toyota Camry",
                "mileageFromOdometer": 30869,
                "itemCondition": "Used",
                "description": "Test Camry SE with 30869 miles - $24,990",
                "offers": {
                    "@type": "Offer",
                    "price": 24990,
                    "priceCurrency": "USD",
                    "availability": "http://schema.org/InStock",
                    "url": "https://www.carvana.com/vehicle/999999",
                },
            }
        ),
    )
    assert isinstance(projected, InventoryDocument)
    fields = {c.field: c.value for c in projected.inventory[0].claims}
    assert fields["miles"] == 30869 and fields["listing_url"].endswith("/999999")
