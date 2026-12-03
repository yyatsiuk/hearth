"""Cities supported as multi-airport flight endpoints."""

import json
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.offers.availability.dom import text_content, walk
from hearth.offers.availability.offers import at

if TYPE_CHECKING:
    from hearth.engine.snapshot.model import Node


# Keep the actual airport on each offer. A return can use a different airport in the city.
_CITIES = {
    "BUE": ("Buenos Aires", ("AEP", "EZE")),
    "CHI": ("Chicago", ("ORD", "MDW")),
    "LON": ("London", ("LHR", "LGW", "LCY", "LTN", "STN", "SEN")),
    "MIL": ("Milan", ("MXP", "LIN", "BGY")),
    "NYC": ("New York", ("JFK", "LGA", "EWR")),
    "PAR": ("Paris", ("CDG", "ORY", "BVA")),
    "ROM": ("Rome", ("FCO", "CIA")),
    "TYO": ("Tokyo", ("HND", "NRT")),
    "WAS": ("Washington DC", ("DCA", "IAD", "BWI")),
}


def metro_code(value: str) -> str:
    key = value.casefold()
    if key in {"new york city", "washington", "washington, dc"}:
        key = "new york" if key.startswith("new york") else "washington dc"
    return next(
        (code for code, (name, _) in _CITIES.items() if key in (code.lower(), name.casefold())), ""
    )


def airports(code: str) -> tuple[str, ...]:
    return _CITIES.get(code.upper(), ("", (code.upper(),)))[1]


def search_place(code: str) -> str:
    return _CITIES.get(code.upper(), (code.upper(), ()))[0]


def metro_state(root: "Node", url: str) -> dict[str, str]:
    """Use only the active search, never a nearby-airport list or earlier search history."""
    match = re.fullmatch(
        r"/flights/([A-Z]{3})-([A-Z]{3})/(\d{4}-\d\d-\d\d)(?:/(\d{4}-\d\d-\d\d))?",
        urlsplit(url).path,
    )
    if not match:
        return {}
    o, d, depart, back = match.groups()
    route = [(o, d, depart)] + ([(d, o, back)] if back else [])
    script = next(
        (
            n
            for n in walk(root)
            if n.tag == "script"
            and n.attrs.get("id") == "jsonData_R9DataStorage"
            and n.attrs.get("type") == "application/json"
        ),
        None,
    )
    if script is None:
        return {}
    raw = text_content(script)
    if len(raw) > 3_000_000 or '"metroForCodes"' not in raw:
        return {}
    try:
        legs = at(json.loads(raw), "serverData", "FlightSearchStatus", "legs")
    except (ValueError, RecursionError):
        return {}
    return _matching_locations(legs, route)


def _matching_locations(legs: object, route: list[tuple[str, str, str]]) -> dict[str, str]:
    if not isinstance(legs, list) or len(legs) != len(route):
        return {}
    found: dict[str, str] = {}
    for leg, (origin, dest, day) in zip(legs, route, strict=True):
        if at(leg, "date") != day:
            return {}
        for field, code in (("origin", origin), ("destination", dest)):
            locs = at(leg, field, "locations")
            if (
                at(leg, field, "isNearby") is not False
                or not isinstance(locs, list)
                or len(locs) != 1
                or at(locs[0], "airportCode") != code
            ):
                return {}
            group = at(locs[0], "metroForCodes")
            if group is None:
                group = [code]
            if (
                not isinstance(group, list)
                or not 1 <= len(group) <= 20
                or not all(isinstance(x, str) and re.fullmatch("[A-Z]{3}", x) for x in group)
            ):
                return {}
            key = "travel_airports_" + code
            value = " ".join(sorted(set(group)))
            if key in found and found[key] != value:
                return {}
            found[key] = value
    return found


def selected_airports(code: str, meta: dict[str, str]) -> tuple[str, ...]:
    value = meta.get("travel_airports_" + code, code)
    return tuple(value.split()) if re.fullmatch(r"[A-Z]{3}(?: [A-Z]{3}){0,19}", value) else (code,)
