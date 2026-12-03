"""Pay as a posting states it, and its yearly figures for the floor, the sort and the summary.

A posting's pay is shown exactly as posted. Hourly pay is compared at 2,080 hours a year
(40 hours, 52 weeks), monthly at 12, weekly at 52 and daily at 260 working days.
"""

import re
from decimal import Decimal, InvalidOperation

from hearth.offers.jobs.contracts import Pay, Period

YEARLY: dict[Period, int] = {"year": 1, "month": 12, "week": 52, "day": 260, "hour": 2080}
_NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kK])?\b"
_AMOUNT = re.compile(r"(?P<symbol>[$£€])?\s*" + _NUMBER)
_RANGE = re.compile(r"\s*(?:-|\u2013|\u2014|to)\s*$")
_PERIODS: tuple[tuple[re.Pattern[str], Period], ...] = (
    (re.compile(r"\b(?:hour|hr|hourly)\b", re.I), "hour"),
    (re.compile(r"\b(?:month|mo|monthly)\b", re.I), "month"),
    (re.compile(r"\b(?:week|wk|weekly)\b", re.I), "week"),
    (re.compile(r"\b(?:day|daily)\b", re.I), "day"),
    (re.compile(r"\b(?:year|yr|annum|annual|annually|yearly)\b", re.I), "year"),
)
_FROM = re.compile(r"^\s*(?:starting at|from|min(?:imum)?)\b", re.I)
_UP_TO = re.compile(r"^\s*(?:up to|max(?:imum)?)\b", re.I)
_CURRENCY = {"$": "USD", "£": "GBP", "€": "EUR"}
_CODES = re.compile(r"\b(USD|GBP|EUR|CAD|AUD|INR|JPY)\b")


def _value(number: str, thousands: str | None) -> Decimal | None:
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        return None
    return value * 1000 if thousands else value


def _period(text: str, amount: Decimal) -> Period | None:
    for pattern, period in _PERIODS:
        if pattern.search(text):
            return period
    # Unlabelled amounts: a salary-sized figure is yearly; a small one cannot be told apart.
    return "year" if amount >= 20_000 else None


def _amounts(text: str) -> list[tuple[Decimal, str | None, int, int]]:
    found = []
    for match in _AMOUNT.finditer(text):
        value = _value(match[2], match[3])
        if value is not None:
            found.append((value, match["symbol"] or (match[3] and "k"), match.start(), match.end()))
    return found


def parse_pay(text: str) -> Pay | None:
    """The pay a short statement gives ("$180,000 - $240,000 a year"), or None."""
    amounts = [a for a in _amounts(text) if a[1]] or [a for a in _amounts(text) if a[0] >= 20_000]
    if not amounts:
        return None
    first = amounts[0]
    second = None
    if len(amounts) > 1 and _RANGE.fullmatch(text[first[3] : amounts[1][2]] or " "):
        second = amounts[1]
    period = _period(text, first[0])
    if period is None:
        return None
    symbol = first[1] if first[1] in _CURRENCY else "$"
    code = _CODES.search(text)
    currency = code[1] if code else _CURRENCY[symbol]
    if second is not None:
        return Pay(text=text, low=first[0], high=second[0], period=period, currency=currency)
    if _UP_TO.search(text):
        return Pay(text=text, high=first[0], period=period, currency=currency)
    if _FROM.search(text):
        return Pay(text=text, low=first[0], period=period, currency=currency, open_top=True)
    return Pay(text=text, low=first[0], high=first[0], period=period, currency=currency)


def amount(value: object) -> Decimal | None:
    """A positive number from a source's data, whole when it is whole ("150000.0")."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    number = Decimal(str(value))
    return number.quantize(Decimal(1)) if number == number.to_integral_value() else number


def numbers(
    low: Decimal | None, high: Decimal | None, period: Period, text: str, currency: str = "USD"
) -> Pay | None:
    """Pay from a source's own numbers; `text` is how the source shows them."""
    if low is None and high is None:
        return None
    return Pay(text=text, low=low, high=high, period=period, currency=currency)


def _yearly(pay: Pay, value: Decimal | None) -> Decimal | None:
    if value is None or pay.currency != "USD":
        return None
    return value * YEARLY[pay.period]


def top(pay: Pay | None) -> Decimal | None:
    """The yearly top of the stated range: what the floor and the pay sort compare."""
    if pay is None:
        return None
    return _yearly(pay, pay.high if pay.high is not None else pay.low)


def midpoint(pay: Pay | None) -> Decimal | None:
    """The yearly midpoint of a stated range, or the single stated figure."""
    if pay is None or pay.low is None or pay.high is None:
        return None
    low, high = _yearly(pay, pay.low), _yearly(pay, pay.high)
    return None if low is None or high is None else (low + high) / 2


def meets(pay: Pay | None, floor: Decimal) -> bool | None:
    """Whether the stated pay reaches the yearly floor; None when the posting cannot tell."""
    if pay is None or pay.currency != "USD":
        return None
    if pay.open_top:
        low = _yearly(pay, pay.low)
        return True if low is not None and low >= floor else None
    value = top(pay)
    return None if value is None else value >= floor


def starts_below(pay: Pay | None, floor: Decimal) -> Decimal | None:
    """The yearly low end when the range's top meets the floor and its low end does not."""
    if pay is None or pay.open_top or pay.low is None or meets(pay, floor) is not True:
        return None
    low = _yearly(pay, pay.low)
    return low if low is not None and low < floor else None


def yearly_text(value: Decimal) -> str:
    return f"${value.quantize(Decimal(1)):,}"


def _money(value: Decimal) -> str:
    whole = value == value.to_integral_value()
    return f"${value.quantize(Decimal(1)):,}" if whole else f"${value:,.2f}"


def range_text(low: Decimal | None, high: Decimal | None, period: Period) -> str:
    """A range from a source's numbers, written the way job sites write pay."""
    words = {"year": "a year", "month": "a month", "hour": "an hour"}.get(period, f"a {period}")
    if low is not None and high is not None and low != high:
        return f"{_money(low)} - {_money(high)} {words}"
    value = low if low is not None else high
    return f"{_money(value)} {words}" if value is not None else words
