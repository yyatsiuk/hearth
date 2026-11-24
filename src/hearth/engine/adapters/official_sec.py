"""SEC financial facts keep accession, unit, duration and filing date together."""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from hearth.engine.adapters.official_data import obj
from hearth.engine.adapters.official_sec_query import ANNUAL_FORMS, FilingQuery
from hearth.engine.adapters.official_text import Summary
from hearth.engine.adapters.official_urls import SEC, Record
from hearth.engine.adapters.ownership import ARCHIVE
from hearth.models import SearchResult

_ORDINALS = ("first", "second", "third", "fourth")


@dataclass(frozen=True, slots=True)
class _Filing:
    form: str
    accession: str
    filed: date
    end: date
    document: str


def _quarter_ends(query: FilingQuery, fiscal_end: str) -> tuple[date, ...]:
    if query.quarter is None or not re.fullmatch(r"[0-9]{4}", fiscal_end):
        return ()
    month, day = int(fiscal_end[:2]), int(fiscal_end[2:])
    date(2000, month, day)  # Validate the SEC's MMDD, allowing leap day.
    # A non-calendar fiscal year can be named for its start or its close.
    # Keep both candidates until the accession's own fiscal labels settle this.
    years = (query.year,) if fiscal_end == "1231" else (query.year, query.year + 1)
    ends = []
    for year in years:
        y, m = divmod(year * 12 + month - 1 - 3 * (4 - query.quarter), 12)
        last_day = monthrange(y, m + 1)[1]
        ends.append(date(y, m + 1, min(day, last_day)))
    return tuple(ends)


def _matches(
    query: FilingQuery, end: date, quarter_ends: tuple[date, ...], check_annual_label: bool
) -> bool:
    if query.end_month and (
        end.year != query.year
        or end.month != query.end_month
        or (query.end_day and end.day != query.end_day)
    ):
        return False
    if query.quarter:
        # A week accommodates weekday-based 52/53-week calendars on either side of month-end.
        return any(abs((end - nominal).days) <= 7 for nominal in quarter_ends)
    if query.forms == ("10-Q",):
        return query.end_day is not None  # The query gave the exact quarter end.
    if check_annual_label:
        return end.year in (query.year, query.year + 1)
    return end.year == query.year and end.month > 3


@dataclass(frozen=True, slots=True)
class FilingMatches:
    cik: str
    name: str
    rows: frozenset[_Filing]
    labels: Record | None

    def result(self, query: FilingQuery, body: bytes | None) -> SearchResult | None:
        rows = self.rows
        if self.labels:
            if body is None:
                return None
            rows = _confirmed(self.cik, rows, query, body)
        if len(rows) != 1:
            return None
        filing = next(iter(rows))
        if filing.filed < filing.end:
            return None
        if not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", filing.accession) or not re.fullmatch(
            r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.(?:html?|txt)", filing.document
        ):
            return None
        period = "Quarter" if filing.form == "10-Q" else "Fiscal year"
        # A fiscal year can close in an earlier calendar year than the one it is named for.
        # State the label this filing was matched on, or the listing reads as the wrong year.
        label = ""
        if query.quarter:
            label = f"Fiscal year {query.year}, {_ORDINALS[query.quarter - 1]} quarter. "
        elif self.labels and filing.end.year != query.year:
            label = f"Fiscal year {query.year}. "
        return SearchResult(
            url=f"{ARCHIVE}{int(self.cik)}/{filing.accession.replace('-', '')}/{filing.document}",
            title=f"{self.name} · Form {filing.form}",
            snippet=f"{label}{period} ended {filing.end.isoformat()}.",
            published=filing.filed.isoformat(),
        )


def _confirmed(
    cik: str, rows: frozenset[_Filing], query: FilingQuery, body: bytes
) -> frozenset[_Filing]:
    data = obj(body)
    if (str(data["cik"]).zfill(10), data["taxonomy"], data["tag"]) != (cik, "us-gaap", "Assets"):
        return frozenset()
    # Comparative balances also carry the submitting report's fy/fp. Require the
    # current report end as well as its accession, form and filing date.
    labels: dict[tuple[str, ...], set[tuple[int, str]]] = {}
    for unit in data["units"].values():
        for obs in unit:
            key = (obs["accn"], obs["end"], obs["form"], obs["filed"])
            labels.setdefault(key, set()).add((obs["fy"], obs["fp"]))
    confirmed = []
    for row in rows:
        key = (row.accession, row.end.isoformat(), row.form, row.filed.isoformat())
        periods = labels.get(key, set())
        if len(periods) != 1:
            return frozenset()
        if (query.year, f"Q{query.quarter}" if query.quarter else "FY") in periods:
            confirmed.append(row)
    return frozenset(confirmed)


def _calendar_year(forms: list[str], periods: list[str], year: int) -> bool:
    # The current year-end does not establish the historical calendar after a change.
    # Require a nearby December close and abstain on any nearby transition or stub.
    anchored = False
    for form, period in zip(forms, periods, strict=True):
        if not period or (form not in ANNUAL_FORMS and form not in {"10-QT", "10-KT"}):
            continue
        end = date.fromisoformat(period)
        if abs(end.year - year) <= 1:
            if form not in ANNUAL_FORMS or end.month != 12 or end.day < 24:
                return False
            anchored |= end.year in (year - 1, year)
    return anchored


def filing_matches(
    query: FilingQuery, issuer: Record, body: bytes, directory: bytes | None
) -> FilingMatches | None:
    data = obj(body)
    cik = str(data["cik"]).zfill(10)
    name = data["name"]
    if (
        cik != issuer.key
        or not isinstance(name, str)
        or not name.strip()
        or (
            query.possible_owners
            and (directory is None or _other_owner(query.possible_owners, cik, directory))
        )
    ):
        return None
    fiscal_end = data.get("fiscalYearEnd") or ""
    ends = _quarter_ends(query, fiscal_end)
    recent = data["filings"]["recent"]
    # Without MMDD retain the original explicit annual report-year match.
    annual_label = (
        query.forms != ("10-Q",)
        and (query.end_month is None or query.fiscal_label)
        and (bool(fiscal_end) or query.forms == ANNUAL_FORMS)
    )
    needs_label = (annual_label or bool(ends)) and (
        fiscal_end != "1231" or not _calendar_year(recent["form"], recent["reportDate"], query.year)
    )
    keys = ("form", "accessionNumber", "filingDate", "reportDate", "primaryDocument")
    rows = frozenset(
        _Filing(form, acc, date.fromisoformat(filed), end, document)
        for form, acc, filed, period, document in zip(*(recent[k] for k in keys), strict=True)
        if form in query.forms
        and period
        and _matches(query, end := date.fromisoformat(period), ends, annual_label and needs_label)
    )
    if not rows:
        return None
    labels = None
    if needs_label:
        labels = Record("facts", cik, f"{SEC}api/xbrl/companyconcept/CIK{cik}/us-gaap/Assets.json")
    return FilingMatches(cik, name, rows, labels)


def _issuer_name(value: str) -> str:
    return re.sub(
        r"(?:,?\s+(?:incorporated|inc|corp(?:oration)?|ltd)\.?)$", "", value.strip().casefold()
    )


def _other_owner(phrases: tuple[str, ...], cik: str, directory: bytes) -> bool:
    """Look for another filer's exact name or ticker at the end of an owner phrase."""
    candidates: set[str] = set()
    for phrase in phrases:
        words = _issuer_name(phrase).split()
        candidates.update(" ".join(words[i:]) for i in range(len(words)))
    return any(
        str(row["cik_str"]).zfill(10) != cik
        and (row["ticker"].casefold() in candidates or _issuer_name(row["title"]) in candidates)
        for row in obj(directory).values()
    )


def issuer(record: Record, body: bytes) -> Record:
    """Resolve exactly one CIK from the SEC's public issuer directory."""
    matches = {
        str(row["cik_str"]).zfill(10)
        for row in obj(body).values()
        if (
            row["ticker"].casefold() == record.key.casefold()
            or _issuer_name(row["title"]) == _issuer_name(record.key)
        )
    }
    if len(matches) != 1:
        raise ValueError("Issuer name or ticker does not identify one SEC filer")
    key = matches.pop()
    if not re.fullmatch(r"\d{10}", key):
        raise ValueError("Invalid SEC CIK")
    return replace(record, kind="sec", key=key, endpoint=f"{SEC}submissions/CIK{key}.json")


def filings(record: Record, body: bytes, url: str = "") -> Summary:
    data = obj(body)
    if str(data["cik"]).zfill(10) != record.key:
        raise ValueError("No matching SEC filer")
    recent = data["filings"]["recent"]
    rows = list(
        zip(
            recent["form"],
            recent["accessionNumber"],
            recent["filingDate"],
            recent["reportDate"],
            strict=True,
        )
    )
    query = dict(parse_qsl(urlsplit(url).query))
    if form := query.get("type"):
        rows = [row for row in rows if row[0].startswith(form)]
    if query.get("owner") == "exclude":
        rows = [row for row in rows if row[0].split("/")[0] not in {"3", "4", "5"}]
    if not rows:
        raise ValueError("No SEC filings")
    featured = [
        next((row for row in rows if row[0] == kind), None)
        for kind in ("10-K", "10-Q", "8-K", "20-F", "40-F", "6-K")
    ]
    fields = [f"SEC EDGAR CIK {record.key} · " + ", ".join(data["tickers"])]
    for row in dict.fromkeys([*featured, *rows[:8]]):
        if not row:
            continue
        form, acc, filed, end = row
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", acc):
            raise ValueError("Malformed SEC accession")
        directory = f"https://www.sec.gov/Archives/edgar/data/{int(record.key)}"
        index = f"{directory}/{acc.replace('-', '')}/{acc}-index.htm"
        fields.append(
            f"Form {form} · filed {filed} · period {end or 'unspecified'} · [{acc}]({index})"
        )
    fields.append(
        f"[Company facts (XBRL)](https://data.sec.gov/api/xbrl/companyfacts/CIK{record.key}.json)"
    )
    return Summary(
        data["name"] + " filings", tuple(fields), tuple(dict.fromkeys(row[0] for row in rows))
    )


_TAGS = (
    ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
    ("us-gaap", "Revenues"),
    ("us-gaap", "NetIncomeLoss"),
    ("us-gaap", "OperatingIncomeLoss"),
    ("us-gaap", "Assets"),
    ("ifrs-full", "Revenue"),
    ("ifrs-full", "ProfitLoss"),
    ("ifrs-full", "Assets"),
)


def _annual(row: dict[str, Any]) -> bool:
    if row.get("form") not in {"10-K", "20-F", "40-F"} or row.get("fp") != "FY":
        return False
    return (
        not row.get("start")
        or 330 <= (date.fromisoformat(row["end"]) - date.fromisoformat(row["start"])).days <= 380
    )


def facts(record: Record, body: bytes, accession: str = "") -> Summary:
    data = obj(body)
    if str(data["cik"]).zfill(10) != record.key:
        raise ValueError("No matching SEC company facts")
    fields = []
    for namespace, tag in _TAGS:
        if fact := data["facts"].get(namespace, {}).get(tag):
            for unit, observations in fact["units"].items():
                if not re.fullmatch("[A-Z]{3}", unit):
                    continue
                rows = [
                    r
                    for r in observations
                    if _annual(r) and (not accession or r["accn"] == accession)
                ]
                if not rows:
                    continue
                row = max(rows, key=lambda r: (r["end"], r["filed"]))
                period = f"{row['start']} to {row['end']}" if row.get("start") else row["end"]
                fields.append(
                    f"{fact['label']} ({tag}): {row['val']:,} {unit} · {period} "
                    f"· {row['form']} filed {row['filed']} · accession {row['accn']}"
                )
    if not fields:
        raise ValueError("No matching annual XBRL facts")
    return Summary(
        data["entityName"] + " annual financial facts",
        (f"SEC EDGAR CIK {record.key}", *fields),
        tuple(f"{n} ({len(tags)} concepts)" for n, tags in data["facts"].items()),
    )
