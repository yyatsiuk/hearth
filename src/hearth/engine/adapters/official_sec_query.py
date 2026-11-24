"""Issuer-first English requests for one SEC report period."""

import re
from calendar import month_abbr, month_name
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

ANNUAL_FORMS = ("10-K", "20-F", "40-F")
_YEAR = r"(?:(?:fiscal(?: year)?\s+|fy\s*))?(?:19|20)\d{2}"
_FORM = re.compile(r"\b(?:form\s+)?(10-k|20-f|40-f|10-q)\b", re.I)
_RESULTS = re.compile(r"\b(?:(?:announces?|reports?)\s+)?(?:financial|earnings) results\b", re.I)
_QUARTER = r"(?:q[1-4]|(?:first|second|third|fourth) quarter)"
_ORDINAL = ("first", "second", "third", "fourth")
_FULL = r"(?:full[- ]year|fiscal year)"
_COMBINED = rf"(?:q4|fourth quarter) and (?:the )?{_FULL}"
# The year has to belong to a period phrase. A later year in a target or comparison
# cannot turn an otherwise undated filing request into a dated one.
_PERIOD = re.compile(
    rf"\b(?:(?P<combined>{_COMBINED})\s+{_YEAR}|{_YEAR}\s+(?P<after>{_QUARTER})"
    rf"|(?P<full>{_FULL})\s+{_YEAR}|(?P<q>{_QUARTER})\s+(?:of\s+)?{_YEAR}"
    rf"|{_YEAR})\b",
    re.I,
)
_END = re.compile(
    r"\b(?P<period>quarter|(?:(?:full|fiscal) )?year) ended\s+"
    r"(?P<month>[a-z]+)\.?\s+(?:(?P<day>\d{1,2}),?\s+)?(?P<year>(?:19|20)\d{2})\b",
    re.I,
)
_START = re.compile(
    rf"\b(?:{_FORM.pattern}|{_RESULTS.pattern}|{_QUARTER}|{_FULL}|{_YEAR}|"
    r"(?:quarter|(?:fiscal )?year) ended)\b",
    re.I,
)
_MONTHS = {
    name.lower(): i for names in (month_name, month_abbr) for i, name in enumerate(names) if i
}

# Only statement vocabulary and quoted numbers can qualify a matched period. Unknown
# words may identify another issuer, a forecast or another document altogether.
_SUBJECT_WORDS = frozenset(
    """
    activities adjusted administrative amortization and assets attributable average balance
    basic benefits billion bookings book business buybacks by capital cash center changes
    compensation comprehensive consolidated continuing cost costs current data debt deferred
    diluted discontinued dividend dividends dollar dollars domestic earnings ebit ebitda
    effective eps equities equity equivalent equivalents exchange expenditures expense expenses
    factors fees filed filing financial financing flow flows for foreign free from funds gaap
    general goods gross growth in income increase international inventories investing
    investments liabilities loss losses margin market marketing million net non notes of on
    operating operations outstanding paid per percent percentage pretax price principal proceeds
    product products profit profitability property purchase purchases receivable redeemed report
    reported research results retained return revenue revenues risk risks sales segment segments
    selling service services share shares sheet sold statement statements stock stockholders
    subscription tax taxes thousand total turnover weighted working
""".split()  # noqa: SIM905 - compact financial vocabulary
)
_SUBJECT_PART = re.compile(r"""[\s"',().$%?\-]+|\d+(?:[,.]\d+)*|[a-z]+""", re.I)


@dataclass(frozen=True, slots=True)
class FilingQuery:
    issuer_url: str
    forms: tuple[str, ...]
    year: int
    quarter: int | None
    end_month: int | None
    end_day: int | None
    fiscal_label: bool


def _subject(tail: str, year: int, *, annual: bool) -> bool:
    # A dollar comparison describes an amount. A comparison to another name is ambiguous.
    tail = re.sub(r'\bcompared (?:to|with)\s+(?=["\s]*\d)', " ", tail)
    tail = re.sub(rf"\b(?:fy\s*)?{year}\b", " ", tail)
    if annual:
        tail = re.sub(rf"\b(?:{_FULL}|annual)\b", " ", tail)
    else:
        tail = re.sub(r"\bquarterly\b", " ", tail)
    tail = re.sub(r"\b(?:year[- ]over[- ]year|item \d{1,2}[a-z]?)\b", " ", tail)
    parts = _SUBJECT_PART.findall(tail)
    return "".join(parts) == tail and all(not p.isalpha() or p in _SUBJECT_WORDS for p in parts)


def _ended(match: re.Match[str]) -> tuple[int, int | None] | None:
    month = _MONTHS.get(match["month"])
    if month is None:
        return None
    day = int(match["day"]) if match["day"] else None
    if day is not None:
        try:
            date(int(match["year"]), month, day)
        except ValueError:
            return None
    return month, day


def _quarter(period: re.Match[str] | None) -> int | None:
    if period and (q := period["q"] or period["after"]):
        return int(q[1]) if q.startswith("q") else _ORDINAL.index(q.split()[0]) + 1
    return None


def _report(issuer_url: str, body: str, year: int) -> FilingQuery | None:
    forms = _FORM.findall(body)
    if len(forms) > 1:
        return None
    form = forms[0].upper() if forms else None
    results = _RESULTS.search(body)
    body = _RESULTS.sub(" ", _FORM.sub(" ", body)).strip()
    ending = _END.search(body)
    bound = _ended(ending) if ending else None

    # Remove the end-date qualifier before looking for a fiscal label: its calendar
    # year is part of the date and cannot supply an independent fiscal-year label.
    rest = _END.sub(" ", body, count=1)
    # A four-digit amount can look exactly like a report year in a quoted metric.
    words = re.sub(
        r"[$]\s*[\d,.]+|\b[\d,.]+\s*(?:billion|million|thousand|dollars|percent|%)", " 0 ", rest
    )
    period = _PERIOD.search(words)
    if (not period and not ending) or (ending and bound is None):
        return None
    quarter = _quarter(period)
    full = period and (period["full"] or period["combined"])
    dated_quarter = ending is not None and ending["period"] == "quarter"
    quarterly = quarter is not None or dated_quarter
    allowed: tuple[str, ...]
    if quarterly:
        if (
            form not in {None, "10-Q"}
            or quarter == 4
            or full
            # A literal end date alone cannot vouch for a separate fiscal year label.
            or (dated_quarter and period and not quarter and period[0].startswith(("fy", "fiscal")))
            or (ending and (not dated_quarter or not ending["day"]))
        ):
            return None
        allowed = ("10-Q",)
    elif form is not None and form in ANNUAL_FORMS:
        allowed = (form,)
    elif form is None and results and (ending or full):
        allowed = ANNUAL_FORMS
    else:
        return None
    tail = _PERIOD.sub(" ", words, count=1)
    tail = re.sub(r"^\s*for the\s+", " ", tail)
    if not _subject(tail, year, annual=not quarterly):
        return None
    month, day = bound or (None, None)
    fiscal_label = bool(re.search(r"\b(?:fy\s*|fiscal(?: year)?\s+|full[- ]year\s+)\d{4}\b", rest))
    return FilingQuery(issuer_url, allowed, year, quarter, month, day, fiscal_label)


def filing_query(query: str) -> FilingQuery | None:
    text = " ".join(query.lower().split())
    years = set(re.findall(r"\b(?:fy\s*)?((?:19|20)\d{2})\b", text))
    start = _START.search(text)
    if (
        len(years) != 1
        or start is None
        or re.search(r"\d{4}\s*[-\u2013/]\s*\d{2}\b|(?:^|\s)-(?=\S)", text)
    ):
        return None
    name = re.sub(r"^(?:what (?:is|was)|find|show me)\s+", "", text[: start.start()].strip())
    name = re.sub(r"\s+for$", "", name)
    name = re.sub(r"['\u2019]s$", "", name).strip('"')
    if not re.fullmatch(r"[\w .,&'()-]{1,100}", name):
        return None
    url = "https://www.sec.gov/edgar/browse/?" + urlencode({"CIK": name})
    return _report(url, text[start.start() :], int(years.pop()))
