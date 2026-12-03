"""Zumper search pages: the page's preloaded state lists each building or unit."""

from typing import Any
from urllib.parse import urljoin, urlsplit

from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.pages import (
    Page,
    as_decimal,
    as_int,
    assigned_json,
    bath_range,
    bed_range,
    epoch_day,
    ref,
    size_range,
)
from hearth.offers.homes.places import same_name
from hearth.offers.homes.rows import Listing, listing_row


def _listables(state: Any) -> tuple[list[Any], dict[str, Any]]:
    try:
        found = state["currentSearch"]["listables"]
        return list(found.get("listables") or ()), dict(found)
    except (KeyError, TypeError, AttributeError):
        return [], {}


def _listing(q: HomeQuery, item: dict[str, Any]) -> Listing | None:
    low, high = as_decimal(item.get("min_price")), as_decimal(item.get("max_price"))
    path = item.get("url")
    if low is None or not isinstance(path, str) or not path.startswith("/"):
        return None
    building = isinstance(item.get("building_id"), int) and str(path).startswith(
        "/apartment-buildings/"
    )
    ranged = high is not None and high > low
    hood = item.get("neighborhood_name")
    lat, lon = item.get("lat"), item.get("lng")
    return Listing(
        source="zumper",
        listing_id=str(item.get("listing_id")),
        url=urljoin("https://www.zumper.com/", path),
        street=str(item.get("address") or ""),
        unit="" if building and ranged else None,
        price_field="rent_usd",
        price=low,
        price_high=high if ranged else None,
        # A building's range spans several units; one price is one unit's rent.
        basis="from" if ranged else "unit",
        city=item.get("city"),
        state=item.get("state"),
        zip=item.get("zipcode"),
        building=item.get("building_name"),
        beds=bed_range(item.get("min_bedrooms"), item.get("max_bedrooms")),
        baths=bath_range(item.get("min_bathrooms"), item.get("max_bathrooms")),
        sqft=size_range(item.get("min_square_feet"), item.get("max_square_feet")),
        features=tuple(
            label
            for key in ("amenity_tags", "building_amenity_tags")
            for label in item.get(key) or ()
            if isinstance(label, str) and len(label) <= 40
        ),
        listed_on=epoch_day(item.get("listed_on")),
        point=(lat, lon) if isinstance(lat, float) and isinstance(lon, float) else None,
        in_area=same_name(hood, q.place.hood) if q.place.hood and isinstance(hood, str) else None,
    )


def parse(q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Page:
    items, found = _listables(assigned_json(snapshot, "__PRELOADED_STATE__"))
    rows: list[Row] = []
    for item in items:
        if not isinstance(item, dict) or (listing := _listing(q, item)) is None:
            continue
        if urlsplit(listing.url).hostname != "www.zumper.com":
            continue
        if row := listing_row(listing, ref(target, doc, f"Zumper {listing.listing_id}")):
            rows.append(row)
    total = as_int(found.get("matching"))
    return Page(tuple(rows), total)
