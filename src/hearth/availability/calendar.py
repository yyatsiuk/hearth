"""Alaska's one-way low-fare grid. Only a complete requested interval has a minimum."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urljoin, urlsplit

from hearth.availability.dom import walk
from hearth.availability.query import Lookup
from hearth.models import Document

if TYPE_CHECKING:
    from hearth.engine.snapshot import Node

_DAY = re.compile(r"(?:Selected, )?(\w+), (\w+ \d{1,2}, \d{4})\. Fare: \$([\d,]+(?:\.\d{2})?)")


def calendar_state(root: Node, url: str) -> str:
    nodes = tuple(walk(root))
    grids = [
        n
        for n in nodes
        if n.attrs.get("data-testid") == "loaded-calendar" and n.attrs.get("role") == "grid"
    ]
    if len(grids) != 1:
        return ""
    search = parse_qs(urlsplit(url).query)
    # Calendar navigation repeats the active route, start date, party and trip type.
    nav = [
        n
        for n in nodes
        if n.tag == "a" and n.attrs.get("aria-label") in {"Previous month", "Next month"}
    ]
    if not nav:
        return ""
    for n in nav:
        try:
            link = urlsplit(urljoin(url, n.attrs.get("href", "")))
        except ValueError:
            return ""
        params = parse_qs(link.query)
        if (
            (link.scheme, link.netloc, link.path)
            != ("https", "www.alaskaair.com", "/search/calendar")
            or any(
                params.get(k) != search.get(k) or len(params.get(k, [])) != 1
                for k in ("O", "D", "OD", "A", "RT")
            )
            or params.get("FareType") != ["Lowest price available"]
        ):
            return ""
    days: dict[str, str] = {}
    for n in walk(grids[0]):
        if n.tag != "button" or n.attrs.get("role") != "gridcell" or "disabled" in n.attrs:
            continue
        m = _DAY.fullmatch(n.attrs.get("aria-label", ""))
        if not m:
            continue
        try:
            day = datetime.strptime(m[2], "%b %d, %Y").date()
        except ValueError:
            continue
        price = m[3].replace(",", "")
        if day.strftime("%A") != m[1] or (
            day.isoformat() in days and days[day.isoformat()] != price
        ):
            return ""
        days[day.isoformat()] = price
    return json.dumps(days, separators=(",", ":")) if 0 < len(days) <= 62 else ""


def calendar_answer(trip: Lookup, doc: Document) -> str:
    assert trip.end
    if not (
        "Prices are quoted per person in US dollars for one way" in doc.markdown
        and re.search(rf"(?m)^{trip.origin.upper() if trip.origin else ''}$", doc.markdown)
        and re.search(rf"(?m)^{trip.destination.upper()}$", doc.markdown)
    ):
        return "No confirmed calendar for the requested route and price basis."
    try:
        data = json.loads(doc.meta.get("travel_calendar", "{}"))
        if not isinstance(data, dict):
            raise ValueError
        prices = {
            date.fromisoformat(k): Decimal(v)
            for k, v in data.items()
            if isinstance(v, str) and re.fullmatch(r"\d{1,7}(?:\.\d{2})?", v)
        }
    except (ValueError, TypeError):
        prices = {}
    days = [trip.start + timedelta(days=i) for i in range((trip.end - trip.start).days + 1)]
    missing = [str(day) for day in days if day not in prices]
    if missing:
        return f"Partial calendar: {len(missing)}/{len(days)} fares missing. No minimum confirmed."
    price = min(prices[d] for d in days)
    winners = [str(d) for d in days if prices[d] == price]
    return (
        f"Alaska Airlines calendar · {trip.start} to {trip.end} · {len(days)} dates · "
        f"1 adult, USD one way · lowest {price} on "
        + ", ".join(winners)
        + ". Baggage fees may apply."
    )
