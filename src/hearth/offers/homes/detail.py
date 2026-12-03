"""A listing's own page: its facts for a check, and its amenities when a search card had none.

Read live on 2026-11-26: Zumper's listing page keeps the listing in its preloaded state
(beds, baths, square feet, price, amenity names) and its place in JSON-LD; Rent.'s building
page lists floor-plan amenities in its page data and amenity lines in its text. Other sites'
pages are read from JSON-LD and the page's short list lines only; HotPads answered HTTP 403.
"""

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from hearth.engine.extract.structured_data import schema_types
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.homes.normalize import feature_match
from hearth.offers.homes.pages import (
    as_decimal,
    assigned_json,
    bath_range,
    bed_range,
    epoch_day,
    json_script,
    ld_items,
    ref,
    size_range,
)
from hearth.offers.homes.rows import Listing, listing_row

Settled = Literal["has it", "does not", "not stated"]
_LIST_LINE = re.compile(r"^\s*[-*]\s+(?!\[)(.{3,60}?)\s*$")
# Lists after these headings describe other homes (similar, nearby, recently viewed).
_OTHERS = re.compile(r"^#{1,6}\s.*\b(similar|nearby|other|you may|recently viewed)\b", re.I)
_HOMES = ("Residence", "House", "Apartment", "SingleFamilyResidence", "Accommodation")


@dataclass(frozen=True)
class Facts:
    """What the page states about the one listing; None where it states nothing."""

    street: str | None = None
    city: str | None = None
    state: str | None = None
    zip: str | None = None
    price: Decimal | None = None
    beds: tuple[int, int] | None = None
    baths: tuple[Decimal, Decimal] | None = None
    sqft: tuple[int, int] | None = None
    labels: tuple[str, ...] = ()
    listed_on: date | None = None


def _labels(markdown: str) -> tuple[str, ...]:
    found: list[str] = []
    for line in markdown.splitlines():
        if _OTHERS.match(line):
            break
        if (match := _LIST_LINE.match(line)) and not match[1].endswith("?"):
            found.append(match[1].replace("\\", ""))
    return tuple(dict.fromkeys(found))


def _ld_home(snapshot: PageSnapshot) -> dict[str, Any]:
    for item in ld_items(snapshot):
        for node in item if isinstance(item, list) else (item,):
            types = schema_types(node.get("@type")) if isinstance(node, dict) else set()
            if types & set(_HOMES) and isinstance(node.get("address"), dict):
                return dict(node)
    return {}


def _zumper(snapshot: PageSnapshot) -> dict[str, Any]:
    state = assigned_json(snapshot, "__PRELOADED_STATE__")
    try:
        data = state["detail"]["entity"]["data"]
    except (KeyError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _rentcom_amenities(snapshot: PageSnapshot) -> tuple[str, ...]:
    data = json_script(snapshot, "__NEXT_DATA__")
    try:
        plans = data["props"]["pageProps"]["pageData"]["listing"]["floorPlans"]
    except (KeyError, TypeError):
        return ()
    return tuple(
        dict.fromkeys(
            label
            for plan in plans
            if isinstance(plan, dict)
            for label in plan.get("amenities") or ()
            if isinstance(label, str)
        )
    )


def facts(source: str, doc: Document, snapshot: PageSnapshot) -> Facts:
    home = _ld_home(snapshot)
    address = home.get("address") or {}
    floor = home.get("floorSize")
    # A page's own JSON-LD can give a size as text ("1236 sqft", Zumper 2026-11-26).
    size = floor.get("value") if isinstance(floor, dict) else floor
    rooms = home.get("numberOfBedrooms", home.get("numberOfRooms"))
    baths = home.get("numberOfBathroomsTotal")
    data = _zumper(snapshot) if source == "zumper" else {}
    amenities = tuple(
        str(a.get("name"))
        for a in home.get("amenityFeature") or ()
        if isinstance(a, dict) and a.get("name") and a.get("value") is not False
    )
    extra = _rentcom_amenities(snapshot) if source == "rentcom" else ()
    tags = tuple(
        label
        for key in ("amenity_tags", "building_amenity_tags")
        for label in data.get(key) or ()
        if isinstance(label, str)
    )
    listed = epoch_day(data.get("listed_on"))
    return Facts(
        street=data.get("address") or address.get("streetAddress"),
        city=address.get("addressLocality"),
        state=address.get("addressRegion"),
        zip=address.get("postalCode"),
        price=as_decimal(data.get("price")) or _offer_price(snapshot),
        beds=bed_range(data.get("bedrooms", rooms), data.get("bedrooms", rooms)),
        baths=bath_range(data.get("bathrooms", baths), data.get("bathrooms", baths)),
        sqft=size_range(data.get("square_feet", size), data.get("square_feet", size)),
        labels=tuple(dict.fromkeys((*tags, *amenities, *extra, *_labels(doc.markdown)))),
        listed_on=listed,
    )


def _offer_price(snapshot: PageSnapshot) -> Decimal | None:
    """One stated price for the listing; a range over several units is not one price."""
    for item in ld_items(snapshot):
        for node in item if isinstance(item, list) else (item,):
            offer = node.get("offers") if isinstance(node, dict) else None
            if not isinstance(offer, dict):
                continue
            if (low := offer.get("lowPrice")) is not None and low == offer.get("highPrice"):
                return as_decimal(low)
            if (one := as_decimal(offer.get("price"))) is not None:
                return one
    return None


def settle(wanted: str, labels: tuple[str, ...]) -> Settled:
    """Has it, does not (the page names that kind of feature, never this one), not stated."""
    if feature_match(wanted, labels):
        return "has it"
    noun = wanted.replace("-", " ").split()[-1].casefold()
    return "does not" if any(noun in label.casefold() for label in labels) else "not stated"


def page_row(
    target: ReadTarget, doc: Document, found: Facts, base: Row | None, field: str
) -> Row | None:
    """The page's facts as one more offer of the same home (same street, unit and ZIP)."""

    def stated(name: str) -> str | None:
        value = next((c.value for c in base.claims if c.field == name), None) if base else None
        return value if isinstance(value, str) else None

    street = stated("address") or found.street
    if street is None:
        return None
    item = Listing(
        source=target.source,
        listing_id=f"page-{target.url.rstrip('/').rsplit('/', 1)[-1][:60]}",
        url=target.url,
        street=street,
        unit=stated("unit") or (None if base is None else ""),
        price_field=field,
        price=found.price,
        basis="unit",
        city=stated("city") or found.city,
        state=stated("state") or found.state,
        zip=stated("zip") or found.zip,
        beds=found.beds,
        baths=found.baths,
        sqft=found.sqft,
        features=found.labels,
        listed_on=found.listed_on,
    )
    return listing_row(item, ref(target, doc, f"{target.source} listing page"))
