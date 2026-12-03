"""Fields with the same meaning on dealer and online retailer vehicle panels."""

import re
from collections.abc import Iterator
from decimal import Decimal
from typing import Literal

from hearth.offers.cars.contracts import Claim, Ref
from hearth.offers.cars.dealers.addresses import MAKES
from hearth.offers.cars.dealers.cards import Card
from hearth.offers.cars.privacy import has_contact, mentions_private_name, private_names

type Unit = Literal["USD", "mi", "count", "days"] | None
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,2}|[0-9]{1,9})"
CASH = rf"\$\s*({NUMBER}(?:\.[0-9]{{2}})?)"
_MILES = re.compile(
    rf"(?:Mileage|Odometer)\s*[:|]?\s*({NUMBER}(?:\.\d)?k?)(?: mi(?:les)?\.?)?", re.I
)
_MI_TOKEN = re.compile(rf"({NUMBER}(?:\.\d)?k?)\s*(?:mi|miles)\.?", re.I)
_VIN = re.compile(r"VIN(?:\s*(?:#|number))?\s*[:|]?\s*([A-HJ-NPR-Z0-9]{17})", re.I)
_STOCK = re.compile(
    r"Stock(?:\s*(?:#|:|\|)|\s+(?:no\.?|number|ID)\b|\s+)\s*[:|]?\s*([a-z0-9][a-z0-9-]{0,23})", re.I
)
_STATES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|DC|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|"
    "MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|PR"
)
_CITY = r"[A-Za-z][A-Za-z .'-]{0,40},\s*(?:" + _STATES + r")"
_STORES = re.compile(
    r"(?:(?:Available at |Store:\s*|At )?(CarMax [A-Za-z .'-]{2,40})|"
    r"(?:Dealership:\s*|Dealer:\s*)?((?:(?:"
    + "|".join(map(re.escape, MAKES))
    + r") of |AutoNation )[A-Za-z .'-]{2,45}))"
)
_HISTORY = re.compile(r"(?:no (?:reported accidents|accidents reported)|no accidents)", re.I)


def claim(
    ref: Ref,
    field: str,
    value: str | int | Decimal,
    unit: Unit = None,
    qualifier: str | None = None,
    *,
    label: str | None = None,
) -> Claim:
    evidence = ref.model_copy(update={"locator": f"{ref.locator} / {label or field}"})
    return Claim(field=field, value=value, unit=unit, refs=(evidence,), qualifier=qualifier)


def labelled_amount(line: str, labels: str) -> tuple[str, Decimal] | None:
    """A whole price line or table row, never a substring of financing or fine print."""
    line = line.strip(" |")
    if match := re.fullmatch(rf"({labels})\s*[:|]?\s*{CASH}", line, re.I):
        label, value = match.groups()
    elif match := re.fullmatch(rf"{CASH}\s*[|:]?\s*({labels})", line, re.I):
        value, label = match.groups()
    else:
        return None
    return label, Decimal(value.replace(",", ""))


def labelled_lines(lines: tuple[str, ...]) -> Iterator[str]:
    for i, line in enumerate(lines):
        yield line
        # Adjacent label and number are common when a definition list becomes Markdown.
        if i + 1 < len(lines) and re.fullmatch(CASH, lines[i + 1]):
            yield f"{line} {lines[i + 1]}"


def identifiers(
    card: Card, *, linked_vin: str | None, linked_stock: str | None
) -> tuple[str | None, str | None] | None:
    vins = {m[1].upper() for line in card.lines if (m := _VIN.fullmatch(line))}
    stocks = {
        m[1] for line in card.lines if (m := _STOCK.fullmatch(line)) and not has_contact(m[1])
    }
    if linked_vin:
        vins.add(linked_vin)
    if linked_stock:
        stocks.add(linked_stock)
    if len(vins) > 1 or len(stocks) > 1:
        return None
    return next(iter(vins), None), next(iter(stocks), None)


def mileage(lines: tuple[str, ...]) -> Iterator[tuple[int, str]]:
    for line in lines:
        if re.search(r"\b(?:distance|away|from|shipping|store|pickup|delivery)\b", line, re.I):
            continue
        for part in re.split(r"\s*[|·•]\s*", line):
            if m := _MILES.fullmatch(part) or _MI_TOKEN.fullmatch(part):
                token = m[1].lower().replace(",", "")
                value = Decimal(token.removesuffix("k")) * (1000 if token.endswith("k") else 1)
                if value == int(value):
                    yield int(value), part


def _place_fields(line: str, ref: Ref) -> Iterator[Claim]:
    if m := re.fullmatch(
        rf"(?:Vehicle location|Located (?:in|at)|Location)\s*[:|]?\s*({_CITY})", line
    ):
        yield claim(ref, "location", m[1])
        yield claim(ref, "country", "US", qualifier="US state in vehicle location")
    elif m := re.fullmatch(
        rf"(Home delivery to|Deliver(?:y)? to|Ship(?:ping)? to)\s*[:|]?\s*({_CITY}|[0-9]{{5}})",
        line,
        re.I,
    ):
        yield claim(ref, "shipping_destination", m[2], qualifier=m[1].casefold())
    elif re.fullmatch(r"pickup only|delivery (?:is )?(?:not available|unavailable)", line, re.I):
        yield claim(ref, "fulfillment", "pickup only", qualifier=line)
    elif m := re.fullmatch(
        r"(?:Pick[ -]?up(?: available)? (?:at|in)|Pick[ -]?up:)\s*(CarMax [a-zA-Z .'-]{2,40})",
        line,
        re.I,
    ):
        yield claim(ref, "pickup_store", m[1])
    elif m := _STORES.fullmatch(line):
        yield claim(ref, "store", m[1] or m[2])


def vehicle_fields(card: Card, ref: Ref) -> Iterator[Claim]:
    car = card.car
    yield claim(ref, "year", car.year)
    yield claim(ref, "make", car.make)
    yield claim(ref, "model", car.model)
    if car.trim:
        yield claim(ref, "trim", car.trim)
    if car.condition:
        yield claim(
            ref,
            "condition",
            "new" if car.condition.lower() == "new" else "used",
            qualifier=car.condition,
        )
    elif ref.source in {"carmax", "carvana", "lithia"}:
        # These two retailers sell used cars; the Lithia route explicitly selects used stock.
        yield claim(ref, "condition", "used", qualifier="used vehicle inventory")
    yield claim(
        ref, "seller_type", "dealer" if ref.source in {"lithia", "autonation"} else "retailer"
    )
    for miles, label in dict.fromkeys(mileage(card.lines)):
        yield claim(ref, "miles", miles, "mi", label)
        if "k" in label.lower():
            yield claim(ref, "odometer_qualifier", f"rounded ({label})")
    names = private_names(card.lines)
    for line in card.lines:
        if not mentions_private_name(line, names):
            yield from _place_fields(line, ref)
        if m := re.fullmatch(r"(\d{1,4}) days (?:on (?:the )?market|listed)", line, re.I):
            yield claim(ref, "days_listed", int(m[1]), "days")
        elif _HISTORY.fullmatch(line):
            yield claim(ref, "accident_label", line)
        elif re.fullmatch(r"(?:single[ -]owner|one[ -]owner|1[ -]owner)(?: vehicle)?", line, re.I):
            yield claim(ref, "owners", 1, "count", line)
        elif m := re.fullmatch(
            r"Vehicle distance:\s*(\d{1,4}(?:\.\d+)?) (?:mi|miles) from (?:ZIP )?(\d{5})",
            line,
            re.I,
        ):
            yield claim(ref, "distance_mi", Decimal(m[1]), "mi", "displayed distance from ZIP")
            yield claim(ref, "origin_zip", m[2])
