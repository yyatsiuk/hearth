"""Carvana's rendered detail hero and labelled vehicle history."""

import re
from decimal import Decimal
from itertools import pairwise
from urllib.parse import parse_qs, urlsplit

from hearth.models import Document
from hearth.offers.cars.contracts import Claim, Row
from hearth.offers.cars.dealers.cards import plain
from hearth.offers.cars.dealers.fields import CASH
from hearth.offers.cars.marketplaces.trims import trim_label
from hearth.offers.cars.vin import join_vin

_ODOMETER = re.compile(
    r"(.{1,40}?)\s+(Sedan|SUV|Hatchback|Coupe|Wagon|Convertible|Pickup)(?:\s+[245]D)?"
    r"\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,6})\s+miles?",
    re.I,
)
_VIN = re.compile(r"(?:VIN[ :]*?)?([A-HJ-NPR-Z0-9]{17})", re.I)
_HISTORY = {"accident reported", "no accidents reported", "no reported accidents"}
_TITLE = {"clean title", "salvage title", "rebuilt title", "branded title", "flood title"}

_REPORT = re.compile(
    r"\[View Report(?:\s+\(opens in a new tab\))?\]"
    r"\((https://www\.carfax\.com/VehicleHistory/p/Report\.cfx\?[^()\s]+)\)",
    re.I,
)


def _history_vins(details: str, row: Row) -> tuple[Claim, ...]:
    matched: set[str] = set()
    for link in _REPORT.findall(details):
        vals = parse_qs(urlsplit(link).query).get("vin", [])
        if len(vals) == 1 and (vin := join_vin(vals[0])):
            matched.add(vin)
    ref = row.refs[0].model_copy(update={"locator": f"{row.key}; VIN in linked history report"})
    return tuple(Claim(field="vin", value=vin, unit=None, refs=(ref,)) for vin in sorted(matched))


def _observed(row: Row, field: str) -> str:
    return next((str(c.value) for c in row.claims if c.field == field), "")


def _facts(data: tuple[str, ...], row: Row) -> tuple[Claim, ...]:
    ref = row.refs[0].model_copy(update={"locator": f"{row.key}; vehicle specs and history"})
    source_facts: dict[str, set[str]] = {}
    for kind, value in pairwise(data):
        if kind.casefold() == "drivetrain" and value.upper() in {"FWD", "RWD", "AWD", "4WD"}:
            source_facts.setdefault("drivetrain", set()).add(value.upper())
        elif kind.casefold() == "fuel type" and value.casefold() in {
            "gas",
            "gasoline",
            "hybrid",
            "electric",
            "diesel",
        }:
            fuel = "Gasoline" if value.casefold() == "gas" else value
            source_facts.setdefault("fuel", set()).add(fuel)
        elif kind.casefold() in {"vin", "vehicle identification number"} and _VIN.fullmatch(value):
            source_facts.setdefault("vin", set()).add(value.upper())
    for value in data:
        if value.casefold() in _HISTORY:
            source_facts.setdefault("accident_label", set()).add(value)
        if value.casefold() in _TITLE:
            source_facts.setdefault("title_label", set()).add(value)
        if value.upper().startswith("VIN") and (match := _VIN.fullmatch(value)):
            source_facts.setdefault("vin", set()).add(match[1].upper())
    return tuple(
        Claim(field=field, value=value, unit=None, refs=(ref,))
        for field, values in source_facts.items()
        for value in sorted(values)
    )


def enrich(doc: Document, row: Row) -> Row:
    raw = tuple(line for line in doc.markdown.splitlines() if line.strip())
    name = " ".join(_observed(row, field) for field in ("year", "make", "model"))
    starts = [i for i, line in enumerate(raw) if line == f"# {name}"]
    if len(starts) != 1:
        return row
    start = starts[0]
    hero = tuple(plain(line) for line in raw[start + 1 : start + 4])
    if len(hero) < 2 or not (miles := _ODOMETER.fullmatch(hero[0])):
        return row
    if not (ask := re.fullmatch(CASH, hero[1])):
        return row
    ref = row.refs[0].model_copy(update={"locator": f"{row.key}; displayed vehicle and price"})
    price = Decimal(ask[1].replace(",", ""))
    extra = [
        Claim(field="miles", value=int(miles[3].replace(",", "")), unit="mi", refs=(ref,)),
        Claim(field="ask_usd", value=price, unit="USD", refs=(ref,)),
        Claim(field="body", value=miles[2], unit=None, refs=(ref,)),
    ]
    if trim := trim_label(miles[1]):
        extra.append(Claim(field="trim", value=trim, unit=None, refs=(ref,)))
    if len(hero) == 3 and (prior := re.fullmatch(rf"was {CASH}", hero[2], re.I)):
        old = Decimal(prior[1].replace(",", ""))
        if old > price:
            extra.extend(
                (
                    Claim(field="prior_ask_usd", value=old, unit="USD", refs=(ref,)),
                    Claim(field="drop_usd", value=old - price, unit="USD", refs=(ref,)),
                )
            )
    # Later recommendation sections do not describe the selected SKU.
    details = []
    for line in raw[start + 1 :]:
        if re.match(r"^#{1,4} (?:Similar|Recommended|More cars|You may also)", line, re.I):
            break
        details.append(line)
    extra.extend(_facts(tuple(map(plain, details)), row))
    extra.extend(_history_vins("\n".join(details), row))
    replaced = {claim.field for claim in extra} - {"vin"}
    return row.model_copy(
        update={"claims": (*(c for c in row.claims if c.field not in replaced), *extra)}
    )
