"""Issuer-first English requests for one SEC report period."""

import re
from calendar import month_abbr, month_name
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlencode

ANNUAL_FORMS = ("10-K", "20-F", "40-F")
_YEAR = r"(?:(?:fiscal(?: year)?\s+|fy\s*))?(?:19|20)\d{2}"
# Count other SEC forms and amendments as references too. A second reference can
# belong to a different issuer even when both references use the same year.
_FORM = re.compile(
    r"\b(?:form\s+(?=[a-z0-9-]*\d)[a-z0-9-]+|10-[kq]t?|[24]0-f|[68]-k|"
    r"[sf]-(?:[13468](?:asr)?|11)|13f-hr|(?:defa?|pre)\s*14[ac]|"
    r"schedule\s+(?:13[dg]|14[a-c]|to))(?:/a)?\b",
    re.I,
)
_ANNUAL_REPORT = re.compile(r"\bannual report\b")
_QUARTER = r"(?:q[1-4]|(?:first|second|third|fourth) quarter)"
_ORDINAL = ("first", "second", "third", "fourth")
_FULL = r"(?:full[- ]year|fiscal year)"
_COMBINED = rf"(?:q4|fourth quarter) and (?:the )?{_FULL}"
_RESULTS = re.compile(
    rf"\b(?:(?:announces?|reports?)\s+)?(?:(?:financial|earnings) results\b|"
    rf"results(?=\s+(?:for\s+)?(?:the\s+)?(?:{_QUARTER}|{_FULL}|{_YEAR})\b))",
    re.I,
)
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
    rf"\b(?:{_FORM.pattern}|{_RESULTS.pattern}|{_ANNUAL_REPORT.pattern}|{_QUARTER}|{_FULL}|{_YEAR}|"
    r"(?:quarter|(?:fiscal )?year) ended)\b",
    re.I,
)
_MONTHS = {
    name.lower(): i for names in (month_name, month_abbr) for i, name in enumerate(names) if i
}
_CALENDAR_DATE = re.compile(
    rf"\b(?:{'|'.join(_MONTHS)})\.?\s+(?:\d{{1,2}},?\s+)?(?:19|20)\d{{2}}\b"
)

# These are positive signals for an inferred filing. Product and segment names
# alongside a reported figure are unrestricted.
_FIGURE = re.compile(
    r"\b(?:(?:net|gross|total|operating)\s+)?(?:earnings|eps|ebitda?|revenues?|sales|income|"
    r"margins?|cash flows?|profits?|loss(?:es)?|expenses?|assets|liabilities|dividends?|"
    r"capital expenditures?|balance sheets?|financial statements?|(?:operating|segment) results)\b"
)
_FORWARD = re.compile(
    r"\b(?:targets?|forecast(?:s|ed)?|guidance|outlook|projected|estimat(?:es?|ed)|"
    r"expected|predictions?|predicted|analyst consensus)\b"
)
_OTHER_INTENT = re.compile(
    r"\b(?:earnings (?:calls?|calendar|date|(?:announcement|report|release) (?:date|schedule))|"
    r"job (?:openings?|postings?))\b"
)
_COMPARISON = re.compile(r"\b(?:vs\.?|versus|compared (?:with|to))\s+(?![\s\"'$]*[0-9])")
_POSSESSIVE = re.compile(r"\w['\u2019]s\b")
_AMOUNT = re.compile(r"\$\s*[\d,.]+|\b[\d,.]+\s*(?:billion|million|thousand|dollars|percent|%)")


@dataclass(frozen=True, slots=True)
class FilingQuery:
    issuer_url: str
    forms: tuple[str, ...]
    year: int
    quarter: int | None
    end_month: int | None
    end_day: int | None
    fiscal_label: bool
    possible_owners: tuple[str, ...]


def _form_prefix(body: str, form: re.Match[str]) -> str:
    # An intervening subject is free text. If it ends in a filer's name or
    # ticker, the SEC directory can distinguish that owner from the leading one.
    prefix = body[: form.start()]
    for marker in (_END, _PERIOD, _RESULTS, _ANNUAL_REPORT):
        prefix = marker.sub(" ", prefix)
    return prefix.strip(" ,()")


def _figure_owners(tail: str) -> tuple[str, ...]:
    # A figure may belong to the name before it ("peer net income") or after
    # it ("income for peer"). Compare those phrases with the issuer directory.
    tail = _ANNUAL_REPORT.sub(" ", _RESULTS.sub(" ", tail))
    *before, last = _FIGURE.split(tail)
    phrases = [part.strip() for part in before if part.strip()]
    if before and (after := re.match(r"\s+(?:of|for)\s+(.+)", last)):
        phrases.append(after[1].strip(" .,!?"))
    return tuple(phrases)


def _financial_request(body: str, period: re.Match[str] | None, words: str) -> bool:
    if (
        _FORWARD.search(body)
        or _OTHER_INTENT.search(body)
        or _COMPARISON.search(body)
        or _POSSESSIVE.search(body)
    ):
        return False
    # "Results for the third quarter" has a period as its object. "Results for
    # its customer ..." switches the subject, even if a quarter appears later.
    heading = _RESULTS.match(body) or _ANNUAL_REPORT.match(body)
    if heading and (subject := re.match(r"\s+(?:for|of) (?:the )?", body[heading.end() :])):
        after = body[heading.end() + subject.end() :]
        if not (_PERIOD.match(after) or _END.match(after)):
            return False
    # Bare "results" means financial results when it describes the period itself.
    # "Q3 2026 clinical trial results" describes the trial instead.
    period_results = period and re.match(rf"\s+(?:{_FULL}\s+)?results\b", words[period.end() :])
    return bool(
        _FIGURE.search(body)
        or _RESULTS.search(body)
        or _ANNUAL_REPORT.search(body)
        or period_results
    )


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


def _forms_for_period(
    form: str | None,
    quarter: int | None,
    period: re.Match[str] | None,
    ending: re.Match[str] | None,
    tail: str,
) -> tuple[str, ...]:
    dated_quarter = ending is not None and ending["period"] == "quarter"
    full = bool(
        (period and (period["full"] or period["combined"]))
        or re.search(rf"\b(?:{_FULL}|annual (?:report|results))\b", tail)
    )
    if quarter or dated_quarter:
        if (
            form not in {None, "10-Q"}
            or quarter == 4
            or full
            or (dated_quarter and period and not quarter and period[0].startswith(("fy", "fiscal")))
            or (ending and (not dated_quarter or not ending["day"]))
        ):
            return ()
        return ("10-Q",)
    if form == "10-Q" or re.search(r"\bquarterly (?:report|results)\b", tail):
        return ()
    if form:
        return (form,)
    return ANNUAL_FORMS if ending or full else ()


def _report(issuer_url: str, body: str, year: int) -> FilingQuery | None:
    forms = list(_FORM.finditer(body))
    form = forms[0][0].removeprefix("form ").upper() if forms else None
    prefix = _form_prefix(body, forms[0]) if forms else ""
    if forms and (
        len(forms) > 1
        or form not in (*ANNUAL_FORMS, "10-Q")
        or _COMPARISON.search(prefix)
        or _POSSESSIVE.search(prefix)
    ):
        return None
    body = _FORM.sub(" ", body).strip()
    ending = _END.search(body)
    bound = _ended(ending) if ending else None
    # Calendar dates and four-digit amounts cannot establish an independent FY.
    words = _CALENDAR_DATE.sub(" ", _AMOUNT.sub(" ", _END.sub(" ", body, count=1)))
    period = _PERIOD.search(words)
    if (not period and not ending) or (ending and bound is None):
        return None
    tail = _PERIOD.sub(" ", words, count=1)
    if re.search(rf"\b(?:{_QUARTER}|(?:year|quarter) ended)\b", tail):
        return None
    if (period and _FORWARD.search(words[: period.start()])) or (
        not form and not _financial_request(body, period, words)
    ):
        return None
    quarter = _quarter(period)
    allowed = _forms_for_period(form, quarter, period, ending, tail)
    if not allowed:
        return None
    month, day = bound or (None, None)
    fiscal_label = bool(re.search(r"\b(?:fy\s*|fiscal(?: year)?\s+|full[- ]year\s+)\d{4}\b", words))
    owners: tuple[str, ...] = (prefix,) if prefix else ()
    if not form:
        owners = _figure_owners(tail)
    return FilingQuery(issuer_url, allowed, year, quarter, month, day, fiscal_label, owners)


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
