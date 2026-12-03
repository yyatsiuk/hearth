"""Project anonymous inventory already embedded in the admitted snapshot."""

import re
from collections.abc import Iterator, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urljoin

from hearth.engine.extract.structured_data import ld_documents, schema_types
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import PageSnapshot, walk
from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.dealers.addresses import Source
from hearth.offers.cars.dealers.addresses import address as retail_address
from hearth.offers.cars.enthusiast._bat_state import completed_cards
from hearth.offers.cars.marketplaces.addresses import listing_link
from hearth.offers.cars.marketplaces.autotrader_state import state_cards
from hearth.offers.cars.marketplaces.card_vins import CardFacts, CardVinDocument, with_card_vins
from hearth.offers.cars.marketplaces.cards import Identity, identity
from hearth.offers.cars.marketplaces.truecar_state import read_state
from hearth.offers.cars.retailers.carvana_shipping import shipping_quotes, with_shipping
from hearth.offers.cars.vin import normalize_vin

_RETAIL: Mapping[str, Source] = {"carvana": "carvana", "carmax": "carmax", "lithia": "lithia"}
_STRUCTURED = frozenset(("autotrader", "carmax", "carvana", "lithia", "truecar"))
_NESTED = ("@graph", "about", "mainEntity", "offers", "itemOffered", "itemListElement", "item")
_US_MILE = {"smi", "mile", "miles", "mi"}
_DESCRIBED = re.compile(r"((?:Used |New |Certified )?\d{4} [^\n]{1,100}?) with [\d,]+ miles\b")


class InventoryDocument(CardVinDocument):
    """Sanitized card evidence, kept in process until the requested source is projected."""

    inventory: tuple[Row, ...]


def _items(data: object, depth: int = 0) -> Iterator[dict[str, Any]]:
    if depth > 8:
        return
    if isinstance(data, list):
        for item in data[:200]:
            yield from _items(item, depth + 1)
    if isinstance(data, dict):
        if schema_types(data.get("@type")) & {"Car", "Vehicle", "Product"}:
            yield data
        for key in _NESTED:
            if key in data:
                yield from _items(data[key], depth + 1)


def _parts(source: str, url: object, base: str) -> tuple[str, str] | None:
    if not isinstance(url, str) or len(url) > 1000:
        return None
    try:
        absolute = urljoin(base, url)
    except ValueError:
        return None
    if retail := _RETAIL.get(source):
        try:
            address = ReadTarget(source=source, url=absolute, role="detail").url
        except ValueError:
            return None
        match = retail_address(retail, address)
        return (address, match.item) if match and match.role == "detail" and match.item else None
    link = listing_link(source, absolute, base)
    return (link.url, link.listing_id) if link and link.listing_id else None


def _decimal(value: object) -> Decimal | None:
    if type(value) not in (int, float, str) or len(str(value)) > 20:
        return None
    text = str(value)
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        text = text.replace(",", "")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and 0 <= amount <= 100_000_000 else None


def _stated(value: object) -> str | None:
    if isinstance(value, dict):
        value = value.get("name")
    return value if isinstance(value, str) and len(value) <= 40 else None


def _vehicle(item: dict[str, Any], q: CarQuery) -> Identity | None:
    name = item.get("name")
    if not isinstance(name, str):
        return None
    # Autotrader names options after the trim ("F150 XL w/ Equipment Group 101A Mid"); the
    # package is not the trim, and a "/" left in the name made the whole row unreadable.
    name = re.split(r"\s+w/\s", name, maxsplit=1)[0]
    # The item's own make and model fields mark where the trim starts in its name.
    stated = (_stated(item.get("brand") or item.get("manufacturer")), _stated(item.get("model")))
    car = identity(" ".join(name.split()), q, stated=stated)
    if car is None or car.trim is not None:
        return car
    # Carvana's name stops at the cab ("2022 Ford F150 SuperCrew Cab"); its description
    # repeats the full title before the mileage ("... Cab XL 5 1/2 ft with 85973 miles").
    described = item.get("description")
    title = _DESCRIBED.match(described) if isinstance(described, str) else None
    full = identity(title[1], q, stated=stated) if title else None
    if full and (full.year, full.make, full.model) == (car.year, car.make, car.model):
        return full
    return car


def _row(q: CarQuery, target: ReadTarget, doc: Document, item: dict[str, Any]) -> Row | None:
    car = _vehicle(item, q)
    offer = item.get("offers")
    if (
        car is None
        or not isinstance(offer, dict)
        or offer.get("priceCurrency") != "USD"
        or "AggregateOffer" in schema_types(offer.get("@type"))
    ):
        return None
    availability = str(offer.get("availability", "")).rsplit("/", 1)[-1].casefold()
    if availability and availability not in {"instock", "limitedavailability", "onlineonly"}:
        return None
    primary = _parts(target.source, item.get("url"), doc.final_url)
    other = _parts(target.source, offer.get("url"), doc.final_url)
    if primary and other and primary[1] != other[1]:
        return None
    link = primary or other
    amount = _decimal(offer.get("price"))
    if link is None or amount is None or amount <= 0:
        return None
    url, identifier = link
    ref = Ref(
        source=target.source,
        url=target.url,
        read_at=doc.fetched_at,
        locator=f"Listing {identifier} JSON-LD",
    )
    condition = str(item.get("itemCondition", "")).rsplit("/", 1)[-1].casefold()
    holder = offer.get("seller")
    dealer = isinstance(holder, dict) and "AutoDealer" in schema_types(holder.get("@type"))
    vin_value = item.get("vehicleIdentificationNumber")
    fields: dict[str, str | int | None] = {
        "year": car.year,
        "make": car.make,
        "model": car.model,
        "trim": car.trim,
        "condition": {
            "usedcondition": "used",
            "newcondition": "new",
            "used": "used",
            "new": "new",
        }.get(condition, car.condition),
        "vin": normalize_vin(vin_value) if isinstance(vin_value, str) else None,
        "listing_url": url,
        "sale_state": "active",
        "seller_type": "dealer"
        if dealer
        else ("retailer" if target.source in {"carvana", "carmax"} else None),
    }
    claims = [
        Claim(field=k, value=v, unit=None, refs=(ref,)) for k, v in fields.items() if v is not None
    ]
    claims.append(Claim(field="ask_usd", value=amount, unit="USD", refs=(ref,)))
    mileage = item.get("mileageFromOdometer")
    if target.source == "carvana" and type(mileage) is int:
        # The retailer's public vehicle schema publishes a bare odometer in US miles.
        mileage = {"value": mileage, "unitCode": "SMI"}
    if (
        isinstance(mileage, dict)
        and str(mileage.get("unitCode", "")).casefold() in _US_MILE
        and (miles := _decimal(mileage.get("value"))) is not None
        and miles == int(miles)
    ):
        claims.append(Claim(field="miles", value=int(miles), unit="mi", refs=(ref,)))
    return Row(
        key=f"{target.source}/{identifier}", kind="listing", refs=(ref,), claims=tuple(claims)
    )


def project(q: CarQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Document:
    if target.source == "bat" and target.role == "inventory":
        return completed_cards(q, doc, snapshot)
    if target.source == "autotempest" and target.role == "inventory" and doc.ok:
        return with_card_vins(doc, snapshot)
    if target.source not in _STRUCTURED or not doc.ok:
        return doc
    subject = _parts(target.source, target.url, doc.final_url)
    rows = tuple(
        dict.fromkeys(
            row
            for row in _offers(q, target, doc, snapshot)
            if subject is None or row.key == f"{target.source}/{subject[1]}"
        )
    )
    if rows and target.source == "carvana" and target.role == "inventory":
        fees = shipping_quotes(snapshot)
        rows = tuple(with_shipping(row, fees) for row in rows)
    # Autotrader's JSON-LD can leave cards out; its page state still names their VINs.
    facts = state_cards(snapshot, doc.final_url) if target.source == "autotrader" else CardFacts()
    extra = {"card_vins": facts.vins, "card_trims": facts.trims}
    if rows:
        return InventoryDocument(**doc.model_dump(), **extra, inventory=rows)
    return CardVinDocument(**doc.model_dump(), **extra) if facts.vins or facts.trims else doc


def _offers(
    q: CarQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot
) -> Iterator[Row]:
    scripts = (node for node in walk(snapshot.root) if node.tag == "script")
    if target.source == "truecar":
        for node in scripts:
            if (
                node.attrs.get("id") == "__NEXT_DATA__"
                and node.attrs.get("type") == "application/json"
            ):
                yield from read_state(q, target, doc, text_content(node))
        return
    texts = (
        text_content(node) for node in scripts if node.attrs.get("type") == "application/ld+json"
    )
    for data in ld_documents(texts):
        for item in _items(data):
            if row := _row(q, target, doc, item):
                yield row
