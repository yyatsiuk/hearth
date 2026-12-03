"""Project the public TrueCar inventory search already present in Next.js."""

import json
import re
from collections.abc import Iterator
from typing import Any

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.marketplaces.addresses import listing_link
from hearth.offers.cars.marketplaces.trims import title_trim
from hearth.offers.cars.vin import normalize_vin

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_CITY = re.compile(r"[A-Za-z]+(?:[ .'-][A-Za-z]+){0,5}")
_STATE = re.compile(r"[A-Z]{2}")
_BUDGET = 1_000_000


def _object(data: object, key: str) -> dict[str, Any]:
    value = data.get(key) if isinstance(data, dict) else None
    return value if isinstance(value, dict) else {}


def _search_nodes(state: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for name, value in _object(state, "ROOT_QUERY").items():
        if not str(name).startswith("marketplaceListingSearch(") or not isinstance(value, dict):
            continue
        edges = value.get("edges")
        if (
            value.get("isFallback")
            or type(value.get("totalCount")) is not int
            or not isinstance(edges, list)
        ):
            continue
        for edge in edges[:200]:
            identifier = _object(edge, "node").get("__ref")
            item = _object(state, identifier) if isinstance(identifier, str) else {}
            if item.get("__typename") == "ConsumerSummaryListing":
                yield item


def _name(q_value: str | None, slug: str) -> str:
    if q_value and q_value.casefold().replace(" ", "-") == slug:
        return q_value
    return slug.replace("-", " ").title()


def _row(q: CarQuery, target: ReadTarget, doc: Document, item: dict[str, Any]) -> Row | None:
    vehicle = _object(item, "vehicle")
    make = _object(vehicle, "make").get("slug")
    model = _object(vehicle, "model").get("slug")
    year = vehicle.get("year")
    vin = vehicle.get("vin")
    details = _object(vehicle, "details")
    if not isinstance(vin, str):
        vin = details.get("vin")
    amount = _object(item, "pricing").get("listPrice")
    if not (
        isinstance(vin, str)
        and (vin := normalize_vin(vin))
        and isinstance(make, str)
        and _SLUG.fullmatch(make)
        and isinstance(model, str)
        and _SLUG.fullmatch(model)
        and type(year) is int
        and 1886 <= year <= 2100
        and type(amount) is int
        and 0 < amount <= 100_000_000
    ):
        return None
    # This is the publisher's public vehicle route for its VIN and model slugs.
    link = listing_link(
        "truecar", f"/used-cars-for-sale/listing/{vin}/{year}-{make}-{model}/", target.url
    )
    if link is None:
        return None
    ref = Ref(
        source=target.source,
        url=target.url,
        read_at=doc.fetched_at,
        locator=f"Listing {vin} primary search state",
    )
    trim = _object(vehicle, "style").get("trimName")
    city, state = details.get("dealerCity"), details.get("dealerState")
    dealer_location = (
        f"{city}, {state}"
        if isinstance(city, str)
        and _CITY.fullmatch(city)
        and isinstance(state, str)
        and _STATE.fullmatch(state)
        else None
    )
    status = str(vehicle.get("condition", "")).casefold()
    grade = str(_object(item, "marketAnalysis").get("priceQuality", "")).casefold()
    fields = {
        "year": year,
        "make": _name(q.make, make),
        "model": _name(q.model, model),
        "vin": vin,
        # The state labels this field as the trim; only configuration words are dropped.
        "trim": title_trim(trim) if isinstance(trim, str) else None,
        "listing_url": link.url,
        "sale_state": "active",
        "condition": status if status in {"used", "new"} else None,
        "seller_type": "dealer" if item.get("dealership") else None,
        "deal_label": f"{grade.title()} price"
        if grade in {"excellent", "great", "good", "fair", "high"}
        else None,
    }
    claims = [
        Claim(field=k, value=v, unit=None, refs=(ref,)) for k, v in fields.items() if v is not None
    ]
    claims.append(Claim(field="ask_usd", value=amount, unit="USD", refs=(ref,)))
    if dealer_location and not item.get("distanceRetailing") and not item.get("isMultiLocation"):
        claims.append(
            Claim(
                field="location",
                value=dealer_location,
                unit=None,
                refs=(ref,),
                qualifier="displayed dealer city",
            )
        )
    miles = vehicle.get("mileage")
    if type(miles) is int and 0 <= miles <= 2_000_000:
        claims.append(Claim(field="miles", value=miles, unit="mi", refs=(ref,)))
    return Row(key=f"truecar/{vin}", kind="listing", refs=(ref,), claims=tuple(claims))


def read_state(q: CarQuery, target: ReadTarget, doc: Document, raw: str) -> Iterator[Row]:
    if not raw or len(raw) > _BUDGET:
        return
    try:
        state = _object(_object(json.loads(raw), "props"), "pageProps").get("__APOLLO_STATE__")
        if isinstance(state, str):
            state = json.loads(state)
    except (ValueError, RecursionError):
        return
    if isinstance(state, dict):
        for item in _search_nodes(state):
            if row := _row(q, target, doc, item):
                yield row
