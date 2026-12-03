"""Buildings and their units across sites' address spellings.

Seen live on 2026-11-26 (addresses here invented): Zillow wrote "2840-2852 Wexmoor Ave E" for
the building Redfin wrote as "2852 Wexmoor Ave E", and listed "185 Tamsin St #461" beside the
building "185 Tamsin St".
A range joins one number inside it only when the building names also match; a unit is never
merged into a building, it is only placed under the one building at its exact street number.
"""

import re
from collections import defaultdict
from collections.abc import Sequence

from hearth.offers.cars.contracts import Row
from hearth.offers.homes.contracts import Home
from hearth.offers.homes.normalize import street_key

_NUMBER = re.compile(r"^\s*(\d+)(?:\s*-\s*(\d+))?\s+(\S.*)$")
type Street = tuple[int, int, str]


def _value(row: Row, field: str) -> str | None:
    found = next((c.value for c in row.claims if c.field == field), None)
    return found if isinstance(found, str) else None


def street(row: Row) -> Street | None:
    """The street number (or range) and the rest of the street, keyed."""
    match = _NUMBER.match(_value(row, "address") or "")
    if match is None:
        return None
    low, high = int(match[1]), int(match[2] or match[1])
    return (low, high, street_key(match[3])) if low <= high else None


def _name(row: Row) -> str | None:
    name = _value(row, "building")
    if not name:
        return None
    return re.sub(r"[^a-z0-9]", "", name.casefold().replace("&", " and "))


def _is_building(group: Sequence[Row]) -> bool:
    return not any(_value(row, "unit") for row in group)


def _zips(group: Sequence[Row]) -> set[str]:
    return {z for row in group if (z := _value(row, "zip"))}


def _names(group: Sequence[Row]) -> set[str]:
    return {n for row in group if (n := _name(row))}


def _contains(outer: Street, inner: Street) -> bool:
    return (
        outer[2] == inner[2]
        and outer[0] < outer[1]
        and outer[0] <= inner[0] == inner[1] <= outer[1]
    )


def merge_ranges(groups: list[list[Row]]) -> list[list[Row]]:
    """Join a building at one number into the one building whose range holds it and whose
    name and ZIP match; otherwise leave both apart."""
    streets = {i: street(group[0]) for i, group in enumerate(groups) if _is_building(group)}
    ranges = [i for i, s in streets.items() if s and s[0] < s[1]]
    into: dict[int, int] = {}
    for i, inner in streets.items():
        if inner is None or inner[0] != inner[1]:
            continue
        found = [
            j
            for j in ranges
            if (outer := streets[j])
            and _contains(outer, inner)
            and _zips(groups[i]) == _zips(groups[j])
            and _names(groups[i]) & _names(groups[j])
        ]
        if len(found) == 1:
            into[i] = found[0]
    merged: dict[int, list[Row]] = {i: list(g) for i, g in enumerate(groups) if i not in into}
    for i, j in into.items():
        merged[j] = merged[j] + groups[i]
    return list(merged.values())


def buildings(homes: Sequence[Home]) -> dict[str, str]:
    """Each unit's home key -> the home key of the one building at its exact street number."""
    by_street: dict[Street, list[Home]] = defaultdict(list)
    for home in homes:
        if _is_building(home.offers) and (found := street(home.offers[0])):
            by_street[found].append(home)
    placed: dict[str, str] = {}
    for home in homes:
        if _is_building(home.offers) or (found := street(home.offers[0])) is None:
            continue
        zips = _zips(home.offers)
        candidates = [
            b
            for b in by_street.get(found, ())
            if not zips or not _zips(b.offers) or _zips(b.offers) == zips
        ]
        if len(candidates) == 1:
            placed[home.key] = candidates[0].key
    return placed


def shown(homes: Sequence[Home], limit: int) -> list[tuple[Home, tuple[Home, ...]]]:
    """The homes a reply shows, in order: up to `limit` homes inside or near the bounds, each
    followed by the units placed under it. Homes outside the bounds are counted, not shown."""
    visible = [h for h in homes if h.status != "out"]
    keys = {h.key for h in visible}
    parents = {u: p for u, p in buildings(homes).items() if u in keys and p in keys}
    units: dict[str, list[Home]] = defaultdict(list)
    for home in visible:
        if home.key in parents:
            units[parents[home.key]].append(home)
    top = [h for h in visible if h.key not in parents][:limit]
    return [(home, tuple(units.get(home.key, ()))) for home in top]
