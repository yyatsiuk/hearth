"""The publisher records that answer a plainly financial question.

A US-listed company's quote or valuation figures, its next earnings date, the earnings
calendar of a named day or week, and its insider transactions each have one record
(`engine/adapters/finance_urls.py`). Symbols come only from the question's own words, or
from a published symbol record the caller passes in; a symbol is never guessed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

_NASDAQ = "https://www.nasdaq.com/market-activity/"
_OWN_DISP = "https://www.sec.gov/cgi-bin/own-disp?action=getissuer&CIK="
_SYMBOL = r"[A-Z]{1,5}(?:\.[A-Z]{1,2})?"
_EXPLICIT = re.compile(
    r"\$(" + _SYMBOL + r")\b"
    r"|\b(?:NASDAQ|NYSE(?:\s?ARCA|\sAmerican)?|AMEX|CBOE)\s*:\s*(" + _SYMBOL + r")\b"
    r"|\b(?:ticker|symbol)\s*:?\s*(" + _SYMBOL + r")\b",
    re.I,
)
# A bare capitalised token is the asker's own symbol unless it is a common abbreviation.
_BARE = re.compile(r"(?<![\w$&/.])([A-Z]{2,5}(?:\.[A-Z]{1,2})?)(?:['\u2019]s)?(?![\w&/])")
_NOT_SYMBOLS = frozenset(
    [
        "AI",
        "AM",
        "AMEX",
        "API",
        "ATH",
        "CAGR",
        "CBOE",
        "CEO",
        "CFO",
        "CIK",
        "CO",
        "COO",
        "CORP",
        "CPI",
        "CTO",
        "DC",
        "DCF",
        "DD",
        "DJIA",
        "DOW",
        "EBITDA",
        "EOD",
        "EPS",
        "ESG",
        "EST",
        "ET",
        "ETF",
        "ETFS",
        "EU",
        "EV",
        "FAQ",
        "FCF",
        "FDA",
        "FED",
        "FOMC",
        "FY",
        "GAAP",
        "GDP",
        "GPU",
        "HQ",
        "INC",
        "IPO",
        "IR",
        "IRS",
        "LLC",
        "LTD",
        "NAV",
        "NYSE",
        "NASDAQ",
        "OTC",
        "PE",
        "PLC",
        "PM",
        "PT",
        "QOQ",
        "REIT",
        "ROA",
        "ROE",
        "ROI",
        "SEC",
        "SPX",
        "TTM",
        "UK",
        "URL",
        # Agencies and medical abbreviations beside "quote" as a verb: "Does the FDA label
        # ... warn ...? Quote the label's words" named FDA's quote record (2026-11-26, H5).
        "CDC",
        "CMS",
        "NIH",
        "NSAID",
        "NSAIDS",
        "MDD",
        "RCT",
        "RCTS",
        # Currency codes beside "quote" (fresh-facts W3, "the time of each quote").
        "EUR",
        "JPY",
        "GBP",
        "CHF",
        "CNY",
        "CAD",
        "AUD",
        "NZD",
        "HKD",
        "SGD",
        "INR",
        "MXN",
        "KRW",
        "BRL",
        "US",
        "USA",
        "USD",
        "UTC",
        "VIX",
        "YOY",
        "YTD",
        "WHAT",
        "WHO",
        "WHEN",
        "HOW",
        "WHY",
        "THE",
        "AND",
        "FOR",
        "ARE",
        "IS",
        "IT",
        "OK",
    ]
)
_QUOTE = re.compile(
    r"\b(?:price|quote|stock|market cap(?:itali[sz]ation)?|p/?e\b|price[- ]to[- ]earnings"
    r"|valuation|dividends?|yield|eps|earnings per share|52[- ]week|trading at|volume)",
    re.I,
)
# A share price, not just a price: with only bare capitalised tokens for symbols, "price"
# alone is a fuel, product or index price ("PCE price index", "LG ... TV (ASIN ...)" in
# evals/real-tasks), so the quote record needs one of these or a symbol marked as one.
_STOCK = re.compile(
    r"\b(?:stock|shares?|market cap(?:itali[sz]ation)?|p/?e\b|price[- ]to[- ]earnings"
    r"|valuation|dividends?|eps|earnings per share|52[- ]week|trading at|quote)",
    re.I,
)
_EARNINGS = re.compile(
    r"\bearnings\b|\breport(?:s|ing)? (?:its |their )?(?:quarterly )?results", re.I
)
_TIMING = re.compile(r"\b(?:when|dates?|next|upcoming|schedul\w*|reports?|reporting)\b", re.I)
# What was said on a call is in its transcript, not in a calendar or a quote: four hard-task
# questions (evals/hard-tasks, "q2-capex", "latest-ms-lease") named a calendar or "URL".
_CALL = re.compile(
    r"\bearnings calls?\b.*\b(?:transcript|management|said|say|says|mentioned)\b"
    r"|\btranscript\b.*\bearnings calls?\b",
    re.I,
)
_INSIDER = re.compile(
    r"\binsiders?\b|\bform 4\b|\bsection 16\b|\b(?:executives?|directors?|officers?) "
    r"(?:sold|bought|selling|buying|sales|purchases)\b",
    re.I,
)
_CIK = re.compile(r"\bCIK\s*:?\s*(\d{1,10})\b", re.I)
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}
# Whole month names or their abbreviations only: "summary 5" is not March 5.
_MONTH = (
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
)
_DATES = (
    re.compile(r"\b(?P<y>20\d\d)-(?P<m>\d\d)-(?P<d>\d\d)\b"),
    re.compile(
        _MONTH.replace("(", "(?P<b>", 1) + r"\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b"
        r"(?:,?\s+(?P<y>20\d\d))?",
        re.I,
    ),
    re.compile(
        r"\b(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+"
        + _MONTH.replace("(", "(?P<b>", 1)
        + r"(?:,?\s+(?P<y>20\d\d))?",
        re.I,
    ),
)


def _eastern_today() -> date:
    # Nasdaq's calendar day is New York's.
    return datetime.now(ZoneInfo("America/New_York")).date()


def _company(name: str) -> str:
    name = re.sub(r"['\u2019]s\b", "", name.strip().casefold())
    return re.sub(r"(?:,?\s+(?:incorporated|inc|corp(?:oration)?|ltd|plc|co)\.?)$", "", name)


def symbol_names(directory: bytes) -> dict[str, str]:
    """Company name to ticker from the SEC's `company_tickers.json`, unambiguous names only."""
    tickers: dict[str, set[str]] = {}
    for row in json.loads(directory).values():
        tickers.setdefault(_company(str(row["title"])), set()).add(str(row["ticker"]).upper())
    return {name: next(iter(t)) for name, t in tickers.items() if len(t) == 1 and len(name) > 2}


def _symbols(question: str, names: Mapping[str, str]) -> list[str]:
    found: list[tuple[int, str]] = []
    for match in _EXPLICIT.finditer(question):
        found.append((match.start(), next(g for g in match.groups() if g).upper()))
    words = re.findall(r"[A-Za-z]+", question)
    # A shouted question is not a list of symbols.
    if sum(w.isupper() and len(w) > 1 for w in words) * 2 <= len(words):
        found.extend(
            (m.start(), m[1]) for m in _BARE.finditer(question) if m[1] not in _NOT_SYMBOLS
        )
    for match in re.finditer(r"\b[A-Z][\w&.'\u2019-]*(?:\s+[A-Z][\w&.'\u2019-]*){0,3}", question):
        # Longest capitalised run first, so "General Motors" is not read as "General".
        words = list(re.finditer(r"\S+", match[0]))
        parts = [word[0] for word in words]
        spans = sorted(
            ((i, j) for i in range(len(parts)) for j in range(len(parts), i, -1)),
            key=lambda span: (span[0] - span[1], span[0]),
        )
        taken: set[int] = set()
        for i, j in spans:
            if taken.isdisjoint(range(i, j)) and (
                ticker := names.get(_company(" ".join(parts[i:j])))
            ):
                found.append((match.start() + words[i].start(), ticker))
                taken.update(range(i, j))
    return list(dict.fromkeys(symbol for _, symbol in sorted(found)))


def _day(match: re.Match[str], today: date) -> date | None:
    month = int(match["m"]) if "m" in match.groupdict() else _MONTHS[match["b"][:3].lower()]
    try:
        if match["y"]:
            return date(int(match["y"]), month, int(match["d"]))
        # Without a year, the date of that name nearest to today.
        options = [date(today.year + k, month, int(match["d"])) for k in (-1, 0, 1)]
    except ValueError:
        return None
    return min(options, key=lambda d: abs((d - today).days))


def _calendar(question: str, today: date) -> tuple[list[str], bool]:
    text = question.casefold()
    monday = today - timedelta(days=today.weekday())
    week = None
    if "next week" in text:
        week = monday + timedelta(days=7)
    elif "this week" in text:
        week = monday
    elif m := re.search(r"\bweek of\s+(.{3,24})", question, re.I):
        start = next((d for p in _DATES if (h := p.search(m[1])) and (d := _day(h, today))), None)
        week = start - timedelta(days=start.weekday()) if start else None
    if week is not None:
        return [_earnings(week + timedelta(days=n)) for n in range(5)], True
    days = [d for p in _DATES for h in p.finditer(question) if (d := _day(h, today))]
    addresses = [_earnings(d) for d in sorted(set(days))]
    if re.search(r"\btomorrow\b", text):
        addresses.append(_earnings(today + timedelta(days=1)))
    if re.search(r"\btoday\b", text):
        addresses.insert(0, _NASDAQ + "earnings")  # the publisher's own current day
    return addresses, False


def _earnings(day: date) -> str:
    return f"{_NASDAQ}earnings?date={day.isoformat()}"


def finance_records(
    question: str, *, today: date | None = None, names: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """Addresses whose records answer the question, best first; nothing when none does.

    At most three, except a named week, which needs its five weekday calendars.
    """
    symbols = _symbols(question, names or {})
    earnings = bool(_EARNINGS.search(question)) and not _CALL.search(question)
    out: list[str] = []
    week = False
    if earnings:
        days, week = _calendar(question, today or _eastern_today())
        out.extend(days)
    if _INSIDER.search(question):
        ciks = [m[1].zfill(10) for m in _CIK.finditer(question)]
        out.extend(_OWN_DISP + key for key in [*ciks, *symbols])
    day = today or _eastern_today()
    # The quote record holds today's figures only; a price on a past date is elsewhere.
    past = any((d := _day(h, day)) and d < day for p in _DATES for h in p.finditer(question))
    quote = _QUOTE.search(question) and (_STOCK.search(question) or _EXPLICIT.search(question))
    if (quote and not (past and not earnings)) or (earnings and _TIMING.search(question)):
        out.extend(f"{_NASDAQ}stocks/{symbol.lower()}" for symbol in symbols)
    return tuple(dict.fromkeys(out))[: 5 if week else 3]


def record_title(url: str) -> str:
    """How an `evidence` reply lists a record: the publisher's own, and what it holds."""
    if url.startswith(_OWN_DISP):
        return f"SEC's own insider transactions report · {url.removeprefix(_OWN_DISP)}"
    if url.startswith(_NASDAQ + "earnings"):
        _, _, day = url.partition("date=")
        return f"Nasdaq's own earnings calendar · {day or 'today'}"
    return f"Nasdaq's own quote record · {url.rstrip('/').rsplit('/', 1)[-1].upper()}"
