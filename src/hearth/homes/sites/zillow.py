"""Zillow search pages: the Next.js page data lists units, buildings and sold homes."""

from decimal import Decimal
from typing import Any
from urllib.parse import urljoin, urlsplit

from hearth.cars.contracts import ReadTarget, Row
from hearth.engine.snapshot import PageSnapshot
from hearth.homes.contracts import HomeQuery
from hearth.homes.normalize import money
from hearth.homes.pages import (
    Page,
    as_decimal,
    as_int,
    bath_range,
    bed_range,
    epoch_day,
    json_script,
    price_field,
    ref,
    size_range,
)
from hearth.homes.rows import Listing, listing_row
from hearth.models import Document

_STATUS = {"rent": "FOR_RENT", "sale": "FOR_SALE", "sold": "SOLD"}


def _results(data: Any) -> tuple[list[Any], dict[str, Any]]:
    try:
        state = data["props"]["pageProps"]["searchPageState"]["cat1"]
        return list(state["searchResults"]["listResults"]), dict(state.get("searchList") or {})
    except (KeyError, TypeError):
        return [], {}


def _point(item: dict[str, Any]) -> tuple[float, float] | None:
    spot = item.get("latLong") or {}
    lat, lon = spot.get("latitude"), spot.get("longitude")
    return (lat, lon) if isinstance(lat, float) and isinstance(lon, float) else None


def _building(q: HomeQuery, item: dict[str, Any], url: str) -> Listing | None:
    offers = [
        (beds, price)
        for unit in item.get("units") or ()
        if isinstance(unit, dict)
        and not unit.get("roomForRent")
        and (beds := as_int(unit.get("beds"))) is not None
        and (price := money(str(unit.get("price", "")))) is not None
    ]
    low, high = q.beds or (None, None)
    asked = [(b, p) for b, p in offers if (low is None or b >= low) and (high is None or b <= high)]
    chosen = asked or offers
    if not chosen:
        return None
    street = str(item.get("address", "")).split(",")[0]
    return Listing(
        source="zillow",
        listing_id=str(item.get("lotId") or item.get("zpid")),
        url=url,
        street=street,
        unit="",
        price_field="rent_usd",
        price=min(p for _, p in chosen),
        basis="from",
        city=item.get("addressCity"),
        state=item.get("addressState"),
        zip=item.get("addressZipcode"),
        building=item.get("buildingName") or item.get("statusText"),
        beds=(min(b for b, _ in chosen), max(b for b, _ in chosen)),
        point=_point(item),
        in_area=not item["relaxed"] if isinstance(item.get("relaxed"), bool) else None,
    )


def _home(q: HomeQuery, item: dict[str, Any], url: str) -> Listing | None:
    info = (item.get("hdpData") or {}).get("homeInfo") or {}
    price = as_decimal(item.get("unformattedPrice")) or as_decimal(info.get("price"))
    if price is None:
        return None
    beds, baths = item.get("beds", info.get("bedrooms")), item.get("baths", info.get("bathrooms"))
    days = as_int(info.get("daysOnZillow"))
    return Listing(
        source="zillow",
        listing_id=str(item.get("zpid")),
        url=url,
        street=str(item.get("addressStreet") or info.get("streetAddress") or ""),
        price_field=price_field(q),
        price=price,
        basis="unit",
        city=item.get("addressCity"),
        state=item.get("addressState"),
        zip=item.get("addressZipcode"),
        beds=bed_range(beds, beds),
        baths=bath_range(baths, baths),
        sqft=size_range(item.get("area"), item.get("area")),
        days_on_site=None if q.sold else days,
        sold_on=epoch_day(info.get("dateSold")) if q.sold else None,
        home_type=str(info["homeType"]).replace("_", " ").lower() if info.get("homeType") else None,
        point=_point(item),
        in_area=not item["relaxed"] if isinstance(item.get("relaxed"), bool) else None,
    )


def parse(q: HomeQuery, target: ReadTarget, doc: Document, snapshot: PageSnapshot) -> Page:
    items, listing = _results(json_script(snapshot, "__NEXT_DATA__"))
    wanted = _STATUS["sold" if q.sold else q.kind]
    rows: list[Row] = []
    for item in items:
        if not isinstance(item, dict) or item.get("statusType") != wanted:
            continue
        url = urljoin("https://www.zillow.com/", str(item.get("detailUrl", "")))
        if urlsplit(url).hostname != "www.zillow.com":
            continue
        found = (
            _building(q, item, url) if item.get("isBuilding") and q.kind == "rent" else None
        ) or (None if item.get("isBuilding") else _home(q, item, url))
        if found and (row := listing_row(found, ref(target, doc, f"Zillow {found.listing_id}"))):
            rows.append(row)
    pagination = listing.get("pagination") or {}
    following = pagination.get("nextUrl") if isinstance(pagination, dict) else None
    query = urlsplit(target.url).query
    next_url = (
        urljoin("https://www.zillow.com/", following) + (f"?{query}" if query else "")
        if isinstance(following, str) and following.startswith("/")
        else None
    )
    return Page(tuple(rows), as_int(listing.get("totalResultCount")), next_url)


def per_sqft(price: Decimal, sqft: int) -> Decimal:
    return (price / sqft).quantize(Decimal(1))
