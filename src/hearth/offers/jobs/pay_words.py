"""Pay a posting's own words state: a range, or one amount with its period.

A posting's description or page is read only for this. Words count as pay when the clause
around a dollar figure, or a short label on the line just above it, names pay (salary, pay,
compensation, wage, base, rate) and not a benefit (bonus, stipend, 401(k) match, budget); a
range of salary-sized figures without a period is yearly ("Local Pay Range $180,500-$203,025
USD", Databricks, 2026-11-26), a single figure needs its period ("$45 per hour"). Anything
else stays "pay not stated".
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from hearth.offers.jobs.contracts import Pay, Period
from hearth.offers.jobs.pay import range_text

_NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?([kK])?(?![\w,])"
# One dollar figure, or two joined as a range ("$150K to $190K", "$180,500-$203,025").
_FIGURES = re.compile(
    r"\$\s?" + _NUMBER + r"(?:\s*(?:-|\u2013|\u2014|to)\s*\$?\s?" + _NUMBER + r")?"
)
# A clause ends at a full stop that is not an initial ("U.S."), at ; ! ? | a bullet or a line end.
_CLAUSE = re.compile(r"(?:(?<![A-Z])\.|[;!?\u2022|])\s|\n")
# "The total cash range for this position in Seattle" (Expedia, 2026-11-26) names no other word.
_PAY = re.compile(r"\b(?:salary|salaries|pay|compensation|wages?|base|rate|cash)\b", re.I)
_BENEFIT = re.compile(
    r"bonus|stipend|allowance|reimburs|relocation|referral|401|budget|match|fund|credit|per diem",
    re.I,
)
# A ceiling is its own value, never the top of a base range: "potential to increase their pay
# up to $295,000.00, which is the top of the range" (Expedia), "ranges up to $71/hr" (a contract).
_CEILING_BEFORE = re.compile(r"\b(?:up to|as much as|maximum(?: of)?)\s*(?:USD\s*)?$", re.I)
_CEILING_WORDS = re.compile(r"top of the range|on.target earnings|\bOTE\b", re.I)
_PERIODS: tuple[tuple[re.Pattern[str], Period], ...] = (
    (re.compile(r"\b(?:hour|hourly|hr)\b", re.I), "hour"),
    (re.compile(r"\b(?:week|weekly)\b", re.I), "week"),
    (re.compile(r"\b(?:month|monthly)\b", re.I), "month"),
    (re.compile(r"\b(?:year|yearly|yr|annual|annually|annum)\b", re.I), "year"),
)
_CODES = re.compile(r"\b(USD|CAD|GBP|EUR|AUD)\b")
_FROM = re.compile(r"\b(?:starting at|starts at|from|minimum of)\s*$", re.I)
# Airbnb's pages put "Pay Range" on one line and "$212,000-$265,000 USD" on the next
# (2026-11-26), so a label of a few words just above figures that open a line counts.
_LABEL_WORDS = 6
_SALARY_SIZED = 20_000
_HIGHEST = 10_000_000


def _value(number: str | None, thousands: str | None) -> Decimal | None:
    if not number:
        return None
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        return None
    return value * 1000 if thousands else value


@dataclass(frozen=True)
class Statement:
    """One pay statement: its figures, the words of its sentence, and whether it is a ceiling."""

    pay: Pay
    sentence: str
    ceiling: bool


def _sentence(text: str, start: int, end: int) -> str:
    """The whole sentence around the figures, for the places it names."""
    head = text[max(0, start - 400) : start]
    cuts = list(_CLAUSE.finditer(head))
    tail = text[end : end + 200]
    stop = _CLAUSE.search(tail)
    return (
        head[cuts[-1].end() if cuts else 0 :]
        + text[start:end]
        + tail[: stop.start() if stop else None]
    )


def _clause(text: str, start: int, end: int) -> tuple[str, str]:
    """The words of the clause before the figures and after them."""
    before = text[max(0, start - 160) : start]
    cuts = list(_CLAUSE.finditer(before))
    before = before[cuts[-1].end() :] if cuts else before
    after = text[end : end + 60]
    stop = _CLAUSE.search(after)
    return before, after[: stop.start()] if stop else after


def _label(text: str, start: int) -> str:
    """The short line just above figures that open their own line, such as "Pay Range"."""
    head = text[:start]
    line_start = head.rfind("\n") + 1
    if head[line_start:].strip(" -*_#>"):
        return ""
    above = head[:line_start].rstrip().rsplit("\n", 1)[-1].strip(" *#:")
    short = 0 < len(above.split()) <= _LABEL_WORDS
    return above if short and not above.endswith((".", "!", "?")) else ""


def period_in(words: str) -> Period | None:
    """The pay period the words name, or None."""
    return next((period for pattern, period in _PERIODS if pattern.search(words)), None)


def _pay(match: re.Match[str], before: str, after: str, ceiling: bool = False) -> Pay | None:
    low, high = _value(match[1], match[2]), _value(match[3], match[4])
    if low is None or (high is not None and high < low) or (high or low) > _HIGHEST:
        return None
    period = period_in(f"{before} {after}")
    if high is None and period is None and not ceiling:
        return None  # one figure says nothing without its period
    if period is None:
        if low < _SALARY_SIZED:
            return None
        period = "year"
    code = _CODES.search(f"{before} {after}")
    currency = code[1] if code else "USD"
    if high is None and _FROM.search(before):
        text = f"from {range_text(low, None, period)}"
        return Pay(text=text, low=low, period=period, currency=currency, open_top=True)
    top = high if high is not None else low
    text = range_text(low, top, period) + ("" if currency == "USD" else f" {currency}")
    return Pay(text=text, low=low, high=top, period=period, currency=currency)


def _ceiling(match: re.Match[str], before: str, after: str) -> Pay | None:
    pay = _pay(match, before, after, ceiling=True)
    if pay is None or pay.high is None:
        return None
    text = f"up to {range_text(None, pay.high, pay.period)}"
    return Pay(text=text, high=pay.high, period=pay.period, currency=pay.currency, ceiling=text)


def _statement(text: str, match: re.Match[str]) -> Statement | None:
    before, after = _clause(text, match.start(), match.end())
    before = before if before.strip() else _label(text, match.start())
    # A range whose own period follows it ("$38-$70/hr") is pay without a pay word.
    bare = match[3] is not None and period_in(after[:12]) is not None
    if not (_PAY.search(before) or _PAY.search(after) or bare):
        return None
    if _BENEFIT.search(before) or _BENEFIT.search(after[:20]):
        return None
    sentence = _sentence(text, match.start(), match.end())
    ceiling = bool(_CEILING_BEFORE.search(before)) or bool(_CEILING_WORDS.search(after))
    pay = _ceiling(match, before, after) if ceiling else _pay(match, before, after)
    return Statement(pay, sentence, ceiling) if pay is not None else None


def statements(text: str) -> tuple[Statement, ...]:
    """Every pay statement the words make, ranges and ceilings, in order."""
    return tuple(s for m in _FIGURES.finditer(text) if (s := _statement(text, m)) is not None)


def stated_pay(text: str) -> Pay | None:
    """The first base pay the words state, else the first ceiling, or None."""
    found = statements(text)
    return next((s.pay for s in found if not s.ceiling), None) or next(
        (s.pay for s in found if s.ceiling), None
    )
