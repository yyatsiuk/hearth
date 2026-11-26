"""The SEC's own insider transaction report for an issuer (`/cgi-bin/own-disp`), newest first.

The report is an HTML table the SEC serves to a plain request. It has no price column;
prices stay in each Form 4.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from urllib.parse import parse_qsl

from hearth.engine.adapters import official_sec
from hearth.engine.adapters.finance_urls import OWN_DISP, own_disp
from hearth.engine.adapters.official_queries import Record, Summary

_SEC = "https://www.sec.gov"
# SEC Form 4 General Instructions, item 8: transaction codes, each in a word or two.
_CODES = {
    "P": "purchase",
    "S": "sale",
    "A": "award",
    "D": "returned to issuer",
    "F": "tax withholding",
    "I": "discretionary",
    "M": "option exercise",
    "X": "option exercise",
    "O": "option exercise",
    "C": "conversion",
    "E": "expiration",
    "H": "expiration",
    "G": "gift",
    "L": "small acquisition",
    "W": "inheritance",
    "Z": "voting trust",
    "J": "other",
    "K": "equity swap",
    "U": "tender",
    "V": "voluntary report",
}
_HEADER = {
    "Acquistion or Disposition": "ad",
    "Transaction Date": "date",
    "Reporting Owner": "owner",
    "Form": "form",
    "Transaction Type": "type",
    "Direct or Indirect Ownership": "ownership",
    "Number of Securities Transacted": "shares",
    "Number of Securities Owned": "owned",
    "Security Name": "security",
}
_OWNERS_HEADER = ["Owner", "Filings", "Transaction Date", "Type of Owner"]
# Selection allows 4,950 characters of fields (official_output.render).
_FIELDS_BUDGET = 4800


@dataclass
class _Cell:
    text: str = ""
    href: str = ""


@dataclass
class _Table:
    id: str
    rows: list[list[_Cell]] = field(default_factory=list)


class _Page(HTMLParser):
    """Tables (nested ones too), the title and the paging buttons of the report."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[_Table] = []
        self.buttons: dict[str, str] = {}
        self.title = ""
        self.text: list[str] = []
        self._open: list[_Table] = []
        self._cell: list[_Cell | None] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k: v or "" for k, v in attrs}
        if tag == "table":
            table = _Table(values.get("id", ""))
            self.tables.append(table)
            self._open.append(table)
            self._cell.append(None)
        elif tag == "tr" and self._open:
            self._open[-1].rows.append([])
        elif tag in {"td", "th"} and self._open and self._open[-1].rows:
            cell = _Cell()
            self._open[-1].rows[-1].append(cell)
            self._cell[-1] = cell
        elif tag == "a" and self._cell and (link := self._cell[-1]) and not link.href:
            link.href = values.get("href", "")
        elif tag == "input" and values.get("type") == "button":
            self.buttons[values.get("value", "")] = values.get("onclick", "")
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._open:
            self._open.pop()
            self._cell.pop()
        elif tag in {"td", "th"} and self._cell:
            self._cell[-1] = None
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        self.text.append(data)
        if self._in_title:
            self.title += data
        elif self._cell and (cell := self._cell[-1]):
            cell.text += data


@dataclass(frozen=True)
class _Row:
    day: str
    owner: str
    form: str
    accession: str
    kind: str
    ad: str
    ownership: str
    security: str
    shares: tuple[str, ...]
    owned: str


def transaction(label: str) -> str:
    """`S-Sale` becomes `S sale`; an unknown code keeps the SEC's own label."""
    code = label.split("-", 1)[0].strip()
    return f"{code} {_CODES[code]}" if code in _CODES else label.strip()


def _flat(value: str) -> str:
    return " ".join(value.split())


def _number(value: str) -> str:
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        return _flat(value) or "—"
    text = f"{number:,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _owners(tables: list[_Table]) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    names: dict[str, str] = {}
    ciks: dict[str, tuple[str, str]] = {}
    for table in tables:
        if not table.rows or [_flat(c.text) for c in table.rows[0]] != _OWNERS_HEADER:
            continue
        for row in table.rows[1:]:
            if len(row) == 4 and re.fullmatch(r"\d{10}", cik := _flat(row[1].text)):
                name, relation = _flat(row[0].text), _flat(row[3].text)
                names[name.casefold()] = relation
                ciks[cik] = (name, relation)
    return names, ciks


def _relation(row: _Row, names: dict[str, str], ciks: dict[str, tuple[str, str]]) -> str:
    if relation := names.get(row.owner.casefold()):
        return relation
    # The owner list can shorten a name ("Teter Tim" for "Teter Timothy S."). The filer
    # number in a self-filed accession is the owner's CIK; require the same surname too.
    name, relation = ciks.get(row.accession[:10], ("", ""))
    surname = re.sub(r"\W", "", row.owner.split(" ")[0]).casefold()
    return relation if name and re.sub(r"\W", "", name.split(" ")[0]).casefold() == surname else ""


def _rows(table: _Table) -> list[_Row]:
    header = [_HEADER.get(_flat(c.text), "") for c in table.rows[0]]
    if not set(_HEADER.values()) <= set(header):
        raise ValueError("Unexpected SEC insider report columns")
    rows: list[_Row] = []
    for cells in table.rows[1:]:
        if len(cells) != len(header):
            continue
        value = {key: cells[i] for i, key in enumerate(header) if key}
        accession = re.search(r"/(\d{10}-\d{2}-\d{6})-index", value["form"].href)
        row = _Row(
            day=_flat(value["date"].text),
            owner=_flat(value["owner"].text),
            form=_flat(value["form"].text),
            accession=accession[1] if accession else "",
            kind=_flat(value["type"].text),
            ad=_flat(value["ad"].text),
            ownership={"--D": "direct", "--I": "indirect"}.get(_flat(value["ownership"].text), ""),
            security=_flat(value["security"].text),
            shares=(_number(value["shares"].text),),
            owned=_number(value["owned"].text),
        )
        last = rows[-1] if rows else None
        # One filing's lines for the same owner, day, type and security become one row.
        if last and replace(last, shares=row.shares, owned=row.owned) == row:
            rows[-1] = replace(last, shares=(*last.shares, *row.shares), owned=row.owned)
        else:
            rows.append(row)
    return sorted(rows, key=lambda r: r.day, reverse=True)


def _line(row: _Row, relation: str) -> str:
    form = row.form + (" (amended)" if row.form.endswith("/A") else "")
    shares = "; ".join(row.shares) + (f" ({len(row.shares)} lines)" if len(row.shares) > 1 else "")
    cells = (
        row.day,
        row.owner,
        relation or "—",
        form,
        transaction(row.kind),
        row.ad,
        shares,
        row.owned,
        row.ownership or "—",
        row.security,
    )
    return "| " + " | ".join(c.replace("|", "/") for c in cells) + " |"


def _paging(page: _Page) -> list[str]:
    lines = []
    for label, name in (("Next", "Next page (older)"), ("Prev", "Previous page (newer)")):
        for value, script in page.buttons.items():
            link = re.search(r"'(/cgi-bin/own-disp)\?([^']+)'", script)
            # Only an address this record also reads; anything else the page carries is left.
            query = dict(parse_qsl(link[2], keep_blank_values=True)) if link else {}
            if value.startswith(label) and link and own_disp(link[1], query) is not None:
                lines.append(f"[{name}]({_SEC}{link[1]}?{link[2]}) of this report.")
    return lines


def report(record: Record, body: bytes) -> Summary:
    page = _Page()
    page.feed(body.decode("utf-8", errors="replace"))
    page.close()
    text = _flat("".join(page.text))
    # The page opens with "NAME (CIK)" for the issuer it reports on.
    issuer = re.search(r"([^()]*?) ?\((\d{10})\)", text)
    if issuer is None or issuer[2] != record.key:
        raise ValueError("SEC insider report is for a different issuer")
    table = next((t for t in page.tables if t.id == "transaction-report" and t.rows), None)
    if table is None:
        raise ValueError("Missing SEC insider transaction table")
    rows = _rows(table)
    names, ciks = _owners(page.tables)
    name = _flat(page.title.split(":", 1)[-1]) or _flat(issuer[1])
    days = sorted(r.day for r in rows if r.day)
    span = f" from {days[0]} to {days[-1]}" if days else ""
    items = re.search(r"Items (\d+) - (\d+)", text)
    head = f"{name} · CIK {record.key} · {len(rows)} transactions{span}, newest first" + (
        f" · report items {items[1]}-{items[2]}" if items else ""
    )
    fields = [
        head,
        *_paging(page),
        "Shares lists each line of a filing; one filing's lines for the same owner, day and "
        "type share a row, and owned after is its last line's figure.",
        "Prices are not part of this SEC report; each Form 4 has them. "
        f"[The latest three Form 4 filings with prices]({_SEC}/cgi-bin/browse-edgar?"
        f"action=getcompany&CIK={record.key}&type=4&owner=include).",
    ]
    room = _FIELDS_BUDGET - sum(len(f) + 2 for f in fields) - 120
    lines = [
        "| Date | Owner | Relationship | Form | Type | A/D | Shares | Owned after | "
        "Ownership | Security |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    size, shown = sum(len(x) + 1 for x in lines), 0
    for row in rows:
        line = _line(row, _relation(row, names, ciks))
        if size + len(line) > room:
            break
        lines.append(line)
        size, shown = size + len(line) + 1, shown + 1
    at = len(fields) - 1  # the table goes before the note on prices
    if shown < len(rows):
        fields.insert(at, f"{len(rows) - shown} older rows of this page are left out.")
    if rows:
        fields.insert(at, "\n".join(lines))
    return Summary(
        f"SEC insider transactions · {name}", tuple(fields), ("transactions", "reporting owners")
    )


def resolve(record: Record, body: bytes) -> Record:
    """A ticker resolves to exactly one CIK in the SEC's own ticker record."""
    issuer = official_sec.issuer(record, body)
    return Record("sec_insiders", issuer.key, f"{OWN_DISP}?action=getissuer&CIK={issuer.key}")
