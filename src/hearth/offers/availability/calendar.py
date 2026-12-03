"""One-way fare calendars. A minimum requires a price on every requested day."""

from __future__ import annotations

import json
import re
from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urljoin, urlsplit

from hearth.models import Document
from hearth.offers.availability.dom import walk
from hearth.offers.availability.query import Lookup
from hearth.offers.availability.result import current, primary, refusal, source
from hearth.offers.availability.ryanair import daily_fares

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node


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


def calendar_dates(trip: Lookup) -> tuple[date, ...]:
    assert trip.end is not None
    return tuple(trip.start + timedelta(days=i) for i in range((trip.end - trip.start).days + 1))


def calendar_months(trip: Lookup) -> tuple[Lookup, ...]:
    assert trip.end is not None
    start = trip.start
    months = []
    while True:
        end = min(trip.end, start.replace(day=monthrange(start.year, start.month)[1]))
        months.append(trip.model_copy(update={"start": start, "end": end}))
        if end == trip.end:
            return tuple(months)
        start = end + timedelta(days=1)


def alaska_prices(trip: Lookup, doc: Document) -> dict[date, Decimal]:
    if (
        refusal(doc)
        or not primary(trip, doc)
        or not (
            "Prices are quoted per person in US dollars for one way" in doc.markdown
            and str(trip.origin).upper() in doc.markdown.splitlines()
            and trip.destination.upper() in doc.markdown.splitlines()
        )
    ):
        return {}
    return _day_prices(doc.meta.get("travel_calendar", "{}"))


def _day_prices(raw: str) -> dict[date, Decimal]:
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return {
                date.fromisoformat(k): Decimal(v)
                for k, v in data.items()
                if isinstance(v, str) and re.fullmatch(r"[1-9]\d{0,6}(?:\.\d{2})?", v)
            }
    except (ValueError, TypeError):
        pass
    return {}


def _observed(
    trip: Lookup, pages: tuple[Document | None, ...]
) -> tuple[list[str], dict[str, dict[date, Decimal]]]:
    found: dict[str, dict[date, Decimal]] = {}
    header = []
    for month in calendar_months(trip):
        for label, url in (("Alaska", month.url), ("Ryanair", month.comparison_url)):
            for page in pages:
                if page is None or page.url != url:
                    continue
                header.append(source(url, page))
                if issue := refusal(page):
                    header.append(f"{label}: {issue}")
                    continue
                prices = {}
                if label == "Alaska":
                    prices = alaska_prices(month, page)
                elif current(month, page, url):
                    prices = daily_fares(page, month.start.replace(day=1))
                # A navigation can include adjacent dates; only its requested month owns them.
                wanted = set(calendar_dates(month))
                prices = {d: v for d, v in prices.items() if d in wanted}
                if prices:
                    found.setdefault(label, {}).update(prices)
                else:
                    header.append(f"{label}: no confirmed calendar for this route.")
    return header, found


def _week_prices(
    trip: Lookup, pages: tuple[Document | None, ...]
) -> tuple[list[str], dict[date, Decimal]]:
    url = trip.flexible_week_url
    page = next((p for p in pages if p and p.url == url), None)
    if not url:
        return [], {}
    if page is None:
        return ["KAYAK flexible-date grid unread."], {}
    header = [source(url, page)]
    if issue := refusal(page):
        return [*header, f"KAYAK: {issue}"], {}
    if current(trip, page, url) and (
        prices := _day_prices(page.meta.get("travel_flex_calendar", "{}"))
    ):
        return header, prices
    return [*header, "KAYAK: no confirmed flexible-date grid."], {}


def calendar_answer(trip: Lookup, *pages: Document | None) -> str:
    header, found = _observed(trip, pages)
    week_header, week = _week_prices(trip, pages)
    header.extend(week_header)
    if week:
        found["KAYAK"] = week
    days = calendar_dates(trip)
    lows = {
        d: min(p[d] for p in found.values() if d in p)
        for d in days
        if any(d in p for p in found.values())
    }
    if not lows:
        return "\n".join([*header, "No confirmed daily fares."])
    coverage = [
        f"{name} {sum(d in quotes for d in days)}/{len(days)} dates"
        for name, quotes in found.items()
    ]
    basis = " + ".join(coverage) + f" · {trip.start} to {trip.end} · 1 adult, USD one way"
    if len(lows) == len(days):
        best = min(lows.values())
        winners = ", ".join(str(d) for d in days if lows[d] == best)
        header.append(f"{basis} · lowest {best} on {winners}")
    else:
        header.append(
            f"{basis} · Partial calendar: {len(days) - len(lows)}/{len(days)} fares missing. "
            "No minimum confirmed."
        )
    if len(found) > 1:
        legend = ", ".join(f"{name[0]} {name}" for name in found)
        header.append(f"{legend}, = tie. Lowest observed by day:")
    else:
        header.append("Daily fares:")
    months: dict[str, list[str]] = {}
    for d in days:
        mark = ""
        if len(found) > 1 and d in lows:
            sources = [s for s, p in found.items() if p.get(d) == lows[d]]
            mark = "=" if len(sources) > 1 else sources[0][0]
        months.setdefault(f"{d:%Y-%m}", []).append(f"{d.day:02}={lows.get(d, '?')}{mark}")
    header.extend(month + " " + " ".join(cells) for month, cells in months.items())
    if "Alaska" in found:
        header.append("Alaska: baggage fees may apply.")
    if "Ryanair" in found:
        header.append("Ryanair published fares: taxes/fees not stated.")
    if "KAYAK" in found:
        header.append("KAYAK grid: taxes/fees not stated.")
    return "\n".join(header)
