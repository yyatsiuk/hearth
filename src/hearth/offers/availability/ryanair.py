"""Ryanair's public one-way fare calendar returns dated, currency-labelled day records."""

import json
import re
from datetime import date, datetime
from decimal import Decimal

from hearth.models import Document
from hearth.offers.availability.offers import at


def _day_fare(row: object, month: date) -> tuple[date, Decimal] | None:
    if at(row, "soldOut") is not False or at(row, "unavailable") is not False:
        return None
    try:
        day = date.fromisoformat(str(at(row, "day")))
        depart = datetime.fromisoformat(str(at(row, "departureDate")))
        arrive = datetime.fromisoformat(str(at(row, "arrivalDate")))
    except ValueError:
        return None
    if day.replace(day=1) != month or depart.date() != day or arrive.date() < day:
        return None
    price = at(row, "price")
    major, minor = at(price, "valueMainUnit"), at(price, "valueFractionalUnit")
    if (
        at(price, "currencyCode") != "USD"
        or at(price, "currencySymbol") != "$"
        or not isinstance(major, str)
        or not re.fullmatch(r"[0-9]{1,6}", major)
        or not isinstance(minor, str)
        or not re.fullmatch(r"[0-9]{2}", minor)
    ):
        return None
    amount = Decimal(major + "." + minor)
    return (day, amount) if amount > 0 and amount == at(price, "value") else None


def daily_fares(doc: Document, month: date) -> dict[date, Decimal]:
    if doc.content_type != "json" or len(doc.markdown) > 60_000:
        return {}
    try:
        outbound = at(json.loads(doc.markdown, parse_float=Decimal), "outbound")
    except (ValueError, RecursionError):
        return {}
    offers = at(outbound, "fares")
    if not isinstance(offers, list) or not 1 <= len(offers) <= 31:
        return {}
    days: dict[date, Decimal] = {}
    for row in offers:
        if record := _day_fare(row, month):
            day, amount = record
            if day in days:
                return {}
            days[day] = amount
    return days if days and _bounds_match(outbound, days, month) else {}


def _bounds_match(outbound: object, days: dict[date, Decimal], month: date) -> bool:
    # The public source repeats the month's two extrema as complete day records.
    for label, amount in (("minFare", min(days.values())), ("maxFare", max(days.values()))):
        bound = _day_fare(at(outbound, label), month)
        if not bound or days.get(bound[0]) != bound[1] or bound[1] != amount:
            return False
    return True
