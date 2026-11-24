"""Join one complete KAYAK rental quote to its result card, desk, provider and party capacity."""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from itertools import islice
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hearth.availability.dom import text_content, walk
from hearth.availability.offers import Offer, at, stated_taxes

if TYPE_CHECKING:
    from hearth.engine.snapshot import Node

_DATE_HOUR = r"\d{4}-\d\d-\d\d-(?:[01]?\d|2[0-3])h"
_ROUTE = re.compile(rf"/cars/([A-Z]{{3}})(?:-a\d+)?/({_DATE_HOUR})/({_DATE_HOUR})(?:/SUV)?")
_MONEY = re.compile(r"\$([\d,]+(?:\.\d{2})?)")


class Car(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=100)
    model: str
    category: str
    suv: bool
    seats: int = Field(gt=0, le=99)
    agency: str
    seller: str
    pickup: str
    total: Decimal = Field(gt=0, le=1_000_000)
    miles: str = ""
    deposit_extra: bool = False
    tax: str = "taxes/fees not stated"


class CarPage(BaseModel):
    model_config = ConfigDict(frozen=True)
    airport: str
    pickup: str
    dropoff: str
    cars: tuple[Car, ...]


def _card(row: Mapping[str, object], node: Node, data: object, airport: str) -> Car | None:
    groups = row.get("carTypeGroups")
    providers = row.get("providers")
    if (
        not isinstance(groups, list)
        or not isinstance(providers, list)
        or row.get("isAd")
        or row.get("adType")
        or row.get("isOpaque") is not False
        or row.get("isP2P") is not False
    ):
        return None
    # KAYAK alternates "Total" and "$N per day" after the primary amount.
    # Require the same provider's dayPrice as well as its total in the second layout.
    words = [n.text.strip() for n in walk(node) if n.tag == "#text" and n.text.strip()]
    quotes = [
        (i, m[1].replace(",", ""))
        for i, w in enumerate(words)
        if i >= 2
        and (w == "Total" or (w.endswith(" per day") and words[i + 1 : i + 2] == ["View deal"]))
        and (m := _MONEY.fullmatch(words[i - 1]))
    ]
    if len(quotes) != 1:
        return None
    index, amount = quotes[0]
    seller, label = words[index - 2], words[index]
    for provider in providers[:30]:
        code = at(provider, "code")
        if not isinstance(code, str) or at(data, "providerMap", code, "name") != seller:
            continue
        if label != "Total" and (
            at(provider, "dayPrice", "currency") != "USD"
            or label.removesuffix(" per day") != at(provider, "dayPrice", "localizedPrice")
        ):
            continue
        loc = at(data, "carLocationMap", str(at(provider, "pickupLocationId")))
        if (
            at(loc, "airportCode") != airport
            or at(loc, "isAirport") is not True
            or at(provider, "currencyCode") != "USD"
            or at(provider, "totalPrice", "currency") != "USD"
            or at(provider, "isOpaque") is not False
            or at(provider, "isInlineAdOption") is not False
            or at(provider, "carRateType") != "bestAvailable"
        ):
            continue
        car = at(provider, "vehicleDetail")
        model, category = at(car, "brand"), at(car, "localizedCarClassName")
        if (
            model not in words
            or not isinstance(category, str)
            or "or similar " + category not in text_content(node)
        ):
            continue
        fees = at(provider, "knownFees")
        try:
            result = Car.model_validate(
                {
                    "model": model,
                    "tax": stated_taxes(words[index + 1 : index + 2]),
                    "category": category,
                    "suv": "suv" in groups and bool(re.search(r"\bSUV\b", category, re.I)),
                    "seats": at(car, "adultCount"),
                    "agency": at(data, "agencyMap", str(row.get("agencyCode")), "name"),
                    "seller": seller,
                    "pickup": at(loc, "locationType"),
                    "total": at(provider, "totalPrice", "price"),
                    "miles": at(provider, "mileagePolicy", "localizedTotalLimit") or "",
                    "deposit_extra": isinstance(fees, list)
                    and any(
                        at(f, "feeType") == "securityDeposit"
                        and at(f, "feeStatus") == "notIncluded"
                        for f in fees
                    ),
                }
            )
        except ValidationError:
            continue
        if result.total == Decimal(amount):
            return result
    return None


def car_state(root: Node, response: object, source_url: str) -> str:
    if (
        at(response, "status") != "complete"
        or at(response, "cachedResults") is not False
        or at(response, "priceMode") != "total"
        or at(response, "displayCurrencyCode") != "USD"
    ):
        return ""
    # The poll canonicalizes LAX to LAX-a16078 and drops the requested SUV filter.
    route = _ROUTE.fullmatch(str(at(response, "searchUrl", "url")))
    wanted = _ROUTE.fullmatch(urlsplit(source_url).path)
    if not route or not wanted or wanted.groups() != route.groups():
        return ""
    records = at(response, "combinedResults")
    if not isinstance(records, list):
        return ""
    by_id = {
        r["resultId"]: r
        for r in islice(records, 120)
        if isinstance(r, dict) and isinstance(r.get("resultId"), str) and r.get("providers")
    }
    cars = []
    for node in walk(root):
        if (r := by_id.get(node.attrs.get("data-result-id", ""))) and (
            car := _card(r, node, response, route[1])
        ):
            cars.append(car)
            if len(cars) == 100:
                break
    return (
        CarPage(
            airport=route[1], pickup=route[2], dropoff=route[3], cars=tuple(cars)
        ).model_dump_json()
        if cars
        else ""
    )


def car_offers(state: str, url: str, adults: int, suv: bool) -> list[Offer]:
    try:
        page = CarPage.model_validate_json(state)
    except ValidationError:
        return []
    route = _ROUTE.fullmatch(urlsplit(url).path)
    if not route or route.groups() != (page.airport, page.pickup, page.dropoff):
        return []
    rows = []
    for car in page.cars:
        if car.seats < adults or (suv and not car.suv):
            continue
        details = [
            f"{car.model} or similar ({car.category})",
            f"{car.seats} seats",
            car.agency + " via " + car.seller,
            car.pickup.lower().replace("_", " "),
            car.miles,
            "security deposit excluded" if car.deposit_extra else "",
        ]
        rows.append(Offer(car.total, " · ".join(filter(None, details)), car.tax))
    return list(dict.fromkeys(rows))
