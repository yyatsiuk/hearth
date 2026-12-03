"""HotPads search pages: a JSON-LD item list of buildings and homes, cards for bed counts."""

import re
from typing import Any

from hearth.engine.extract.structured_data import schema_types
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.pages import Page, as_decimal, as_int, bed_range, cards, ld_items, ref
from hearth.offers.homes.rows import Listing, listing_row

_BEDS = re.compile(r"(Studio|\d+)(?:\s*-\s*(\d+))?\s*beds?\b", re.IGNORECASE)


def _graph(snapshot: PageSnapshot) -> list[dict[str, Any]]:
    for document in ld_items(snapshot):
        if isinstance(document, dict) and isinstance(document.get("@graph"), list):
            for node in document["@graph"]:
                if isinstance(node, dict) and "ItemList" in schema_types(node.get("@type")):
                    return [node]
    return []


def _beds(body: str, item: dict[str, Any]) -> tuple[int, int] | None:
    if match := _BEDS.search(body):
        low = "0" if match[1].casefold() == "studio" else match[1]
        return bed_range(low, match[2] or low)
    rooms = item.get("numberOfBedrooms")
    return bed_range(rooms, rooms)


def _listing(item: dict[str, Any], body: str) -> Listing | None:
    address, offer = item.get("address") or {}, item.get("offers") or {}
    if not isinstance(address, dict) or not isinstance(offer, dict):
        return None
    low = as_decimal(offer.get("lowPrice", offer.get("price")))
    high = as_decimal(offer.get("highPrice"))
    url = str(item.get("url") or "")
    if low is None or not url.startswith("https://hotpads.com/"):
        return None
    building = "AggregateOffer" in schema_types(offer.get("@type"))
    return Listing(
        source="hotpads",
        listing_id=url.rstrip("/").removesuffix("/pad").rsplit("-", 1)[-1],
        url=url,
        street=str(address.get("streetAddress") or ""),
        unit="" if building else None,
        price_field="rent_usd",
        price=low,
        price_high=high if high is not None and high > low else None,
        # An aggregate offer spans every unit size the building lists.
        basis="from" if building else "unit",
        city=address.get("addressLocality"),
        state=address.get("addressRegion"),
        zip=address.get("postalCode"),
        building=item.get("name") if building else None,
        beds=_beds(body, item),
        extra=(("price_scope", "all unit sizes"),) if building else (),
    )


def parse(q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Page:
    if q.kind != "rent":
        return Page(())
    bodies = {url: body for url, (_, body) in cards(doc.markdown).items()}
    rows: list[Row] = []
    total = None
    for node in _graph(snapshot):
        total = as_int(node.get("numberOfItems"))
        for element in node.get("itemListElement") or ():
            item = element.get("item") if isinstance(element, dict) else None
            if not isinstance(item, dict):
                continue
            listing = _listing(item, bodies.get(str(item.get("url")), ""))
            if listing and (
                row := listing_row(listing, ref(target, doc, f"HotPads {listing.listing_id}"))
            ):
                rows.append(row)
    return Page(tuple(rows), total)
