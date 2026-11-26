"""The words of an account widget: whole short lines, never a fragment of a sentence.

A greeting ("Hello, Jordan"), a delivery line ("Deliver to Jordan - Springfield 00000"), a
signed-in line, a card's last four digits, a member number. Each rule must match the whole
line, and a place is only capitalised words and postal codes, so a sentence such as
"we deliver to customers in 00000" never matches.
"""

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

# A widget line is short: Amazon's buy-box delivery line is about 40 characters.
LINE_LIMIT = 100


class Kind(Enum):
    IDENTITY = "identity"  # dropped
    DELIVERY = "delivery"  # the place becomes the marker; the words before it stay


@dataclass(frozen=True)
class Match:
    kind: Kind
    lead: str = ""


_CAP = r"[A-ZÀ-ÖØ-Þ][\w'\u2019.-]*"
_NAME = rf"{_CAP}(?:\s+{_CAP}){{0,2}}"
# Words a shop puts after "Hello," for a visitor who is not signed in.
_NOT_NAMES = frozenset(
    [
        "sign",
        "guest",
        "there",
        "everyone",
        "all",
        "friend",
        "friends",
        "shopper",
        "customer",
        "welcome",
        "back",
        "visitor",
    ]
)
_TAIL = r"(?:\s+(?:Account(?:\s*(?:&|and)\s*Lists)?|My Account|Lists|Sign\s?[Oo]ut))?"
_GREETING = re.compile(
    rf"(?:Hello|Hi|Hey|Welcome back|Welcome)"
    rf"(?:,\s*(?P<a>{_NAME})\s*[!.]?|\s+(?P<b>{_NAME})\s*!){_TAIL}"
)
_IDENTITY = (
    re.compile(r"(?i:signed|logged) in as\s*:?\s+\S.*"),
    re.compile(
        rf"{_CAP}(?:\s+{_CAP})?['\u2019]s\s+"
        r"(?:Account|Amazon(?:\.[a-z.]+)?|Lists?|Profile|Orders?|Rewards|Membership|Wallet)"
    ),
    re.compile(rf"Not\s+{_NAME}\s*\?(?:\s*Sign\s?[Oo]ut\.?)?"),
    re.compile(
        r"(?:.{0,30}\s)?(?:Visa|Master[Cc]ard|Amex|American Express|Discover|Debit card"
        r"|Credit card|[Cc]ard)\b.{0,15}?(?:ending (?:in|with)|ends in|[•*·xX]{2,}|…)"
        r"\s*:?\s*\d{4}\b.{0,20}"
    ),
    re.compile(
        r"(?:.{0,30}\s)?(?:member(?:ship)?|loyalty|rewards?|club)\b\D{0,25}?"
        r"(?:#|no\.?|number|id)\s*:?\s*\d[\d\s-]{4,}\d",
        re.I,
    ),
    re.compile(r"(?:My|Your)\s+(?:Store|store|Club|Warehouse|Pharmacy)\s*:?\s+\S.*"),
)
# Starts only at a word edge and is bounded, so a long label cannot make it slow.
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+")
_DELIVERY = re.compile(
    r"(?P<lead>(?:Deliver(?:ing)?|Delivery|Ship(?:ping)?|Liefern|Lieferung|Livr(?:er|aison))"
    r"\s+(?:to|an|à)\s*:?)\s+(?P<place>.+)",
    re.I,
)
# The control a location widget prints after the place: "Springfield 00000 Update location".
_CONTROL = re.compile(
    r"\s*[-\u2013|·•]?\s*(?:update|change|edit)(?:\s+(?:location|address|zip))?$", re.I
)
# "Shipping, arrives tomorrow to Springfield, 00000": a promise that ends in the address.
_PROMISE = re.compile(r"\b(?:arriv\w*|get it|deliver\w*|ship\w*)\b", re.I)
_DATE = re.compile(
    r"\b(?:today|tonight|tomorrow|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?"
    r"|jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec|\d{1,2}\s?(?:am|pm))\b",
    re.I,
)
_POSTAL = re.compile(r"\d{5}(?:-\d{4})?|[A-Z]\d[A-Z]|\d[A-Z]\d|[A-Z]{1,2}\d[A-Z\d]?|\d[A-Z]{2}")
_PLACE_WORD = re.compile(_CAP)
_EDGES = ",.;:•·|-\u2013\u2014"
# An attribute that states a delivery place: Target's "Ship to location: 00000".
_PLACED = re.compile(r"\b(?:ship\w*|deliver\w*|zip|postal|location)\b.*\b\d{5}(?:-\d{4})?\b", re.I)


def clean(text: str) -> str:
    # Shops pad ZIPs with zero-width joiners; split() also takes no-break spaces apart.
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Cf").split())


def _place(text: str, options: frozenset[str], *, postal: bool) -> bool:
    tokens = [t.strip(_EDGES) for t in text.split()]
    words = [t for t in tokens if t]
    if not words or len(words) > 8 or words[0].lower() in options:
        return False
    coded = False
    for word in words:
        if _POSTAL.fullmatch(word):
            coded = True
        elif not _PLACE_WORD.fullmatch(word):
            return False
    return coded or not postal


def _greeting(text: str) -> bool:
    match = _GREETING.fullmatch(text)
    name: str = (match["a"] or match["b"]) if match else ""
    return bool(name) and name.split(maxsplit=1)[0].lower() not in _NOT_NAMES


def _promise(text: str, options: frozenset[str]) -> Match | None:
    lead, sep, place = text.rpartition(" to ")
    if sep and _PROMISE.search(lead) and _DATE.search(lead) and _place(place, options, postal=True):
        return Match(Kind.DELIVERY, lead + " to")
    return None


def classify(text: str, options: frozenset[str], *, account_region: bool) -> Match | None:
    """The rule a whole widget line matches; e-mail only inside a header or account region."""
    if not text or len(text) > LINE_LIMIT:
        return None
    match = _DELIVERY.fullmatch(text)
    if match and _place(_CONTROL.sub("", match["place"]), options, postal=False):
        return Match(Kind.DELIVERY, match["lead"])
    if (
        _greeting(text)
        or any(rule.fullmatch(text) for rule in _IDENTITY)
        or (account_region and EMAIL.search(text))
    ):
        return Match(Kind.IDENTITY)
    return _promise(text, options)


def identifying_attribute(value: str, options: frozenset[str]) -> bool:
    """An aria-label, title or alt that names the account holder or the saved place."""
    text = clean(value)
    return bool(
        EMAIL.search(text) or _PLACED.search(text) or classify(text, options, account_region=True)
    )
