"""Seller contact fields never become public car evidence."""

from datetime import UTC, datetime

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget, report_json
from hearth.offers.cars.registry import providers
from hearth.offers.cars.render import render
from hearth.offers.cars.service import research

_SELLER = "Jane Example"
_PHONE = "202-555-0119"
_EMAIL = "jane.example@example.test"
_CONTACT = f"{_SELLER} · {_PHONE} · {_EMAIL}"
_DETAIL_FIELDS = (
    "Seller",
    "Private Seller",
    "Owner",
    "Contact",
    "Contact Name",
    "Phone",
    "Email",
    "Title",
    "Description",
    "Seller Notes",
    "Dealer Description",
    "Comments",
    "Trim",
    "VIN",
    "Stock #",
    "Odometer",
    "Sale Status",
    "Damage",
    "Time Remaining",
    "Currency",
    "Auction House",
    "Buyer",
    "Seller Type",
    "Reserve Status",
    "Store",
    "Dealership",
    "Country",
)
_PLACE_FIELDS = (
    "Location",
    "Dealer location",
    "Vehicle location",
    "Delivery to",
    "Pickup at",
    "Yard",
    "Auction Branch",
    "Auction Location",
    "Sale Location",
    "Branch",
)


@pytest.mark.parametrize(
    ("source", "url", "link", "price"),
    [
        (
            "autotrader",
            "https://www.autotrader.com/cars-for-sale/vehicle/1234",
            "",
            "Asking price: $12,000",
        ),
        (
            "hemmings",
            "https://www.hemmings.com/classifieds/cars-for-sale/",
            "/classifieds/listing/2019-toyota-camry-1234",
            "Asking price: $12,000",
        ),
        (
            "lithia",
            "https://www.lithia.com/used/Toyota/2019-Toyota-Camry-0123456789abcdef0123456789abcdef.htm",
            "",
            "Selling price: $12,000\nDealership: Toyota of Renton",
        ),
        ("carvana", "https://www.carvana.com/vehicle/1234", "", "Current price: $12,000"),
        (
            "bat",
            "https://bringatrailer.com/auctions/",
            "/listing/2019-toyota-camry/",
            "Current Bid: $12,000\nTime Remaining: 1 day left",
        ),
        (
            "copart",
            "https://www.copart.com/vehicle-search-model/toyota/camry",
            "/lot/70000001/2019-toyota-camry",
            "Current Bid: $12,000",
        ),
    ],
    ids=("marketplaces", "classifieds", "dealers", "retailers", "enthusiast", "salvage"),
)
async def test_private_seller_fields_stay_out_of_both_replies(
    source: str, url: str, link: str, price: str
) -> None:
    provider = next(p for p in providers() if p.key == source)
    q = CarQuery(kind="value", topic="price", urls=(url,))
    heading = (
        f"[2019 Toyota Camry SE · {_CONTACT}]({link})"
        if link
        else f"2019 Toyota Camry SE · {_CONTACT}"
    )
    fields = "\n".join(f"{label}: {_CONTACT}" for label in _DETAIL_FIELDS)
    # A name alone also looks like a city when a state is appended.
    locations = "\n".join(
        f"{label}: {_SELLER}, WA · {_PHONE} · {_EMAIL}" for label in _PLACE_FIELDS
    )
    body = f"# {heading}\n{price}\nSeller\n{_SELLER}, WA\n{fields}\n{locations}\n"
    if source in {"carvana", "lithia"}:
        body += f"Stock #: {_PHONE}\n"
    body += f"Location: {_SELLER}, WA\nDelivery to: {_SELLER}, WA\n"
    body += f"\n[Contact seller](mailto:{_EMAIL})\n[Call seller](tel:{_PHONE})"

    async def read(target: ReadTarget) -> Document:
        return Document(
            url=target.url,
            final_url=target.url,
            title=f"2019 Toyota Camry SE · {_CONTACT}",
            markdown=body,
            links=(f"mailto:{_EMAIL}", f"tel:{_PHONE}"),
            status="ok",
            fetched_at=datetime(2026, 11, 26, tzinfo=UTC),
        )

    reply = await research(q, read, families=(provider,))
    markdown, json = render(reply, q), report_json(reply)
    (row,) = reply.rows
    assert any(c.field == "model" and c.value == "Camry" for c in row.claims)
    if source == "lithia":
        assert "Toyota of Renton" in json
    for contact in (_SELLER, _PHONE, _EMAIL):
        assert contact not in markdown
        assert contact not in json
