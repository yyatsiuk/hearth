"""Pay a posting's own words state: a range, or one amount with its period.

A posting's description or page is read only for this. Words count as pay when the clause
around a dollar figure names pay (salary, pay, compensation, wage, base, rate) and not a
benefit (bonus, stipend, 401(k) match, budget); a range of salary-sized figures without a
period is yearly ("Local Pay Range $180,500-$203,025 USD", Databricks, 2026-11-26), a single
figure needs its period ("$45 per hour"). Anything else stays "pay not stated".
"""

import re
from decimal import Decimal, InvalidOperation

from hearth.jobs.contracts import Pay, Period
from hearth.jobs.pay import range_text

_NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?([kK])?(?![\w,])"
# One dollar figure, or two joined as a range ("$150K to $190K", "$180,500-$203,025").
_FIGURES = re.compile(
    r"\$\s?" + _NUMBER + r"(?:\s*(?:-|\u2013|\u2014|to)\s*\$?\s?" + _NUMBER + r")?"
)
# A clause ends at a full stop that is not an initial ("U.S."), at ; ! ? | a bullet or a line end.
_CLAUSE = re.compile(r"(?:(?<![A-Z])\.|[;!?\u2022|])\s|\n")
_PAY = re.compile(r"\b(?:salary|salaries|pay|compensation|wages?|base|rate)\b", re.I)
_BENEFIT = re.compile(
    r"bonus|stipend|allowance|reimburs|relocation|referral|401|budget|match|fund|credit", re.I
)
_PERIODS: tuple[tuple[re.Pattern[str], Period], ...] = (
    (re.compile(r"\b(?:hour|hourly|hr)\b", re.I), "hour"),
    (re.compile(r"\b(?:week|weekly)\b", re.I), "week"),
    (re.compile(r"\b(?:month|monthly)\b", re.I), "month"),
    (re.compile(r"\b(?:year|yearly|yr|annual|annually|annum)\b", re.I), "year"),
)
_CODES = re.compile(r"\b(USD|CAD|GBP|EUR|AUD)\b")
_FROM = re.compile(r"\b(?:starting at|starts at|from|minimum of)\s*$", re.I)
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


def _clause(text: str, start: int, end: int) -> tuple[str, str]:
    """The words of the clause before the figures and after them."""
    before = text[max(0, start - 160) : start]
    cuts = list(_CLAUSE.finditer(before))
    before = before[cuts[-1].end() :] if cuts else before
    after = text[end : end + 60]
    stop = _CLAUSE.search(after)
    return before, after[: stop.start()] if stop else after


def period_in(words: str) -> Period | None:
    """The pay period the words name, or None."""
    return next((period for pattern, period in _PERIODS if pattern.search(words)), None)


def _pay(match: re.Match[str], before: str, after: str) -> Pay | None:
    low, high = _value(match[1], match[2]), _value(match[3], match[4])
    if low is None or (high is not None and high < low) or (high or low) > _HIGHEST:
        return None
    period = period_in(f"{before} {after}")
    if high is None and period is None:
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


def stated_pay(text: str) -> Pay | None:
    """The first pay the words state, or None."""
    for match in _FIGURES.finditer(text):
        before, after = _clause(text, match.start(), match.end())
        if not _PAY.search(before) and not _PAY.search(after):
            continue
        if _BENEFIT.search(before) or _BENEFIT.search(after[:20]):
            continue
        if (pay := _pay(match, before, after)) is not None:
            return pay
    return None
