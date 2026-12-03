"""One-screen history text. Full locators and public URLs stay in the JSON report."""

from datetime import datetime
from hashlib import blake2s
from zoneinfo import ZoneInfo

from pydantic import Field

from hearth.offers.cars.contracts import CarQuery, Claim, Coverage, Ref, Report, Row
from hearth.offers.cars.history.menus import _AUTOCHECK, _CARFAX, _NMVTIS
from hearth.offers.cars.history.observations import Observation
from hearth.offers.cars.history.recalls import RecallLookup
from hearth.offers.cars.history.reports import FreeReport
from hearth.offers.cars.history.timeline import TimelineNote
from hearth.offers.cars.history.web import WebCoverage
from hearth.offers.cars.history.web_display import render_web
from hearth.offers.cars.render_text import _source, _text
from hearth.offers.cars.vin import join_vin
from hearth.output.document import _delimiters
from hearth.tools.caller import words

_PACIFIC = ZoneInfo("America/Los_Angeles")
GAPS = (
    "Free sources leave the ownership chain, odometer history, insurance total-loss records "
    "and liens unverified."
)
_KEYS = (
    ("red_flag", "Flag"),
    ("identity", "Identity"),
    ("recalls", "Recalls"),
    ("complaints", "Complaints"),
    ("investigations", "Investigations"),
    ("crash", "Crash rating"),
    ("fuel", "Fuel economy"),
    ("odometer", "Odometer"),
    ("listing", "Listing reports"),
    ("auction", "Auction"),
)
# Single-report menu observations in the November 25 public probe, never a private report read.
MENUS = tuple(
    Claim(
        field="paid_menu",
        value=text,
        unit=None,
        refs=(
            Ref(
                source=source,
                url=url,
                read_at=datetime.fromisoformat(stamp),
                locator="Single report package",
            ),
        ),
    )
    for source, url, stamp, text in (
        ("carfax", _CARFAX, "2026-11-26T00:47:09.403190+00:00", "CARFAX $49.99"),
        ("autocheck", _AUTOCHECK, "2026-11-26T00:45:50.618053+00:00", "AutoCheck $29.99"),
    )
)


class HistoryReport(Report):
    vin: str | None
    subject: Row | None = Field(default=None, exclude=True)
    notes: tuple[str, ...]
    unchecked: str
    paid_menus: tuple[Claim, ...]
    web: WebCoverage | None = None
    timeline: tuple[Observation, ...] = ()
    timeline_notes: tuple[TimelineNote, ...] = ()
    free_reports: tuple[FreeReport, ...] = ()
    recall: RecallLookup | None = None


def _name(key: str) -> str:
    return {
        "vpic": "NHTSA vPIC",
        "bidcars": "Bid.Cars",
        "autoauctionhistory": "AutoAuctionHistory",
    }.get(key, _source(key))


def _stamp(c: Claim) -> str:
    return ", ".join(
        dict.fromkeys(f"{_name(r.source)} {r.read_at.astimezone(_PACIFIC).date()}" for r in c.refs)
    )


def _denied(c: Coverage) -> str:
    at = " " + str(c.read_at.astimezone(_PACIFIC).date()) if c.read_at else ""
    return f"{_name(c.source)} {c.status}{at}"


def render_history(report: Report, q: CarQuery, *, max_chars: int = 2500) -> str:
    if not isinstance(report, HistoryReport):
        raise TypeError("Expected a history report")
    if report.web is not None:
        return render_web(report, _sections(report, q), q.limit, min(max_chars, 2500))
    vin = report.vin
    header = "Vehicle history" + (f" · {vin}" if vin else " · model year" if not q.urls else "")
    core = []
    if vin and join_vin(vin) is None:
        core.append("VIN checksum fails the North American check. Cross-source VIN joins withheld.")
    core.extend(report.notes)
    sections = _sections(report, q)
    if vin or q.urls:
        if not any(key == "auction" for key, _ in sections):
            core.append("Auction past unverified. Supply a public lot URL to check an appearance.")
        if not any(key == "listing" for key, _ in sections):
            core.append("Listing history badges unavailable.")
        core.append(report.unchecked)
        offers = " · ".join(
            f"[{c.value}]({c.refs[0].url}) ({c.refs[0].read_at.astimezone(_PACIFIC).date()})"
            for c in report.paid_menus
        )
        core.append(
            f"Paid reports for reported title, mileage and loss history · {offers} per report. "
            f"[DOJ NMVTIS providers]({_NMVTIS}) set their own prices. "
            "Verify liens with the state title office."
        )
    refused = tuple(
        dict.fromkeys(_denied(c) for c in report.coverage if c.status in {"refused", "paywall"})
    )
    if refused:
        core.append("Source access · " + " · ".join(refused) + ". Open the public page manually.")
    if any(c.status == "skipped" and "budget" in c.reason for c in report.coverage):
        core.append("Some source reads exceeded the public read budget.")
    return _fit(header, sections, core, min(max_chars, 2100))


def _sections(report: HistoryReport, q: CarQuery) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    for row in report.rows:
        if not (report.vin or q.urls):
            sections.append(("scope", _text(row.key)))
        for field, name in _KEYS:
            items = tuple(c for c in row.claims if c.field == field)
            shown = len(items) if field == "red_flag" else q.limit
            if field == "odometer" and items:
                readings = " · ".join(_text(str(c.value)) for c in items[:shown])
                sections.append((field, f"{name} · {readings}"))
            else:
                for c in items[:shown]:
                    sections.append((field, f"{name} · {_text(str(c.value))} [{_stamp(c)}]"))
            if items and len(items) > shown:
                sections.append(
                    (field, f"{len(items) - shown} more {name.lower()} entries in JSON.")
                )
        missing = [
            name.lower()
            for field, name in _KEYS[2:7]
            if not any(c.field == field for c in row.claims)
        ]
        if missing:
            sections.append(("missing", "Unverified for this model · " + ", ".join(missing)))
    return sections


def _fit(header: str, sections: list[tuple[str, str]], core: list[str], cutoff: int) -> str:
    def reply() -> str:
        body = "\n".join([*(s for _, s in sections), *core])
        start, end = _delimiters(
            "car source observations", blake2s(body.encode(), digest_size=8).hexdigest()
        )
        return "\n".join((header, start, body, end))

    # Drop extra entries before losing an entire section; full observations remain in JSON.
    if len(reply()) > cutoff:
        core.append(words("Details shortened.", "Details shortened; use --json."))
        # Preserve the year attached to each fact when a long model range is shortened.
        scopes = [i for i, (key, _) in enumerate(sections) if key == "scope"]
        while len(scopes) > 1 and len(reply()) > cutoff:
            del sections[scopes.pop() :]
        for i in range(len(sections) - 1, -1, -1):
            if len(reply()) <= cutoff:
                break
            if any(k == sections[i][0] for k, _ in sections[:i]):
                sections.pop(i)
        while sections and len(reply()) > cutoff:
            sections.pop()
    result = reply()
    return result if len(result) <= cutoff else header if len(header) <= cutoff else ""
