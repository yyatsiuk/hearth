"""Trulia search pages: the Next.js search data lists homes; nearby homes are kept apart."""

from typing import Any
from urllib.parse import urljoin, urlsplit

from hearth.engine.snapshot.model import PageSnapshot
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget, Row
from hearth.offers.homes.contracts import HomeQuery
from hearth.offers.homes.normalize import numbers
from hearth.offers.homes.pages import (
    Page,
    as_decimal,
    as_int,
    bath_range,
    bed_range,
    json_script,
    price_field,
    ref,
    size_range,
)
from hearth.offers.homes.rows import Listing, listing_row

# A room in a shared home is not a home to rent.
_SKIP = {"RENTAL_R4R"}


def _span(value: Any, single: str = "value") -> tuple[object, object]:
    if not isinstance(value, dict):
        return None, None
    if single in value:
        return value[single], value[single]
    return value.get("min"), value.get("max")


def _listing(q: HomeQuery, home: dict[str, Any]) -> Listing | None:
    location = home.get("location") or {}
    price = home.get("price") or {}
    low, high = (as_decimal(v) for v in _span(price, "price"))
    path = home.get("url")
    kind = (home.get("metadata") or {}).get("unifiedListingType")
    if low is None or not isinstance(path, str) or kind in _SKIP:
        return None
    building = path.startswith("/building/")
    area = numbers(str((home.get("floorSpace") or {}).get("formattedDimension") or ""))
    spot = location.get("coordinates") or {}
    lat, lon = spot.get("latitude"), spot.get("longitude")
    return Listing(
        source="trulia",
        listing_id=str(home.get("typedHomeId") or path.rstrip("/").rsplit("-", 1)[-1]),
        url=urljoin("https://www.trulia.com/", path),
        street=str(location.get("streetAddress") or ""),
        unit="" if building else None,
        price_field=price_field(q),
        price=low,
        price_high=high if high is not None and high > low else None,
        basis="from" if building or (high is not None and high > low) else "unit",
        city=location.get("city"),
        state=location.get("stateCode"),
        zip=location.get("zipCode"),
        beds=bed_range(*_span(home.get("bedrooms"))),
        baths=bath_range(*_span(home.get("bathrooms"))),
        sqft=size_range(area[0], area[-1]) if area else None,
        features=tuple(
            str(tag.get("formattedName"))
            for tag in home.get("tags") or ()
            if isinstance(tag, dict) and tag.get("formattedName")
        ),
        point=(lat, lon) if isinstance(lat, float) and isinstance(lon, float) else None,
        # Homes outside the asked area come in a separate list (nearByHomes), not here.
        in_area=True,
    )


def parse(q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Page:
    data = json_script(snapshot, "__NEXT_DATA__")
    try:
        search = data["props"]["searchData"]
        homes = list(search.get("homes") or ())
    except (KeyError, TypeError):
        return Page(())
    rows: list[Row] = []
    for home in homes:
        if not isinstance(home, dict) or (listing := _listing(q, home)) is None:
            continue
        if urlsplit(listing.url).hostname != "www.trulia.com":
            continue
        if row := listing_row(listing, ref(target, doc, f"Trulia {listing.listing_id}")):
            rows.append(row)
    return Page(tuple(rows), as_int(search.get("totalHomes")))
