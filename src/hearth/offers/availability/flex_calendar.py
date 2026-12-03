"""KAYAK's public seven-day grid. Column numbers bind date headings to displayed prices."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from hearth.offers.availability.dom import painted_card, shown_branches, text_content, walk
from hearth.offers.availability.flight_state import completed_search
from hearth.offers.availability.google import visible
from hearth.offers.availability.offers import at

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node

_PATH = re.compile(r"/flights/([A-Z]{3})-([A-Z]{3})/(\d{4}-\d\d-\d\d)-flexible-3days")
_GRID = "Flex dates price grid. Columns are departure dates, rows are return dates."


def _search_matches(root: Node, origin: str, dest: str, center: str) -> bool:
    scripts = [
        n
        for n in walk(root)
        if n.tag == "script"
        and n.attrs.get("id") == "jsonData_R9DataStorage"
        and n.attrs.get("type") == "application/json"
    ]
    if len(scripts) != 1:
        return False
    raw = text_content(scripts[0])
    if len(raw) > 3_000_000:
        return False
    try:
        state = at(json.loads(raw), "serverData", "FlightSearchStatus")
    except (ValueError, RecursionError):
        return False
    return _active_leg(state, origin, dest, center)


def _active_leg(state: object, origin: str, dest: str, center: str) -> bool:
    legs = at(state, "legs")
    if (
        at(state, "tripType") != "oneway"
        or at(state, "isUsingFlexDates") is not True
        or at(state, "travelers")
        != {
            "adults": 1,
            "seniors": 0,
            "students": 0,
            "youth": 0,
            "child": 0,
            "seatInfant": 0,
            "lapInfant": 0,
            "childAges": [],
        }
        or not isinstance(legs, list)
        or len(legs) != 1
    ):
        return False
    leg = legs[0]
    if at(leg, "date") != center or at(leg, "flexDate") != "THREE_DAYS_BEFORE_AFTER":
        return False
    for key, code in (("origin", origin), ("destination", dest)):
        places = at(leg, key, "locations")
        if (
            at(leg, key, "isNearby") is not False
            or not isinstance(places, list)
            or len(places) != 1
            or at(places[0], "airportCode") != code
        ):
            return False
    return True


def _columns(row: Node, role: str) -> list[Node]:
    cells = [n for n in row.children if n.attrs.get("role") == role and visible(n)]
    if [n.attrs.get("aria-colindex") for n in cells] != list("1234567"):
        return []
    return cells


def flex_state(root: Node, url: str) -> str:
    nodes = tuple(walk(root))
    if not any(
        n.attrs.get("id") == "hiddenAlertContainer" and text_content(n).strip() == "Results ready."
        for n in nodes
    ):
        return ""
    return _displayed_grid(root, url)


def _displayed_grid(root: Node, url: str) -> str:
    u = urlsplit(url)
    route = _PATH.fullmatch(u.path)
    if not route or parse_qs(u.query).get("currency") != ["USD"]:
        return ""
    grids = [
        n
        for n in shown_branches(root)
        if n.attrs.get("role") == "grid" and n.attrs.get("aria-label") == _GRID and visible(n)
    ]
    if len(grids) != 1 or not _search_matches(root, *route.groups()):
        return ""
    displayed = painted_card(grids[0])
    return _grid_prices(displayed, route[3]) if displayed else ""


def _grid_prices(grid: Node, center: str) -> str:
    # These rows use display:contents. Their visible column headers and cells own the geometry.
    rows = [n for n in grid.children if n.attrs.get("role") == "row"]
    if [n.attrs.get("aria-rowindex") for n in rows] != ["1", "2"]:
        return ""
    labels, cells = _columns(rows[0], "columnheader"), _columns(rows[1], "gridcell")
    try:
        middle = date.fromisoformat(center)
        days = [middle + timedelta(days=i) for i in range(-3, 4)]
    except (ValueError, OverflowError):
        return ""
    if len(labels) != 7 or len(cells) != 7:
        return ""
    result = {}
    for d, label, cell in zip(days, labels, cells, strict=True):
        identifier = "ffdg_" + d.strftime("%Y%m%d")
        if (
            text_content(label).strip() != d.strftime("%a, %b ") + str(d.day)
            or cell.attrs.get("id") != identifier
            or cell.attrs.get("aria-labelledby", "").split() != [label.attrs.get("id"), identifier]
        ):
            return ""
        if cell.attrs.get("aria-disabled") == "true" or "disabled" in cell.attrs:
            continue
        prices = [
            n.text.strip() for n in walk(cell) if n.tag == "#text" and visible(n) and n.text.strip()
        ]
        if len(prices) == 1 and re.fullmatch(
            r"\$(?:[1-9]\d{0,5}|[1-9]\d{0,2},\d{3})(?:\.\d\d)?", prices[0]
        ):
            result[str(d)] = prices[0][1:].replace(",", "")
    return json.dumps(result, separators=(",", ":")) if result else ""


def poll_grid(root: Node, url: str, response: object) -> str:
    """The alert can stay at 25% after the final poll. Join each displayed day to that poll."""
    entries = at(response, "flexMatrix", "flexMatrixData", "matrixEntries")
    if not isinstance(entries, dict) or not completed_search(response, url):
        return ""
    visible_prices = _displayed_grid(root, url)
    if not visible_prices:
        return ""
    confirmed = {}
    for day, price in json.loads(visible_prices).items():
        key = day.replace("-", "")
        entry = entries.get(key)
        amount = at(entry, "price", "price")
        if (
            at(entry, "departFilterValue") == key
            and at(entry, "disabled") is False
            and at(entry, "placeholder") is False
            and at(entry, "price", "currency") == "USD"
            and type(amount) in (int, float)
            and Decimal(str(amount)) == Decimal(price)
        ):
            confirmed[day] = price
    return json.dumps(confirmed, separators=(",", ":")) if confirmed else ""
