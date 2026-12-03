"""Pure text rules for homes: street and unit keys, amounts and feature words."""

import re
from decimal import Decimal, InvalidOperation

# Postal suffix and direction spellings, so "Avenue East" and "Ave E" key the same street.
_WORDS = {
    "street": "st",
    "avenue": "ave",
    "av": "ave",
    "boulevard": "blvd",
    "drive": "dr",
    "road": "rd",
    "lane": "ln",
    "court": "ct",
    "place": "pl",
    "terrace": "ter",
    "parkway": "pkwy",
    "highway": "hwy",
    "circle": "cir",
    "square": "sq",
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
    "northeast": "ne",
    "northwest": "nw",
    "southeast": "se",
    "southwest": "sw",
}
# A unit marker inside a street line: "Unit 1002", "Apt 323", "# 632", "#864A", "Ste 107".
_UNIT = re.compile(
    r"\s+(?:(?:unit|apt|apartment|suite|ste|no\.?|bldg)\s*#?\s*|#\s*)"
    r"(?P<unit>[a-z0-9][a-z0-9-]*)\s*$",
    re.IGNORECASE,
)
_MONEY = re.compile(r"\$\s?([\d,]+(?:\.\d{1,2})?)\s*([kKmM])?")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# Feature labels name laundry as washer and dryer as often as laundry.
_LAUNDRY = re.compile(r"\bwashers?\s*(?:and|&|/)?\s*dryers?\b|\bw\s*/?\s*d\b")
_PARKING = re.compile(r"\bgarage\b")


def _words(text: str) -> list[str]:
    plain = re.sub(r"[^a-z0-9]+", " ", text.casefold())
    return [_WORDS.get(word, word) for word in plain.split()]


def split_unit(line: str) -> tuple[str, str | None]:
    """A street line without its unit, and the unit ("1002") when the line names one."""
    text = " ".join(line.split()).strip(" ,")
    match = _UNIT.search(text)
    if match is None:
        return text, None
    street = text[: match.start()].strip(" ,")
    # "27 S Example St #1 & 2" and "#1-337" (building sections) are not one unit.
    if not street or "&" in street:
        return text, None
    return street, match["unit"]


def street_key(street: str) -> str:
    return " ".join(_words(street))


def unit_key(unit: str | None) -> str | None:
    if unit is None:
        return None
    key = re.sub(r"[^a-z0-9]", "", unit.casefold()).lstrip("0")
    return key or None


def home_key(street: str, unit: str | None, zip_code: str | None) -> str:
    """One home: the street, the unit when known, and the ZIP when known.

    A building-level row (no unit) keys only with the same building and never with a unit.
    """
    parts = [street_key(street), unit_key(unit) or "-", zip_code or "-"]
    return "|".join(parts)


def money(text: str) -> Decimal | None:
    """The first dollar amount in a label ("$5,759+", "$1.2M"), or None."""
    match = _MONEY.search(text)
    if match is None:
        return None
    try:
        amount = Decimal(match[1].replace(",", ""))
    except InvalidOperation:
        return None
    scale = {"k": 1_000, "m": 1_000_000}.get((match[2] or "").casefold(), 1)
    return amount * scale


def numbers(text: str) -> list[Decimal]:
    return [Decimal(found.replace(",", "")) for found in _NUMBER.findall(text)]


def _feature_words(text: str) -> set[str]:
    plain = _LAUNDRY.sub(" laundry ", text.casefold())
    plain = _PARKING.sub(" garage parking ", plain)
    # "In-home washers and dryers" (Rent., 2026-11-26) says in-unit laundry too.
    plain = re.sub(r"\bin[\s-]+(?:unit|home|suite)\b", " inunit ", plain)
    words = set(re.sub(r"[^a-z0-9]+", " ", plain).split())
    return words - {"and", "the", "a", "an", "of", "with"}


def feature_match(wanted: str, labels: tuple[str, ...]) -> bool:
    """Whether one shown label carries every word of the wanted feature.

    "in-unit laundry" matches "Laundry in unit" and "Washer & Dryer In Unit", never
    "On-site laundry" or "Laundry facility": the unit word must be on the same label.
    """
    need = _feature_words(wanted)
    return bool(need) and any(need <= _feature_words(label) for label in labels)
