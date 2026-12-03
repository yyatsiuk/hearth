"""Redfin ZIP search pages: JSON-LD pairs per home, with the card for baths and features."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from hearth.engine.extract.structured_data import schema_types
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.normalize import money
from hearth.offers.homes.pages import (
    Page,
    as_decimal,
    as_int,
    bed_range,
    cards,
    ld_items,
    price_field,
    ref,
    size_range,
)
from hearth.offers.homes.rows import Basis, Listing, listing_row

# Card facts run together ("1 bed1 bath670 sq ft"), so a word ends at a non-letter.
_BEDS = re.compile(r"(?:(\d+)(?:\s*-\s*(\d+))?\s*beds?(?![a-z])|\bStudio)", re.IGNORECASE)
_BATHS = re.compile(r"(\d+(?:\.\d)?)(?:\s*-\s*(\d+(?:\.\d)?))?\s*baths?(?![a-z])", re.IGNORECASE)
_SQFT = re.compile(r"([\d,]{3,7})(?:\s*-\s*([\d,]{3,7}))?\s*sq\s*ft", re.IGNORECASE)
_MATCHES = re.compile(r"(\d+)\s+units?\s+match", re.IGNORECASE)
_SOLD = re.compile(r"\bSOLD\s+([A-Z]{3})\s+(\d{1,2}),\s*(\d{4})")
_TOTAL = re.compile(r"^([\d,]+)\s+(?:rentals|homes)\b", re.MULTILINE)
_PRICE_LINE = re.compile(r"^\s*\$[\d,]+\+?(?:/mo)?(?:\s+Last sold price)?\s*$", re.MULTILINE)


def _pairs(snapshot: PageSnapshot) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Each home with its offer; a sold home stands alone, its price is on the card."""
    found = []
    for item in ld_items(snapshot):
        home, product = (
            (item[0], item[1]) if isinstance(item, list) and len(item) == 2 else (item, {})
        )
        if (
            isinstance(home, dict)
            and isinstance(product, dict)
            and (not product or "Product" in schema_types(product.get("@type")))
            and isinstance(home.get("address"), dict)
            and isinstance(home.get("url"), str)
        ):
            found.append((home, product))
    return found


def _beds(text: str, home: dict[str, Any]) -> tuple[int, int] | None:
    if match := _BEDS.search(text):
        if match[1] is None:
            return 0, 0
        return bed_range(match[1], match[2] or match[1])
    rooms = home.get("numberOfRooms")
    return bed_range(rooms, rooms)


def _baths(text: str) -> tuple[Decimal, Decimal] | None:
    if not (match := _BATHS.search(text)):
        return None
    low, high = as_decimal(match[1]), as_decimal(match[2] or match[1])
    return (low, high) if low is not None and high is not None else None


def _sqft(text: str, home: dict[str, Any]) -> tuple[int, int] | None:
    if match := _SQFT.search(text):
        return size_range(match[1], match[2] or match[1])
    size = (home.get("floorSize") or {}).get("value")
    return size_range(size, size)


def _sold_on(text: str) -> date | None:
    if not (match := _SOLD.search(text)):
        return None
    try:
        return datetime.strptime(f"{match[1].title()} {match[2]} {match[3]}", "%b %d %Y").date()
    except ValueError:
        return None


def _basis(q: HomeQuery, body: str) -> Basis:
    """A rent with "+" or several matching units is the building's starting price."""
    if q.kind != "rent":
        return "unit"
    line = next((m[0] for m in _PRICE_LINE.finditer(body)), "")
    many = (match := _MATCHES.search(body)) is not None and int(match[1]) > 1
    return "from" if "+" in line or many else "unit"


def _features(body: str) -> tuple[str, ...]:
    for line in body.splitlines():
        if "•" in line:
            parts = (part.strip() for part in line.split("•"))
            return tuple(p for p in parts if p and not _MATCHES.fullmatch(p))
    return ()


def _listing(q: HomeQuery, home: dict[str, Any], product: dict[str, Any], body: str) -> Listing:
    url = str(home.get("url") or product.get("url"))
    address = home["address"]
    name = str(home.get("name", ""))
    offer = product.get("offers") or {}
    price_line = next((m[0] for m in _PRICE_LINE.finditer(body)), "")
    price = money(price_line) or as_decimal(offer.get("price")) or Decimal(0)
    geo = home.get("geo") or {}
    lat, lon = geo.get("latitude"), geo.get("longitude")
    facts = next((line for line in body.splitlines() if _BATHS.search(line)), "")
    return Listing(
        source="redfin",
        listing_id=url.rstrip("/").rsplit("/", 1)[-1],
        url=url,
        street=str(address.get("streetAddress", "")),
        price_field=price_field(q),
        price=price,
        basis=_basis(q, body),
        city=address.get("addressLocality"),
        state=address.get("addressRegion"),
        zip=address.get("postalCode"),
        building=name.split(" - ", maxsplit=1)[0] if q.kind == "rent" and " - " in name else None,
        beds=_beds(facts, home),
        baths=_baths(facts),
        sqft=_sqft(facts, home),
        features=_features(body),
        sold_on=_sold_on(body) if q.sold else None,
        point=(lat, lon) if isinstance(lat, float) and isinstance(lon, float) else None,
    )


def parse(q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Page:
    bodies = {url: body for url, (_, body) in cards(doc.markdown).items()}
    rows: list[Row] = []
    for home, product in _pairs(snapshot):
        url = str(home.get("url") or "")
        if not url.startswith("https://www.redfin.com/"):
            continue
        found = _listing(q, home, product, bodies.get(url, ""))
        if q.sold and found.sold_on is None:
            continue  # a sold row needs its date; an undated card is not a sale we can place
        if row := listing_row(found, ref(target, doc, f"Redfin {found.listing_id}")):
            rows.append(row)
    total = as_int(match[1]) if (match := _TOTAL.search(doc.markdown)) else None
    following = None
    if total is not None and total > len(rows) and "/page-" not in target.url:
        following = target.url.rstrip("/") + "/page-2"
    return Page(tuple(rows), total, following)
