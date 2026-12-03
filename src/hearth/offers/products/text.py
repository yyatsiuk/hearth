"""Words and prices as shop pages write them."""

import re
import unicodedata
from decimal import Decimal, InvalidOperation

_DASHES = str.maketrans(dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"))
_MARKS = re.compile("[\u2122\u00ae\u00a9]")
# A decimal ("3.5mm", "4.4") is one word, so "AirPods Pro 3" never matches "3.5mm".
_WORD = re.compile(r"\d+(?:[.,]\d+)+[a-z]*|[a-z0-9]+")
_MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?")
_MAX_PRICE = Decimal(1_000_000)


# Units read one way: 27" / 27-inch / 27 in. / 27'' are "27 inch"; 6Qt / 6-quart are "6 quart".
# "7-in-1" keeps its "in": a digit follows it.
_INCH = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:\"|\u201d|\u2033|''|-?\s?inch(?:es)?\b|-?\s?in\b\.?(?!\s*-?\s*\d))"
)
# A TV's size class without its unit is its size: Walmart's "Samsung 65 Class S90H Series".
_CLASS = re.compile(r"\b(\d{2,3}) class\b")
_QUART = re.compile(r"(\d+(?:\.\d+)?)\s*-?\s*(?:quarts?|qts?)\b\.?")


def normalize(text: str) -> str:
    # Marks go first: NFKC spells "™" as "TM", which made Newegg's "Switch™ 2" "switchtm 2".
    text = unicodedata.normalize("NFKC", _MARKS.sub("", text)).translate(_DASHES)
    text = _QUART.sub(r"\1 quart", _INCH.sub(r"\1 inch", text.casefold()))
    return _CLASS.sub(r"\1 inch class", text)


def words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(normalize(text)))


def compact(text: str) -> str:
    """Letters and digits only: "WH-1000XM6" and "WH1000XM6" compare equal."""
    return "".join(re.findall(r"[a-z0-9]+", normalize(text)))


def phrase_span(haystack: tuple[str, ...], phrase: str) -> tuple[int, int] | None:
    """First and last index of a run of words that spells the phrase, ignoring dashes."""
    target = compact(phrase)
    if not target:
        return None
    for start in range(len(haystack)):
        joined = ""
        for end in range(start, min(start + 4, len(haystack))):
            joined += haystack[end]
            if joined == target:
                return start, end
            if not target.startswith(joined):
                break
    return None


def has_phrase(haystack: tuple[str, ...], phrase: str) -> int | None:
    span = phrase_span(haystack, phrase)
    return span[0] if span else None


def word_span(title: tuple[str, ...], token: str) -> tuple[int, int] | None:
    """Where one asked word stands in a title; "3" also stands as "3rd generation"."""
    if (found := phrase_span(title, token)) is not None:
        return found
    target = compact(token)
    if target.isdigit():
        # "AirPods Pro (3rd generation)" names the same model as "AirPods Pro 3".
        for i, word in enumerate(title):
            ordinal = word in {f"{target}{s}" for s in ("st", "nd", "rd", "th")}
            if ordinal and i + 1 < len(title) and title[i + 1].startswith("gen"):
                return i, i + 1
    return None


def word_gaps(text: str) -> tuple[str, ...]:
    """The raw text before each word `words` returns: where the title puts " - " or "("."""
    normalized, gaps, last = normalize(text), [], 0
    for match in _WORD.finditer(normalized):
        gaps.append(normalized[last : match.start()])
        last = match.end()
    return tuple(gaps)


def money(text: str) -> Decimal | None:
    """The first dollar amount in the text ("$1,299.99", "$348")."""
    match = _MONEY.search(text)
    if not match:
        return None
    return _amount(match[1].replace(",", ""), match[2] or "00")


def amounts(text: str) -> tuple[Decimal, ...]:
    found = (_amount(m[1].replace(",", ""), m[2] or "00") for m in _MONEY.finditer(text))
    return tuple(a for a in found if a is not None)


def _amount(whole: str, cents: str) -> Decimal | None:
    try:
        value = Decimal(f"{whole}.{cents}")
    except InvalidOperation:
        return None
    return value if 0 < value < _MAX_PRICE else None


def plain_amount(value: object) -> Decimal | None:
    """A price field from embedded JSON ("479.95", 479.95, 348)."""
    if type(value) not in (int, float, str) or len(str(value)) > 16:
        return None
    try:
        amount = Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return None
    return (
        amount.quantize(Decimal("0.01")) if amount.is_finite() and 0 < amount < _MAX_PRICE else None
    )


def split_price(pieces: tuple[str, ...]) -> Decimal | None:
    """A price drawn in separate pieces: "$" "348" ".00", or "$348" "00"."""
    head, *rest = pieces or ("",)
    if head == "$" and rest:
        head, rest = "$" + rest[0], rest[1:]
    match = re.fullmatch(r"\$(\d{1,3}(?:,\d{3})+|\d+)", head)
    if not match:
        return None
    cents = rest[0].removeprefix(".") if rest else ""
    return _amount(match[1].replace(",", ""), cents if re.fullmatch(r"\d{2}", cents) else "00")
