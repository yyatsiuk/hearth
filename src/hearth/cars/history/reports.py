"""Display only the published fields of a vehicle history report or recall lookup."""

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from html.parser import HTMLParser

import httpx

from hearth.cars.contracts import Ref
from hearth.cars.history.observations import (
    badges,
    count,
    fields,
    matches,
    mentioned_vins,
    only,
    visible_lines,
)
from hearth.cars.service import wall_status
from hearth.egress.selection import selected_route_name
from hearth.engine.direct import DirectClient
from hearth.models import Document, Frozen
from hearth.ports import Gatekeeper

_RECALL_URL = "https://www.nhtsa.gov/recalls"
_RECALL_COUNT = re.compile(r"\b(\d{1,2}) (?:unrepaired|open) (?:safety )?recalls?\b", re.I)
_CAMPAIGN = re.compile(r"\b\d{2}V\d{6}\b", re.I)
_ODOMETER = re.compile(
    r"last (?:reported )?odometer(?: reading)?\s*:?\s*([\d,]{1,12})\s*(?:mi(?:les?)?)?", re.I
)
type RecallReader = Callable[[str], Awaitable[Document]]


class FreeReport(Frozen):
    url: str
    listing: str
    summary: tuple[str, ...] = ()
    status: str


class RecallLookup(Frozen):
    ref: Ref
    open_count: int | None = None
    campaigns: tuple[str, ...] = ()
    status: str


def free_report(doc: Document, url: str, listing: str, vin: str) -> FreeReport:
    status = wall_status(doc) or doc.status
    if status != "ok":
        code = f" (HTTP {doc.http_status})" if doc.http_status is not None else ""
        return FreeReport(url=url, listing=listing, status=status + code)
    data = visible_lines(doc.markdown)
    if mentioned_vins(" ".join(line.text for line in data)) != {vin}:
        return FreeReport(url=url, listing=listing, status="report VIN unverified")
    text = fields(data)
    reported = badges(text)
    last = only({count(m[1]) for m in matches(_ODOMETER, text) if m[1].replace(",", "").isdigit()})
    owners, accident, title, records = (
        reported["owners"],
        reported["accident"],
        reported["title"],
        reported["service_records"],
    )
    summary = tuple(
        filter(
            None,
            (
                f"{owners} owners" if owners is not None else "",
                str(accident) if accident is not None else "",
                f"{title} title" if title is not None else "",
                f"{records} service records" if records is not None else "",
                f"last reported {last:,} mi" if last is not None else "",
            ),
        )
    )
    return FreeReport(
        url=url,
        listing=listing,
        summary=summary,
        status="ok" if summary else "no report fields shown",
    )


class _VisibleHTML(HTMLParser):
    """Read the plain GET body without scripts, requests from the page, or form actions."""

    _HIDDEN = frozenset(("script", "style", "template", "noscript"))

    def __init__(self, html: str) -> None:
        super().__init__()
        self.hidden: str | None = None
        self.parts: list[str] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._HIDDEN and self.hidden is None:
            self.hidden = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self.hidden:
            self.hidden = None

    def handle_data(self, data: str) -> None:
        if self.hidden is None and data.strip():
            self.parts.append(data.strip())


def recall_url(vin: str) -> str:
    return f"{_RECALL_URL}?vin={vin}"


def recall_reader(gate: Gatekeeper) -> RecallReader:
    async def read(vin: str) -> Document:
        url = recall_url(vin)
        async with asyncio.timeout(10):
            # fetch_data performs exactly one admitted GET and leaves every redirect alone.
            if await selected_route_name(gate, url) != "direct":
                raise PermissionError("Original-public reads require a direct route")
            async with DirectClient(gate) as client:
                raw = await client.fetch_data(url, timeout=8)
        text = ""
        if raw.status == 200 and raw.headers.get("content-type", "").startswith("text/html"):
            text = " ".join(_VisibleHTML(raw.body.decode("utf-8", errors="replace")).parts)
        return Document(
            url=url,
            final_url=raw.final_url,
            tier="direct",
            http_status=raw.status,
            status="ok" if raw.status == 200 else "error",
            markdown=text,
            fetched_at=raw.fetched_at,
        )

    return read


async def exact_recalls(read: RecallReader, vin: str) -> RecallLookup:
    url = recall_url(vin)
    try:
        doc = await read(vin)
    except (OSError, ValueError, TimeoutError, httpx.HTTPError):
        return RecallLookup(
            ref=Ref(source="nhtsa", url=url, read_at=datetime.now(UTC), locator="Plain GET"),
            status="Plain GET failed",
        )
    ref = Ref(source="nhtsa", url=url, read_at=doc.fetched_at, locator="Plain VIN lookup GET")
    code = f"HTTP {doc.http_status}" if doc.http_status is not None else "No HTTP status"
    if wall_status(doc):
        return RecallLookup(ref=ref, status=f"{code} refusal")
    if not doc.ok:
        return RecallLookup(ref=ref, status=f"{code} without a VIN result")
    text = doc.markdown
    vehicle = re.search(rf"\bVIN\s*:\s*{vin}\b", text, re.I)
    if vehicle and mentioned_vins(text) == {vin}:
        result = text[vehicle.end() :]
        reading = _RECALL_COUNT.match(result[:160].lstrip(" \n·-:"))
        open_count = int(reading[1]) if reading else None
        ids = tuple(dict.fromkeys(m[0].upper() for m in _CAMPAIGN.finditer(result)))
        if open_count is not None and len(ids) == open_count:
            return RecallLookup(ref=ref, open_count=open_count, campaigns=ids, status=code)
    form = bool(
        re.search(
            r"\b(?:enter (?:a|the|your) VIN|license plate or VIN|search by VIN)\b", text, re.I
        )
    )
    result = "VIN form without a result" if form else "no vehicle-specific result"
    return RecallLookup(ref=ref, status=f"{code} returned {result}")
