"""Identify visible vehicle sections before interpreting any amount or location."""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.dealers.addresses import MAKES, Address, model_slug, slug

LINK = re.compile(r"(?<!!)\[([^\]\n]*)\]\(([^\s()]+)\)")
_VEHICLE = re.compile(
    r"^(?:(used|new|certified pre-owned|pre-owned|certified used)\s+)?"
    r"((?:19|20)\d{2})\s+(" + "|".join(map(re.escape, MAKES)) + r")\s+(.+)$",
    re.I,
)
_ANY_VEHICLE = re.compile(r"^(?:(?:used|new|certified|pre-owned)\s+)*(?:19|20)\d{2}\s+\w", re.I)
_STOP = re.compile(
    r"^(?:(?:you (?:may|might) also like|(?:similar|related|recommended|other) "
    r"(?:vehicles|cars)|more (?:cars|vehicles)(?: like this)?|people also viewed|"
    r"disclaimers?|legal disclosures?|payment calculator|finance calculator|"
    r"terms and conditions|fine print|recommended for you|shop similar|also viewed)\b|"
    r"(?:for vehicles (?:sold )?in|florida (?:residents|vehicles)|in florida)\b)",
    re.I,
)
_PROMOTION = re.compile(r"^(?:advertisement|sponsored|finance specials|financing specials)$", re.I)
_UNAVAILABLE = re.compile(
    r"^(?:(?:this (?:car|vehicle) (?:is |has been )?)?(?:sold|reserved|"
    r"no longer available|unavailable)|purchase pending|sale pending)[.!]?$",
    re.I,
)
_SPEC_LABEL = re.compile(r"(?:VIN|Stock(?:\s*(?:#|no\.?|number|ID))?|Mileage|Odometer)[:|]?", re.I)
# The heading can end in a body style or a store tagline. Neither is the trim.
_SUFFIX = re.compile(
    r"\s+(?:for (?:sale|you)\b|at CarMax\b|[|·•]|Sedan\b|SUV\b|Coupe\b|Hatchback\b).*", re.I
)
# A controlled trim vocabulary prevents free-form promotional/seller prose escaping as identity.
_TRIM = re.compile(
    r"(?:[A-Z]{1,5}[0-9]?|[0-9]{1,3}[A-Z]{0,3}|\d\.\d[LTip]?|"
    r"Sport|Touring|Limited|Premium|Plus|Preferred|Platinum|Edition|Nightshade|"
    r"Hybrid|Prime|Electric|Performance|Long|Range|Base|Standard|Select|Luxury|"
    r"Executive|Reserve|Premier|Latitude|Altitude|Trailhawk|Adventure|Elevation|"
    r"Signature|Technology|Package|Automatic|Manual|Dynamic|Prestige|SuperCrew|"
    r"King|Ranch|Lariat|Wilderness|Onyx|Active|Turbo|Carbon|Grand|Design)"
)
_MULTI_MODEL = re.compile(
    r"(?:Model [3SXY]|Grand Cherokee(?: L)?|Grand Highlander|Corolla Cross|"
    r"Range Rover(?: Sport| Evoque| Velar)?|Land Cruiser|CX-[0-9]+|[0-9] Series|"
    r"F-[0-9]+ Lightning|Mustang Mach-E|Bronco Sport|Santa Fe|Grand Caravan|"
    r"Town & Country|Prologue|Silverado [123]500|Sierra [123]500)(?= |$)",
    re.I,
)


def plain(line: str) -> str:
    line = LINK.sub(r"\1", line).replace("**", "").replace("__", "").replace("~~", "")
    line = re.sub(r"^\s*(?:#{1,6}\s+|[-*+]\s+|\d+\.\s+)?", "", line)
    return " ".join(line.replace(r"\$", "$").split()).strip(" |")


@dataclass(frozen=True)
class Identity:
    year: int
    make: str
    model: str
    trim: str
    condition: str


@dataclass(frozen=True)
class Card:
    car: Identity
    heading: str
    lines: tuple[str, ...]


def _trim(text: str) -> bool:
    return bool(text and len(text) <= 45 and all(_TRIM.fullmatch(w) for w in text.split()))


def _identity(line: str, route: Address, q: CarQuery) -> Identity | None:
    if not (match := _VEHICLE.fullmatch(line)):
        return None
    condition, year, make, tail = match.groups()
    if (route.make and slug(make) != slug(route.make)) or (q.make and slug(make) != slug(q.make)):
        return None
    tail = _SUFFIX.sub("", tail).strip()
    if make.casefold() == "ford":
        tail = re.sub(r"^F([1-9][0-9]{2})(?= |$)", r"F-\1", tail, flags=re.I)
    hints = [text for text in (q.model, route.model) if text]
    model_match: re.Match[str] | None
    if compound := _MULTI_MODEL.match(tail):
        model_match = compound
    elif hints:
        # Match the whole model from the displayed heading (hyphenated URL words may be spaces).
        pattern = r"[ -]?".join(re.escape(word) for word in re.split("[ -]", hints[0]))
        model_match = re.match(pattern + r"(?= |$)", tail, re.I)
        if not model_match:
            # The route may carry the compact spelling while the heading includes punctuation.
            model_match = re.match(r"[a-z0-9]+(?:-[a-z0-9]+)*", tail, re.I)
    else:
        model_match = re.match(r"[A-Za-z0-9][A-Za-z0-9.-]{0,24}", tail)
    if not model_match:
        return None
    model, trim = model_match[0], tail[model_match.end() :].strip()
    if any(model_slug(model) != model_slug(hint) for hint in hints):
        return None
    if q.model and model.casefold() != q.model.casefold():
        model = q.model
    if trim and not _trim(trim):
        return None
    return Identity(int(year), make, model, trim, condition or "")


def _card(heading: str, lines: list[str], route: Address, q: CarQuery) -> Card | None:
    car = _identity(plain(heading), route, q)
    if not car or any(_UNAVAILABLE.fullmatch(line) for line in lines):
        return None
    if not car.trim and lines:
        # Some cards put "XLE • 104k miles" or "XLE Sedan 4D" directly below the YMM.
        fragment = re.split(r"\s*[•·|]\s*", lines[0], maxsplit=1)[0]
        trim = _SUFFIX.sub("", fragment).strip()
        if _trim(trim) and not _SPEC_LABEL.fullmatch(trim) and trim not in {"MSRP", "USD"}:
            car = replace(car, trim=trim)
    specs: list[str] = []
    for line in lines:
        # Hearth renders some definition lists as a label paragraph followed by a value.
        if specs and _SPEC_LABEL.fullmatch(specs[-1]):
            specs[-1] += " " + line
        else:
            specs.append(line)
    return Card(car, heading, tuple(specs))


def _detail_card(doc: Document, route: Address, q: CarQuery) -> Card | None:
    title = plain(doc.title or "")
    identity = _identity(title, route, q)
    content = doc.markdown.splitlines()
    # Lithia's snippet/price metadata precedes its actual product H1 in rendered Markdown.
    main = next(
        (
            i
            for i, raw in enumerate(content)
            if raw.startswith("# ") and _ANY_VEHICLE.match(plain(raw))
        ),
        None,
    )
    if _ANY_VEHICLE.match(title) and not identity and main is None:
        return None
    heading = title if identity else ""
    seen_heading = False
    lines: list[str] = []
    for line in content[main or 0 :]:
        s = plain(line)
        if _STOP.match(s) or _PROMOTION.fullmatch(s):
            break
        if _UNAVAILABLE.fullmatch(s):
            return None
        if _ANY_VEHICLE.match(s):
            observed = _identity(s, route, q)
            if seen_heading or not observed or (identity and not _same_vehicle(identity, observed)):
                break
            seen_heading = True
            if observed.trim or not identity or not identity.trim:
                heading = line
            # Ignore product metadata preceding the visible vehicle heading.
            lines.clear()
        elif s:
            lines.append(s)
    return _card(heading, lines, route, q) if heading else None


def _same_vehicle(a: Identity, b: Identity) -> bool:
    return (
        a.year == b.year
        and slug(a.make) == slug(b.make)
        and model_slug(a.model) == model_slug(b.model)
        and (not a.trim or not b.trim or slug(a.trim) == slug(b.trim))
    )


def cards(doc: Document, route: Address, q: CarQuery) -> Iterator[Card]:
    """A different vehicle, even one that cannot be parsed, ends the preceding card."""
    if route.role == "detail":
        if item := _detail_card(doc, route, q):
            yield item
        return
    heading = ""
    lines: list[str] = []
    for line in doc.markdown.splitlines():
        s = plain(line)
        if _STOP.match(s):
            break
        if _ANY_VEHICLE.match(s) or _PROMOTION.fullmatch(s):
            if heading and (item := _card(heading, lines, route, q)):
                yield item
            heading, lines = line, []
        elif s and heading:
            lines.append(s)
    if heading and (item := _card(heading, lines, route, q)):
        yield item
