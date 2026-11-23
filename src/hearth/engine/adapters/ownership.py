"""SEC raw ownership XML, with the issuer, reporting owners and accounting columns intact."""

import json
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit
from xml.etree.ElementTree import Element, ParseError

from defusedxml.ElementTree import fromstring

from hearth.engine.adapters.official_queries import Record, Summary, company_query

ARCHIVE = "https://www.sec.gov/Archives/edgar/data/"
_FORM = r"[345](?:/A)?"
_ACCESSION = r"\d{10}-\d{2}-\d{6}"
_XML = r"[\w-][\w.-]{0,160}\.xml"


def direct_record(path: str) -> Record | None:
    match = re.fullmatch(
        r"/Archives/edgar/data/(\d{1,10})/(\d{18})/(?:xslF345X\d+/)?(" + _XML + r")", path
    )
    if not match:
        return None
    if "/xslF345" not in path and not re.search(
        "form[-_]?[345]|ownership|primary_doc", match[3], re.I
    ):
        return None
    return Record(
        "ownership_xml", match[1].zfill(10), ARCHIVE + f"{match[1]}/{match[2]}/{match[3]}"
    )


@dataclass(frozen=True)
class Filing:
    form: str
    accession: str
    filed: str
    endpoint: str


def recent(record: Record, body: bytes, form: str) -> tuple[str, list[Filing]]:
    data = json.loads(body)
    if str(data["cik"]).zfill(10) != record.key:
        raise ValueError("Different SEC issuer")
    rows = data["filings"]["recent"]
    results = []
    for kind, acc, day, primary in zip(
        *(rows[key] for key in ("form", "accessionNumber", "filingDate", "primaryDocument")),
        strict=True,
    ):
        if not re.fullmatch(_FORM, kind) or (form and kind != form and kind != form + "/A"):
            continue
        if not re.fullmatch(_ACCESSION, acc):
            raise ValueError("Malformed SEC accession")
        leaf = primary.split("/")[-1]
        link = ARCHIVE + f"{int(record.key)}/{acc.replace('-', '')}/"
        if not re.fullmatch(r"(?:xslF345X\d+/)?" + _XML, primary):
            link += acc + "-index.htm"
        else:
            link += leaf
        results.append(Filing(kind, acc, day, link))
    return data["name"], sorted(results, key=lambda r: r.filed, reverse=True)


def _value(node: Element, path: str) -> str:
    field = node.find(path)
    if field is None:
        return "—"
    value = field.findtext("value") or field.text or ""
    refs = ", ".join(ref.get("id", "") for ref in field.findall("footnoteId"))
    return " ".join(value.split()) + (f" [{refs}]" if refs else "") or "—"


def _transaction(row: Element, section: str, notes: dict[str | None, str], *, compact: bool) -> str:
    code = row.findtext("transactionCoding/transactionCode") or "—"
    direction = _value(row, "transactionAmounts/transactionAcquiredDisposedCode")
    price = _value(row, "transactionAmounts/transactionPricePerShare")
    for ref in row.findall("transactionAmounts/transactionPricePerShare/footnoteId"):
        note = notes.get(ref.get("id"), "")
        if compact and len(note) > 80:
            if "weighted average" in note.casefold():
                price += " (weighted average)"
        elif note:
            price += " (" + (note if len(note) <= 220 else note[:217] + "…") + ")"
    security = _value(row, "securityTitle")
    day = _value(row, "transactionDate")
    shares = _value(row, "transactionAmounts/transactionShares")
    if compact:
        return f"{day} · {code} · {shares} · {price} · {direction} · {security} ({section})"
    return (
        f"{section} · {security} · {day} · code {code} · shares {shares} "
        f"· price per share {price} · acquired/disposed {direction}"
    )


def xml(record: Record, body: bytes, expected: str = "") -> Summary:
    root = fromstring(body)
    form = root.findtext("documentType") or ""
    if (
        root.tag != "ownershipDocument"
        or not re.fullmatch(_FORM, form)
        or (expected and form != expected)
    ):
        raise ValueError("Expected an SEC ownership filing")
    cik = root.findtext("issuer/issuerCik") or ""
    # A standalone archive can be filed under the reporting owner's CIK as well.
    ciks = [
        cik,
        *[c.text or "" for c in root.findall("reportingOwner/reportingOwnerId/rptOwnerCik")],
    ]
    if record.key not in {c.zfill(10) for c in (ciks if not expected else [cik])}:
        raise ValueError("Different SEC filer")
    names = ", ".join(
        n.text for n in root.findall("reportingOwner/reportingOwnerId/rptOwnerName") if n.text
    )
    if not names:
        raise ValueError("Missing reporting owner")
    title = f"SEC Form {form}" + (" (amendment)" if form.endswith("/A") else "")
    fields = [
        f"{root.findtext('issuer/issuerName')} · reporting owner(s): {names} "
        f"· period {root.findtext('periodOfReport') or 'unspecified'}"
    ]
    notes = {
        n.get("id"): " ".join("".join(n.itertext()).split())
        for n in root.findall("footnotes/footnote")
    }
    for table, section in [("nonDerivative", "non-derivative"), ("derivative", "derivative")]:
        for row in root.findall(f"{table}Table/{table}Transaction"):
            fields.append(_transaction(row, section, notes, compact=bool(expected)))
        for row in root.findall(f"{table}Table/{table}Holding"):
            shares = _value(row, "postTransactionAmounts/sharesOwnedFollowingTransaction")
            fields.append(
                f"{section} holding · {_value(row, 'securityTitle')} · shares held {shares}"
            )
    if len(fields) == 1:
        fields.append("No transaction or holding rows supplied.")
    return Summary(
        title,
        tuple(fields),
        ("ownership disclosure", "transaction code", "shares", "price per share"),
    )


def _detail_budgets(sizes: list[int]) -> list[int]:
    # Short filings give their spare space to busy ones; keep every filing in the reply.
    left = 2700
    budgets = [0] * len(sizes)
    for rank, index in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        budgets[index] = min(sizes[index], left // (len(sizes) - rank))
        left -= budgets[index]
    return budgets


def listing(
    record: Record, body: bytes, forms: str, details: dict[str, bytes], limit: int
) -> Summary:
    name, filings = recent(record, body, forms)
    fields = []
    sections = []
    for filing in filings[:limit]:
        link = f"[{filing.accession}]({filing.endpoint})"
        title = f"Form {filing.form}" + (" (amendment)" if filing.form.endswith("/A") else "")
        rows: tuple[str, ...] = ("Transaction details unavailable; see the filing.",)
        if filing.endpoint in details:
            try:
                rows = xml(record, details[filing.endpoint], filing.form).fields
            except (ValueError, ParseError):
                rows = ("The linked XML did not match this ownership filing.",)
        sections.append((f"{title} · filed {filing.filed} · {link}", rows))
    budgets = _detail_budgets([sum(len(row) + 2 for row in rows) for _, rows in sections])
    if sections:
        fields.append(
            "Transaction columns: date · code · shares · price per share · "
            "acquired/disposed · security."
        )
    for (heading, rows), budget in zip(sections, budgets, strict=True):
        fields.append(heading)
        used = 0
        for index, row in enumerate(rows):
            if index >= 2 and used + len(row) > budget:
                fields.append(f"{len(rows) - index} additional rows in the linked filing.")
                break
            # Bound a pathological name or field while retaining at least the first transaction.
            shown = row[:448] + " …" if len(row) > 450 else row
            fields.append(shown)
            used += len(shown) + 2
    if len(filings) > limit:
        fields.append(f"Showing {limit} of {len(filings)} recent matching filings.")
    return Summary(
        "SEC EDGAR ownership filings · " + name,
        tuple(fields) or ("No recent matching filings.",),
        ("filing dates", "reporting owners", "transaction details"),
    )


def search(path: str, q: dict[str, str]) -> Record | None:
    if q.get("owner") == "exclude":
        return None
    if not re.fullmatch(_FORM, q.get("type", "")) and not (
        q.get("owner") == "only" and not q.get("type") and q.get("CIK", "").isdigit()
    ):
        return None
    clean = q.copy()
    if not re.fullmatch(r"[1-9]\d?|100", clean.pop("count", "3")) or clean.pop("start", "0") != "0":
        return None
    if clean.get("owner") == "only":
        clean["owner"] = "include"
    name = company_query(path, clean)
    if not name:
        return None
    if not re.fullmatch(r"\d{1,10}", name):
        return Record("ownership_issuer", name, "https://www.sec.gov/files/company_tickers.json")
    key = name.zfill(10)
    return Record("ownership", key, f"https://data.sec.gov/submissions/CIK{key}.json")


def selection(url: str) -> tuple[str, int]:
    q = dict(parse_qsl(urlsplit(url).query))
    return q.get("type", ""), min(3, int(q.get("count", "3")))
