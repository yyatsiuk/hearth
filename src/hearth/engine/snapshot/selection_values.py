"""Keep only short, public-facing labels and values from page controls."""

import re
from collections.abc import Mapping

_DATES = {"date", "datetime-local", "month", "week", "time"}
_TRAVEL_TEXT = re.compile(
    r"(?:from|to|origin|destination|city|airport|location|(?:departure|arrival) (?:city|airport)|"
    r"(?:check[ -]?(?:in|out)|start|end|departure|arrival|return)(?: date)?|dates?|date range)",
    re.I,
)
_PRIVATE = re.compile(
    r"\b(?:search|newsletter|subscribe|login|sign[ -]?(?:in|up)|password|credential|"
    r"csrf|xsrf|captcha|token|session|secret|passcode|otp|email|username|one time code|"
    r"(?:verification|access|security|promo(?:tion)?) code|api key)\b",
    re.I,
)
_TOKEN = re.compile(
    r"\b(?:[\da-f]{16,}|[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}|"
    r"[\w+/=-]{24,})\b|://|@|[?&][\w-]+=|\bBearer\s",
    re.I,
)
_DATE_PART = r"(?:[0-9]{4}-[0-9]{2}(?:-[0-9]{2})?|[0-9]{1,2}/[0-9]{1,2}/[0-9]{2,4})"
_DATE_RANGE = re.compile(rf"{_DATE_PART}(?:\s*(?:-|\u2013|to)\s*{_DATE_PART})?", re.I)
_CAMEL_CASE = re.compile(r"(?<=[a-z])(?=[A-Z])")


def private_field(value: str) -> bool:
    words = _CAMEL_CASE.sub(" ", value).replace("_", " ").replace("-", " ")
    return bool(_PRIVATE.search(words))


def short_text(value: str) -> str:
    text = " ".join(value.split())
    if len(text) > 56 or len(text.split()) > 8 or not text.isprintable() or _TOKEN.search(text):
        return ""
    return text


def input_kind(attrs: Mapping[str, str]) -> str:
    if attrs.get("role") == "searchbox" or any(
        private_field(attrs.get(key, "")) for key in ("id", "name", "autocomplete", "aria-label")
    ):
        return ""
    kind = attrs.get("type", "text").lower()
    return kind if kind in _DATES or kind == "text" else ""


def input_value(value: str, kind: str) -> str:
    value = short_text(value)
    if kind == "text" and not (
        any(char.isalpha() for char in value) or _DATE_RANGE.fullmatch(value)
    ):
        return ""
    if kind in _DATES and not re.fullmatch(r"[0-9W:T.+-]+", value):
        return ""
    return value


def scoped_input(label: str, kind: str) -> bool:
    # Free text can be a query or a draft. Keep it only when its label names a
    # route or date on a results page; typed dates already carry their purpose.
    return kind in _DATES or (kind == "text" and bool(_TRAVEL_TEXT.fullmatch(label)))
