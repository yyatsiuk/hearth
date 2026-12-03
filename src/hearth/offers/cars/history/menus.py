"""Project terms only inside labelled consumer packages. The reader never submits a form."""

import re
from collections.abc import Iterator
from decimal import Decimal

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Row
from hearth.offers.cars.official.common import RecordSource, batch, claim, ref, row

_CARFAX = "https://secure.carfax.com/creditCard.cfx?previousPage=vhrl"
_LANDING = "https://www.carfax.com/vehicle-history-reports/"
_AUTOCHECK = "https://www.autocheck.com/vehiclehistory/vehicle-history-reports"
_NMVTIS = "https://vehiclehistory.bja.ojp.gov/nmvtis_vehiclehistory"
_MENU = re.compile(r"(?im)^#{1,6}\s+(?:\d+\s+)?Select Your Package\s*$")
_CARFAX_PACKAGE = re.compile(r"(?im)^\s*(\d{1,3}) CARFAX Reports?\s*$")
_AUTOCHECK_PACKAGE = re.compile(
    r"(?im)^#{1,6}\s+(Single|\d{1,3}) Reports?(?: for (\d{1,3}) Days)?\s*$"
)
_PRICE = re.compile(r"(?m)^\s*\$\s*(\d{1,6}(?:\.\d{2})?)\s*$")
_DAYS = re.compile(r"(?i)\b(?:access|updates?|reports?)\b[^\n$]{0,80}?\bfor (\d{1,3}) days\b")
_PROVIDER = re.compile(r"\[Go to ([A-Za-z0-9][A-Za-z0-9 .&'-]{0,70})\]\(https?://[^\s)]+\)", re.I)


def _section_end(text: str, start: int) -> int:
    m = re.search(r"(?m)^#{1,6}\s", text[start:])
    return start + m.start() if m else len(text)


def _packages(text: str, carfax: bool) -> Iterator[tuple[str, int, str, int | None]]:
    if carfax:
        if not (m := _MENU.search(text)):
            return
        text = text[m.end() : _section_end(text, m.end())]
    pat = _CARFAX_PACKAGE if carfax else _AUTOCHECK_PACKAGE
    heads = list(pat.finditer(text))
    for i, head in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        segment = text[head.end() : min(end, _section_end(text, head.end()))]
        prices = _PRICE.findall(segment)
        count = 1 if head[1].lower() == "single" else int(head[1])
        if count and len(prices) == 1:
            periods = {int(v) for v in _DAYS.findall(segment)}
            if not carfax and head[2]:
                periods.add(int(head[2]))
            days = periods.pop() if len(periods) == 1 else None
            yield head[0].strip().lstrip("# "), count, prices[0], days


def _read_prices(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    if q.effective_topic != "reports":
        raise ValueError("Menu only")
    if t.url == _LANDING:
        links = (
            (ReadTarget(source="carfax", url=_CARFAX, role="terms"),)
            if _CARFAX in doc.links
            else ()
        )
        return batch(
            t,
            doc,
            status="partial",
            reason="CARFAX describes report contents here. See its public menu for prices.",
            followups=links,
        )
    rows: list[Row] = []
    seen: set[int] = set()
    for title, count, price, days in _packages(doc.markdown.replace("**", ""), t.url == _CARFAX):
        if count in seen:
            raise ValueError("Ambiguous report package")
        seen.add(count)
        r = ref(t, doc, title)
        claims = [
            claim(r, "report_count", count, "count"),
            claim(r, "report_price_usd", Decimal(price), "USD", "package total"),
        ]
        if days is not None:
            claims.append(claim(r, "days", days, "days", "publisher access period"))
        rows.append(row(r, f"package/{count}", claims))
    if not rows:
        raise ValueError("No readable package")
    return batch(
        t,
        doc,
        rows,
        reason="Open the dated public menu for the latest package terms.",
    )


def _directory(q: CarQuery, t: ReadTarget, doc: Document) -> Batch:
    if q.effective_topic != "reports":
        raise ValueError("Directory only")
    section_level = 0
    names: dict[str, str] = {}
    for line in doc.markdown.replace("**", "").splitlines():
        if heading := re.match(r"^(#{1,6}) (.+)$", line):
            level, title = len(heading[1]), heading[2].strip().casefold()
            # Hearth's rendering can fold the two navigation link lists into headings.
            if title.startswith("approved nmvtis data provider's links for ") and "](" in title:
                continue
            if title.startswith("approved nmvtis data providers"):
                section_level = 0 if "commercial customers only" in title else level
            elif level <= section_level:
                section_level = 0
        if section_level:
            for match in _PROVIDER.finditer(line):
                names.setdefault(match[1].casefold(), match[1])
    if not names:
        raise ValueError("No identified providers")
    rows = []
    for name in names.values():
        r = ref(t, doc, f"Approved NMVTIS Data Providers · {name}")
        rows.append(row(r, "provider/" + name.casefold(), [claim(r, "listed_provider", name)]))
    return batch(
        t,
        doc,
        rows,
        reason="DOJ lists approved providers. Vehicle title history requires a separate report.",
    )


def _menu(q: CarQuery, url: str) -> tuple[str, ...]:
    return (url,) if q.kind == "history" and q.effective_topic == "reports" else ()


CARFAX = RecordSource(
    "carfax", lambda u: u in {_LANDING, _CARFAX}, lambda q: _menu(q, _CARFAX), _read_prices, "terms"
)
AUTOCHECK = RecordSource(
    "autocheck", lambda u: u == _AUTOCHECK, lambda q: _menu(q, _AUTOCHECK), _read_prices, "terms"
)
NMVTIS = RecordSource(
    "nmvtis", lambda u: u == _NMVTIS, lambda q: _menu(q, _NMVTIS), _directory, "terms"
)
