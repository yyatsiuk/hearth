"""SEC financial facts keep accession, unit, duration and filing date together."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

from hearth.engine.adapters.official_data import obj
from hearth.engine.adapters.official_text import Summary
from hearth.engine.adapters.official_urls import SEC, Record
from hearth.engine.adapters.ownership import ARCHIVE
from hearth.models import SearchResult

# An explicit annual form and report year establish filing intent from the query.
_ANNUAL_FORM = re.compile(r"\b(?:10-K|20-F|40-F)\b(?!/)", re.I)
_YEAR = re.compile(r"\b(?:FY\s*)?((?:19|20)\d{2})\b", re.I)


@dataclass(frozen=True, slots=True)
class AnnualQuery:
    issuer_url: str
    form: str
    year: int


def annual_query(query: str) -> AnnualQuery | None:
    forms, years = list(_ANNUAL_FORM.finditer(query)), list(_YEAR.finditer(query))
    if len(forms) != 1 or len(years) != 1:
        return None
    form, year = forms[0], years[0]
    # Issuer-first wording gives an exact name/ticker boundary; free text can name peers.
    name = query[: min(form.start(), year.start())].strip()
    name = re.sub(r"^(?:what (?:is|was)|find|show me)\s+", "", name, flags=re.I)
    name = re.sub(r"\s+(?:fiscal(?: year)?|form|for)$", "", name, flags=re.I)
    name = re.sub(r"['\u2019]s$", "", name, flags=re.I).strip('"')
    if not re.fullmatch(r"[\w .,&'()-]{1,100}", name):
        return None
    url = "https://www.sec.gov/edgar/browse/?" + urlencode({"CIK": name})
    return AnnualQuery(url, form[0].upper(), int(year[1]))


def annual_filing(query: AnnualQuery, issuer: Record, body: bytes) -> SearchResult | None:
    data = obj(body)
    cik = str(data["cik"]).zfill(10)
    if cik != issuer.key:
        return None
    recent = data["filings"]["recent"]
    keys = ("form", "accessionNumber", "filingDate", "reportDate", "primaryDocument")
    matches = {
        (acc, date.fromisoformat(filed), end, document)
        for form, acc, filed, period, document in zip(*(recent[k] for k in keys), strict=True)
        if form == query.form and period and (end := date.fromisoformat(period)).year == query.year
    }
    if len(matches) != 1:
        return None
    acc, filed, end, document = matches.pop()
    # Some early-year closes are labeled for the preceding fiscal year by the issuer.
    if end.month <= 3:
        return None
    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", acc) or not re.fullmatch(
        r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.(?:html?|txt)", document
    ):
        return None
    name = data["name"]
    return SearchResult(
        url=f"{ARCHIVE}{int(cik)}/{acc.replace('-', '')}/{document}",
        title=f"{name} · Form {query.form}",
        snippet=f"Fiscal year ended {end.isoformat()}.",
        published=filed.isoformat(),
    )


def issuer(record: Record, body: bytes) -> Record:
    """Resolve exactly one CIK from the SEC's public issuer directory."""

    def name(value: str) -> str:
        return re.sub(
            r"(?:,?\s+(?:incorporated|inc|corp(?:oration)?|ltd)\.?)$", "", value.strip().casefold()
        )

    matches = {
        str(row["cik_str"]).zfill(10)
        for row in obj(body).values()
        if (
            row["ticker"].casefold() == record.key.casefold()
            or name(row["title"]) == name(record.key)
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
