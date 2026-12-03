"""Rent.com search pages: Next.js listing data, with each listing's match for the filter."""

from typing import Any

from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.pages import (
    Page,
    as_decimal,
    as_int,
    bath_range,
    bed_range,
    json_script,
    ref,
    size_range,
)
from hearth.offers.homes.rows import Listing, listing_row


def _search(data: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        location = data["props"]["pageProps"]["pageData"]["location"]
        return dict(location), dict(location["listingSearch"])
    except (KeyError, TypeError):
        return {}, {}


def _listing(item: dict[str, Any], match: dict[str, Any], area: str | None) -> Listing | None:
    prices = match.get("prices") or {}
    low = as_decimal(prices.get("low")) or as_decimal(item.get("price"))
    high = as_decimal(prices.get("high"))
    path = item.get("urlPathname")
    place = item.get("location") or {}
    if low is None or not isinstance(path, str) or not path.startswith("/"):
        return None
    beds = match.get("beds") or item.get("bedRange") or {}
    baths = match.get("baths") or {}
    sqft = match.get("sqFtRange") or {}
    several = (as_int(match.get("totalAvailable")) or 1) > 1
    ranged = high is not None and high > low
    building = ranged or several or str(item.get("priceText", "")).endswith("+")
    lat, lon = place.get("lat"), place.get("lng")
    hoods = item.get("hoodIds")
    return Listing(
        source="rentcom",
        listing_id=str(item.get("id")),
        url=f"https://www.rent.com{path}",
        street=str(item.get("address") or ""),
        unit="" if building else None,
        price_field="rent_usd",
        price=low,
        price_high=high if ranged else None,
        basis="from" if building else "unit",
        city=place.get("city"),
        state=place.get("stateAbbr"),
        zip=place.get("zip") or item.get("zipCode"),
        building=item.get("name") if building else None,
        beds=bed_range(beds.get("low", beds.get("min")), beds.get("high", beds.get("max"))),
        baths=bath_range(baths.get("low"), baths.get("high")),
        sqft=size_range(sqft.get("min"), sqft.get("max")),
        features=tuple(
            label for label in item.get("amenitiesHighlighted") or () if isinstance(label, str)
        ),
        point=(lat, lon) if isinstance(lat, float) and isinstance(lon, float) else None,
        # The site files each listing under neighbourhood ids; the page names its own.
        in_area=(area in {str(h) for h in hoods}) if area and isinstance(hoods, list) else None,
    )


def parse(q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Page:
    if q.kind != "rent":
        return Page(())
    location, search = _search(json_script(snapshot, "__NEXT_DATA__"))
    area = str(location.get("shapeId")) if location.get("type") == "hood" else None
    matches = {
        str(m.get("listingId")): m
        for m in search.get("filterMatchResults") or ()
        if isinstance(m, dict)
    }
    rows: list[Row] = []
    for item in search.get("listings") or ():
        if not isinstance(item, dict):
            continue
        listing = _listing(item, matches.get(str(item.get("id")), {}), area)
        if listing and (
            row := listing_row(listing, ref(target, doc, f"Rent. {listing.listing_id}"))
        ):
            rows.append(row)
    return Page(tuple(rows), as_int(search.get("total")))
