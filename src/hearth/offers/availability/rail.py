"""Eurostar direct trains whose dated fare button and adult price record agree."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from itertools import islice
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from hearth.offers.availability.dom import text_content, walk
from hearth.offers.availability.offers import Offer, at, stated_taxes

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node

STATIONS = {"london": "7015400", "paris": "8727100"}


class RailFare(BaseModel):
    model_config = ConfigDict(frozen=True, str_max_length=80)
    train: str = Field(pattern=r"^\d{3,5}$")
    origin: str
    destination: str
    start: date
    depart: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    arrive: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    minutes: int = Field(gt=0, le=1440)
    service: str = Field(pattern="^Eurostar (Standard|Plus|Premier)$")
    tax: str = "taxes/fees not stated"
    gbp: Decimal = Field(gt=0, le=1_000_000)


_FARES = TypeAdapter(tuple[RailFare, ...])
_BUTTON = re.compile(r"(\d{3,5})-(\d{4}-\d\d-\d\d)-(\d\d:\d\d)-(\d\d:\d\d)-tab-\d-panel")


def _direct(fare: object) -> RailFare | None:
    legs = at(fare, "legs")
    if not isinstance(legs, list) or len(legs) != 1:
        return None
    leg = legs[0]
    products = at(leg, "products")
    if not isinstance(products, list) or len(products) != 1:
        return None
    adult = products[0]
    price = at(adult, "price")
    if (
        at(adult, "passengerAgeGroup", "type") != "AD"
        or at(adult, "isFareAddOn") is not False
        or at(leg, "serviceType", "code") != "ES"
        or at(leg, "timing", "departureDate") != at(leg, "timing", "arrivalDate")
        or any(at(fare, "prices", k) != price for k in ("total", "displayPrice", "adult"))
        or any(at(fare, "prices", k) != 0 for k in ("child", "senior", "youth"))
    ):
        return None
    try:
        return RailFare.model_validate(
            {
                "train": at(leg, "serviceName"),
                "origin": at(leg, "origin", "uic"),
                "destination": at(leg, "destination", "uic"),
                "start": at(leg, "timing", "departureDate"),
                "depart": at(leg, "timing", "departureTime"),
                "arrive": at(leg, "timing", "arrivalTime"),
                "minutes": at(leg, "timing", "duration"),
                "service": at(leg, "classOfService", "name"),
                "gbp": price,
            }
        )
    except ValidationError:
        return None


def rail_state(root: Node, response: object) -> str:
    journeys = at(response, "data", "journeySearch", "outbound", "journeys")
    if not isinstance(journeys, list):
        return ""
    by_button = {}
    for journey in islice(journeys, 100):
        fares = at(journey, "fares")
        if isinstance(fares, list):
            for fare in fares[:8]:
                if row := _direct(fare):
                    by_button[
                        row.train, str(row.start), row.depart, row.arrive, row.service, row.gbp
                    ] = row
    rows = []
    for n in walk(root):
        if (
            n.attrs.get("data-testid") != "search-results-outbound-tab"
            or n.attrs.get("aria-disabled") != "false"
        ):
            continue
        button = _BUTTON.fullmatch(n.attrs.get("data-e2e", ""))
        label = text_content(n)
        service = re.search(r"\b(Eurostar (?:Standard|Plus|Premier))\b", label)
        prices = [
            text_content(x)
            for x in walk(n)
            if x.attrs.get("data-testid") == "search-results-outbound-journey-price"
        ]
        amount = re.fullmatch(r"£(\d+(?:\.\d{2})?)", prices[0]) if len(prices) == 1 else None
        if button and amount and service:
            train, day, depart, arrive = button.groups()
            if row := by_button.get((train, day, depart, arrive, service[1], Decimal(amount[1]))):
                tax = stated_taxes(x.text for x in walk(n) if x.tag == "#text")
                rows.append(row.model_copy(update={"tax": tax}))
    return _FARES.dump_json(tuple(rows[:300])).decode() if rows else ""


def rail_offers(state: str, origin: str, destination: str, start: date) -> list[Offer]:
    try:
        rows = _FARES.validate_json(state)
    except ValidationError:
        return []
    return [
        Offer(
            r.gbp,
            f"{r.depart}-{r.arrive} · {r.minutes // 60}h {r.minutes % 60:02}m"
            f" · ES {r.train} · {r.service}",
            r.tax,
        )
        for r in dict.fromkeys(rows)
        if (r.origin, r.destination, r.start) == (origin, destination, start)
    ]
