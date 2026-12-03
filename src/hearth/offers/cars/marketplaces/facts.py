"""Project allowlisted vehicle fields. Preserve the basis of distance and mileage."""

import re
from dataclasses import dataclass
from decimal import Decimal

from hearth.offers.cars.contracts import CarQuery, Claim, Ref
from hearth.offers.cars.marketplaces.cards import Card, Line, pieces
from hearth.offers.cars.marketplaces.trims import trim_label
from hearth.offers.cars.privacy import mentions_private_name, private_names
from hearth.offers.cars.vin import normalize_vin

_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,2}|[0-9]{1,9})"
_MILES = re.compile(
    rf"(?:(Mileage|Odometer)\s*:?\s*)?({_NUMBER})(\.\d{{1,2}})?([kK])?"
    rf"\s*(mi(?:les?)?)?\.?",
    re.I,
)
_PROSE_MILES = re.compile(
    rf"(?:\b(?:has|with|only|just|odometer reads|mileage:|odometer:)\s+({_NUMBER})\s+miles?\b|"
    rf"(?<![\d,.])({_NUMBER})\s+miles?\s+on (?:the )?odometer\b)",
    re.I,
)
_NON_ODOMETER = re.compile(
    r"\b(?:warranty|interval|service|warranties|range|coverage|away)\b", re.I
)
_DISTANCE = re.compile(
    rf"\(?({_NUMBER}(?:\.\d{{1,2}})?)\s+mi(?:les?)?\.?"
    rf"(?:\s+away)?(?:\s+from (?:ZIP\s+)?([0-9]{{5}}))?\)?",
    re.I,
)
_ZIP_ECHO = re.compile(
    r"(?:search ZIP|ZIP code|your ZIP|results near ZIP|shopping near ZIP)\s*:?\s*([0-9]{5})",
    re.I,
)
_STATE = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
)
_CITY = r"[A-Za-z]+(?:[ .'-][A-Za-z]+){0,5}\.?"
_LOCATION = re.compile(
    rf"(?:(?:dealer location|vehicle location|location)\s*:\s*|located in )?"
    rf"({_CITY}, (?:{'|'.join(_STATE.split())}))(?:\s+\(?{_NUMBER}.*)?",
    re.I,
)
_DELIVERY = re.compile(r"(?:delivery|shipping|ships|delivers|pickup|pick up)\b", re.I)
_VIN = re.compile(r"VIN\s*[:#]?\s*([A-HJ-NPR-Z0-9]{17})", re.I)
_STOCK_VIN = re.compile(
    r"Stock\s*(?:#|(?:Number|ID))?\s*:?\s*[A-Z0-9-]{1,30}\s+"
    r"VIN\s*[:#]?\s*([A-HJ-NPR-Z0-9]{17})",
    re.I,
)
_LABELS = {
    "deal_label": (
        r"(?:excellent|great|good|fair|high|overpriced|low|market|above market|below market) "
        r"(?:deal|price)|(?:no|unrated) deal rating|priced (?:below|above) market"
    ),
    "title_label": r"(?:clean|salvage|rebuilt|branded|clear|lemon|flood) title",
    "accident_label": r"(?:no|[0-9]{1,2}) accidents?(?: reported)?|accident free",
    # Printed by Autotrader's history list (2026-11-26); the wording, not a repair status.
    "recall_label": r"safety recalls?(?: reported)?",
    "fuel": r"(?:fuel(?: type)?\s*:\s*)?(?:gasoline|diesel|hybrid|electric|plug-in hybrid)",
    "drivetrain": r"(?:drive(?:train)?\s*:\s*)?(?:AWD|FWD|RWD|4WD|4x4|4x2)",
}
_OWNERS = re.compile(r"(?:owners?:?\s+([0-9]{1,2})|([0-9]{1,2})[- ]owners?|single owner)", re.I)


@dataclass(frozen=True, slots=True)
class Geography:
    location: str | None
    distance: Decimal | None
    origin: str | None


def text_parts(lines: tuple[Line, ...]) -> tuple[str, ...]:
    return tuple(p for line in lines for p in pieces(line))


def vins(text: tuple[str, ...]) -> set[str]:
    return {
        vin
        for value in text
        if (m := _VIN.fullmatch(value) or _STOCK_VIN.fullmatch(value))
        and (vin := normalize_vin(m[1]))
    }


def _one[T](values: set[T]) -> T | None:
    return next(iter(values)) if len(values) == 1 else None


def search_origin(prefix: tuple[Line, ...]) -> str | None:
    return _one({m[1] for value in text_parts(prefix) if (m := _ZIP_ECHO.fullmatch(value))})


def _distance_pieces(card: Card) -> tuple[str, ...]:
    delivery = any(_DELIVERY.match(piece) for piece in text_parts(card.details))
    result: list[str] = []
    for line in card.details:
        chunks = pieces(line)
        if any(_DELIVERY.match(piece) for piece in chunks):
            continue
        if not delivery or any(_LOCATION.fullmatch(piece) for piece in chunks):
            result.extend(chunks)
    return tuple(result)


def _distances(card: Card, source: str) -> set[tuple[Decimal, str | None]]:
    result: set[tuple[Decimal, str | None]] = set()
    for piece in _distance_pieces(card):
        # Some cards put the dealer's distance in parentheses after the city and state.
        location = _LOCATION.fullmatch(piece)
        value = piece[location.end(1) :].strip() if location else piece
        # After a place, AutoTempest can print the dealer's name after the distance
        # ("Terrell, TX (28 mi. from 75201) Platinum Chevrolet"); the name is not kept.
        match = (_DISTANCE.match if location else _DISTANCE.fullmatch)(value)
        if match and location:
            value = match[0]
        if match:
            # A standalone “55,000 mi” is the odometer, not geographical evidence.
            if not (match[2] or re.search(r"\baway\b", value, re.I)):
                continue
            # Aggregator partner cards must label a ZIP on the card itself.
            if source != "autotempest" or match[2]:
                result.add((Decimal(match[1].replace(",", "")), match[2]))
    return result


def geography(
    card: Card, source: str, page_origin: str | None, link_origin: str | None
) -> Geography:
    # Keep a delivery destination and any distance on its line out of the physical geography.
    text = tuple(piece for piece in text_parts(card.details) if not _DELIVERY.match(piece))
    names = private_names(line.text for line in card.details)
    city = _one(
        {
            m[1]
            for value in text
            if (m := _LOCATION.fullmatch(value)) and not mentions_private_name(m[1], names)
        }
    )
    # Autotrader prints the dealer's distance ("19 mi. away") without a city; it counts only
    # with the ZIP the card's own link names (measured on the 2026-11-26 Dallas F-150 results).
    if city is None and source != "autotrader":
        return Geography(None, None, None)
    if not (bound := _one(_distances(card, source))):
        return Geography(city, None, None)
    distance, explicit = bound
    origins = {origin for origin in (explicit, page_origin, link_origin) if origin}
    if city is None and not origins:
        return Geography(None, None, None)
    # A delivery destination and the city slug of an inventory page never establish distance.
    return Geography(city, distance, _one(origins))


def geography_claims(geo: Geography, card: Card, ref: Ref, q: CarQuery) -> tuple[Claim, ...]:
    result: list[Claim] = []
    if geo.location is not None:
        refs = (_field_ref(ref, "physical location"),)
        result += (
            Claim(field="location", value=geo.location, unit=None, refs=refs),
            Claim(
                field="country",
                value="US",
                unit=None,
                refs=refs,
                qualifier="US city/state as listed",
            ),
        )
    if geo.distance is None:
        return tuple(result)
    # Contradictory section and numeric distance cannot verify inclusion.
    if card.beyond_radius and q.radius_mi and geo.origin == q.zip and geo.distance <= q.radius_mi:
        return tuple(result)
    if geo.origin:
        qualifier = "Beyond Radius section" if card.beyond_radius else f"from ZIP {geo.origin}"
    else:
        qualifier = "displayed distance; origin ZIP unverified"
    refs = (_field_ref(ref, "displayed physical distance"),)
    result.append(
        Claim(field="distance_mi", value=geo.distance, unit="mi", refs=refs, qualifier=qualifier)
    )
    if geo.origin:
        result.append(Claim(field="origin_zip", value=geo.origin, unit=None, refs=refs))
    return tuple(result)


def _field_ref(ref: Ref, label: str) -> Ref:
    return ref.model_copy(update={"locator": f"{ref.locator}; {label}"})


def mileage(card: Card, ref: Ref, *, prose: bool) -> tuple[Claim, ...]:
    result: dict[tuple[int, str], Claim] = {}
    for value in text_parts(card.details):
        if not (match := _MILES.fullmatch(value)) or not (match[1] or match[5]):
            continue
        if match[3] and not match[4]:
            continue
        number = Decimal(match[2].replace(",", "") + (match[3] or ""))
        amount = int(number * 1000) if match[4] else int(number)
        qualifier = f"listing field; {match[0]} (rounded)" if match[4] else "listing field"
        result[(amount, qualifier)] = Claim(
            field="miles",
            value=amount,
            unit="mi",
            refs=(_field_ref(ref, "odometer field"),),
            qualifier=qualifier,
        )
    if prose:
        for line in card.prose:
            for sentence in re.split(r"(?<=[.!?])\s+", line.text):
                if (prose_miles := _prose_odometer(sentence)) is None:
                    continue
                result[(prose_miles, "dealer description")] = Claim(
                    field="miles",
                    value=prose_miles,
                    unit="mi",
                    refs=(_field_ref(ref, "dealer description odometer"),),
                    qualifier="dealer description",
                )
    return tuple(result.values())


def _prose_odometer(sentence: str) -> int | None:
    if _NON_ODOMETER.search(sentence):
        return None
    direct = _MILES.fullmatch(sentence.rstrip("."))
    if direct and (direct[1] or direct[5]) and not (direct[3] or direct[4]):
        return int(direct[2].replace(",", ""))
    if match := _PROSE_MILES.search(sentence):
        return int((match[1] or match[2]).replace(",", ""))
    return None


def badge_claims(text: tuple[str, ...], ref: Ref, ask_refs: tuple[Ref, ...]) -> tuple[Claim, ...]:
    result: dict[tuple[str, str | int], Claim] = {}
    for value in text:
        for field, pattern in _LABELS.items():
            if re.fullmatch(pattern, value, re.I):
                label = value.split(":", 1)[-1].strip()
                refs = (
                    (*ask_refs, _field_ref(ref, field))
                    if field == "deal_label"
                    else (_field_ref(ref, field),)
                )
                result[(field, label)] = Claim(field=field, value=label, unit=None, refs=refs)
        if match := _OWNERS.fullmatch(value):
            owners = int(match[1] or match[2] or "1")
            result[("owners", owners)] = Claim(
                field="owners",
                value=owners,
                unit="count",
                refs=(_field_ref(ref, "owner badge"),),
                qualifier=match[0],
            )
    return tuple(result.values())


def trim_from_card(card: Card, text: tuple[str, ...]) -> str | None:
    # Trim can appear as a separate badge immediately after the heading.
    badge = trim_label(text[0]) if text else None
    return badge or card.identity.trim


def condition_from_card(card: Card, text: tuple[str, ...], source: str) -> str | None:
    stated = {
        "used" if value.casefold().startswith("certified") else value.casefold()
        for value in text
        if value.casefold() in {"used", "new", "certified pre-owned"}
    }
    if card.identity.condition:
        stated.add(card.identity.condition)
    if stated:
        return _one(stated)
    # Dedicated used routes can establish condition; generic search filters cannot.
    return "used" if source in {"cargurus", "truecar"} else None


def seller_type(text: tuple[str, ...]) -> str:
    roles = {
        "dealer": "dealer",
        "retailer": "retailer",
        "private seller": "private",
        "private": "private",
    }
    for value in text:
        if value.casefold().startswith("seller type:"):
            return roles.get(value.split(":", 1)[1].strip().casefold(), "unknown")
    return "unknown"
