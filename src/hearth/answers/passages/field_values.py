"""Values that answer a field without the question's word for it: "$3,739" is a price."""

import re

from hearth.text.match_text import compatible

# A record states a price or a distance as the value itself ("$22,326", "46,691 mi."),
# without the word the question used for it (cars.com results, 2026-11-25). Listing
# cards state beds, baths, area and a street address the same way (zumper.com,
# 2026-11-26).
_BEDS = r"(?:beds?|bd|br|bedrooms?)"
_BATHS = r"(?:baths?|ba|bathrooms?)"
_STATED = (
    (
        re.compile(r"[$€£¥]\s?\d"),
        frozenset({"price", "prices", "priced", "cost", "costs", "rent", "rents"}),
    ),
    (re.compile(r"\d\s?(?:mi\b|miles\b)", re.I), frozenset({"miles", "mileage"})),
    (re.compile(r"\d\s?(?:km\b|kilomet)", re.I), frozenset({"km", "kilometers", "mileage"})),
    (
        re.compile(rf"(?:\d|\bstudio)\s*(?:[-\u2013]\s*\d+\s*)?{_BEDS}\b|\bstudio\b", re.I),
        frozenset({"bed", "beds", "bedroom", "bedrooms", "br", "bd"}),
    ),
    (
        re.compile(rf"\d\s*(?:[-\u2013]\s*\d+\s*)?{_BATHS}\b", re.I),
        frozenset({"bath", "baths", "bathroom", "bathrooms", "ba"}),
    ),
    (
        re.compile(r"\d[\d,]*\s*(?:sq\.?\s?ft|sqft|square\s+f(?:ee|oo)t|ft²)", re.I),
        frozenset({"sqft", "sq", "ft", "square", "feet", "footage", "area", "size"}),
    ),
    (
        re.compile(
            r"\b\d{1,6}[A-Za-z]?\s+(?:[A-Z0-9][\w'.-]*\s+){1,4}"
            r"(?:St|Ave|Blvd|Rd|Dr|Way|Ln|Ct|Pl|Ter|Pkwy|Hwy|Street|Avenue|Road|Drive|Lane|"
            r"Boulevard|Court|Place)\b"
        ),
        frozenset({"address", "addresses", "street", "location"}),
    ),
)
# "2 bedroom", "3 beds", "1 bath": a number in the question that names a field's value.
_ASKED = re.compile(rf"\b(\d{{1,2}})[\s-]*({_BEDS}|{_BATHS})\b", re.I)
_RANGE = r"(?:(\d{1,2}|studio)\s*[-\u2013]\s*)?(\d{1,2}|studio)\s*"


def stated(text: str) -> frozenset[str]:
    """Question words answered by the values a text states."""
    text = compatible(text)
    return frozenset().union(*(words for pattern, words in _STATED if pattern.search(text)))


def _count(value: str) -> int:
    return 0 if value.lower() == "studio" else int(value)


def asked_values(query: str) -> dict[str, int]:
    """The field values a question names, keyed by a label such as "2 bedroom"."""
    return {f"{m[1]} {m[2].lower()}": int(m[1]) for m in _ASKED.finditer(query)}


def satisfied(text: str, label: str, value: int) -> bool:
    """Does a card state the asked value, or a range ("Studio-2 beds") that includes it?"""
    field = _BEDS if re.fullmatch(rf"\d+ {_BEDS}", label, re.I) else _BATHS
    for match in re.finditer(rf"{_RANGE}{field}\b", compatible(text), re.I):
        low = _count(match[1] or match[2])
        if low <= value <= _count(match[2]):
            return True
    return False
