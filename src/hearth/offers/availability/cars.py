"""Join one complete KAYAK rental quote to its result card, desk, provider and party capacity."""

from __future__ import annotations

import re
from collections.abc import Mapping
from decimal import Decimal
from itertools import islice, pairwise
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hearth.offers.availability.car_route import matching_route, requested_route
from hearth.offers.availability.dom import text_content, walk
from hearth.offers.availability.offers import Offer, at, stated_taxes
from hearth.offers.availability_types import CarClass

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node

_MONEY = re.compile(r"\$((?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{2})?)")
_CLOSED = re.compile(
    r"^No (?:rental )?cars (?:are )?available because the (?:rental desk|location) is closed"
    r" at (?:your|the) (?:selected|requested) (pick-up|drop-off) time\.?$",
    re.I | re.M,
)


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
    undisclosed_classes: tuple[str, ...] = ()


def _vehicle(node: Node, words: list[str], model: object, category: object) -> str | None:
    if not isinstance(model, str) or not isinstance(category, str) or not model or not category:
        return None
    label = "or similar " + category
    if model in words and (
        label in words
        or ("or similar", category) in pairwise(words)
        or any(n.children and text_content(n).strip() == label for n in walk(node))
    ):
        return model
    # Generic Mini cards name the vehicle only in their own image description.
    if category in words and any(
        n.tag == "img" and n.attrs.get("alt") == f"Vehicle type: {category} - {model} or similar"
        for n in walk(node)
    ):
        return model
    if (
        category == "Supplier choice"
        and category in words
        and ("Book and save. Vehicle size determined at pick-up." in words)
    ):
        return category
    return None


def _card(row: Mapping[str, object], node: Node, data: object, airport: str) -> Car | None:
    groups = row.get("carTypeGroups")
    providers = row.get("providers")
    if (
        not isinstance(groups, list)
        or not isinstance(providers, list)
        or row.get("isAd")
        or row.get("adType")
        or not isinstance(row.get("isOpaque"), bool)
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
        and (
            w == "Total"
            or (w.endswith(" per day") and words[i + 1 : i + 2] in (["View deal"], ["Book"]))
        )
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
            or at(provider, "isOpaque") is not row.get("isOpaque")
            or at(provider, "isInlineAdOption") is not False
            or at(provider, "carRateType") != "bestAvailable"
        ):
            continue
        car = at(provider, "vehicleDetail")
        model, category = at(car, "brand"), at(car, "localizedCarClassName")
        model = _vehicle(node, words, model, category)
        if model is None or not isinstance(category, str):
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
    route = matching_route(root, str(at(response, "searchUrl", "url")), source_url)
    if not route:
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
    undisclosed: set[str] = set()
    for node in walk(root):
        row = by_id.get(node.attrs.get("data-result-id", ""))
        if row and (car := _card(row, node, response, route[0])):
            if row["isOpaque"]:
                # The seller accepts the booking but KAYAK withholds the rental agency.
                undisclosed.add("suv" if car.suv else car.category)
            else:
                cars.append(car)
                if len(cars) == 100:
                    break
    if not cars and not undisclosed:
        return ""
    return CarPage(
        airport=route[0],
        pickup=route[1],
        dropoff=route[2],
        cars=tuple(dict.fromkeys(cars)),
        undisclosed_classes=tuple(sorted(undisclosed)),
    ).model_dump_json()


def _class_label(category: str) -> str:
    name = category.casefold()
    return "intermediate" if name == "midsize" else name


def _category_matches(car: Car, wanted: CarClass | None) -> bool:
    if wanted == "suv":
        return car.suv
    return wanted is None or _class_label(car.category) == _class_label(wanted)


def _offer(car: Car) -> Offer:
    vehicle = (
        "Supplier choice (size determined at pick-up)"
        if car.model == "Supplier choice"
        else f"{car.model} or similar ({car.category})"
    )
    details = [
        vehicle,
        f"{car.seats} seats",
        car.agency + " via " + car.seller,
        car.pickup.lower().replace("_", " "),
        car.miles,
        "security deposit excluded" if car.deposit_extra else "",
    ]
    return Offer(car.total, " · ".join(filter(None, details)), car.tax)


def _no_quotes(markdown: str) -> str:
    # Use the finished list's own count, never loading estimates or prices in a promotion.
    done = re.search(r"^Our work here is done\. ([\d,]+) cars? found\.$", markdown, re.M)
    if done and done[1] == "0":
        if closed := _CLOSED.search(markdown):
            return f"The source reported 0 cars because the desk is closed at the {closed[1]} time."
        return "The source reported 0 cars for the requested dates and hours."
    count = f"The source reported {done[1]} cars. " if done else ""
    return count + "Could not verify a rental company, class and total on the same card."


def car_selection(
    state: str,
    url: str,
    adults: int,
    car_class: CarClass | None,
    max_price: Decimal | None,
    markdown: str,
) -> tuple[list[Offer], str]:
    try:
        page = CarPage.model_validate_json(state)
    except ValidationError:
        return [], _no_quotes(markdown)
    if requested_route(url) != (page.airport, page.pickup, page.dropoff):
        return [], "The source did not confirm the requested airport, dates and hours."
    eligible = [c for c in page.cars if _category_matches(c, car_class)]
    if not eligible:
        why = _no_quotes(markdown)
        if car_class:
            why = f"Car class {car_class} matched none of {len(page.cars)} verified rental offers."
            if any(
                _class_label(cat) == _class_label(car_class) for cat in page.undisclosed_classes
            ):
                why += " The source showed this class without naming the rental company."
        return [], why
    capacity = [c for c in eligible if c.seats >= adults]
    if not capacity:
        return [], f"The {adults}-seat requirement removed all {len(eligible)} matching offers."
    rows = list(
        dict.fromkeys(_offer(c) for c in capacity if max_price is None or c.total <= max_price)
    )
    if not rows:
        return [], f"The USD {max_price} price limit removed all {len(capacity)} matching offers."
    return rows, ""
