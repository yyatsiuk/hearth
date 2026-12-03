"""US places a question names, as coordinates from the Census table already in the repository.

The core ships the 2025 Census Gazetteer internal points of every US place
(`census_2025_points.tsv.gz`, public domain), which the car reader reads too. Publisher
records that take a point (an NWS forecast, a trials search by distance, an earthquake
query) read it here; nothing is sent to an outside geocoder. A place is named as "City, ST"
or "City, State" so that one of the 30-odd Bostons is not guessed; a state alone gives the
box around its places.
"""

from __future__ import annotations

import gzip
import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from importlib.resources import files

_TABLE = files("hearth") / "census_2025_points.tsv.gz"
STATES = {
    "alabama": "AL",
    "alaska": "AK",
    "arizona": "AZ",
    "arkansas": "AR",
    "california": "CA",
    "colorado": "CO",
    "connecticut": "CT",
    "delaware": "DE",
    "district of columbia": "DC",
    "florida": "FL",
    "georgia": "GA",
    "hawaii": "HI",
    "idaho": "ID",
    "illinois": "IL",
    "indiana": "IN",
    "iowa": "IA",
    "kansas": "KS",
    "kentucky": "KY",
    "louisiana": "LA",
    "maine": "ME",
    "maryland": "MD",
    "massachusetts": "MA",
    "michigan": "MI",
    "minnesota": "MN",
    "mississippi": "MS",
    "missouri": "MO",
    "montana": "MT",
    "nebraska": "NE",
    "nevada": "NV",
    "new hampshire": "NH",
    "new jersey": "NJ",
    "new mexico": "NM",
    "new york": "NY",
    "north carolina": "NC",
    "north dakota": "ND",
    "ohio": "OH",
    "oklahoma": "OK",
    "oregon": "OR",
    "pennsylvania": "PA",
    "puerto rico": "PR",
    "rhode island": "RI",
    "south carolina": "SC",
    "south dakota": "SD",
    "tennessee": "TN",
    "texas": "TX",
    "utah": "UT",
    "vermont": "VT",
    "virginia": "VA",
    "washington": "WA",
    "west virginia": "WV",
    "wisconsin": "WI",
    "wyoming": "WY",
}
_CODES = frozenset(STATES.values())
_STATE_NAMES = "|".join(sorted(STATES, key=len, reverse=True))
# Up to four capitalised words before ", ST" or ", State": "South Lake Tahoe, CA".
# The comma may be left out before a state code in capitals: "near Boston MA" (health
# run, 2026-11-26).
_NAMED = re.compile(
    r"((?:[A-Z][\w.'\u2019-]*\s+){0,3}[A-Z][\w.'\u2019-]*)"
    r"(?:,\s*(?:([A-Z]{2})\b|(" + _STATE_NAMES + r")\b)|\s+((?-i:[A-Z]{2}))\b)",
    re.I,
)
# A point written out: "(38.94, -119.99)", with a typographic minus too.
_POINT = re.compile(r"(?<![\d.])(-?\d{1,2}\.\d{1,6})\s*,\s*([-\u2212]?\d{1,3}\.\d{1,6})(?![\d.])")
_STATE = re.compile(
    r"\b(?:in|across|of|for)\s+(?:the\s+state\s+of\s+)?(" + _STATE_NAMES + r")\b", re.I
)
# A box padded by about 30 km past the outermost places, so border towns stay inside.
_PAD = 0.3


@dataclass(frozen=True, slots=True)
class Place:
    label: str
    lat: float
    lon: float


def _name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


@cache
def _points() -> dict[tuple[str, str], tuple[float, float] | None]:
    points: dict[tuple[str, str], tuple[float, float] | None] = {}
    with gzip.open(str(_TABLE), "rt", encoding="utf-8") as data:
        next(data)  # provenance header
        for line in data:
            state, name, lat, lon = line.rstrip("\n").split("\t")
            if not state:
                continue  # a ZIP area, not a place
            key = state, _name(name)
            point = float(lat), float(lon)
            # Two places of one name in one state name neither of them.
            points[key] = None if key in points and points[key] != point else point
    return points


@cache
def state_box(code: str) -> tuple[float, float, float, float] | None:
    """Minimum and maximum latitude, then longitude, around a state's places."""
    found = [p for (state, _), p in _points().items() if state == code and p is not None]
    if not found:
        return None
    lats, lons = [p[0] for p in found], [p[1] for p in found]
    return (
        round(min(lats) - _PAD, 2),
        round(max(lats) + _PAD, 2),
        round(min(lons) - _PAD, 2),
        round(max(lons) + _PAD, 2),
    )


def place(question: str) -> Place | None:
    """The first "City, ST" or "City, State" in the question that the table knows."""
    for match in _NAMED.finditer(question):
        given = match[2] or match[4]
        code = given.upper() if given else STATES[_name(match[3])]
        if given and (given != given.upper() or code not in _CODES):
            continue  # "Portland, or" is not Oregon
        words = match[1].split()
        # The longest run of words ending at the comma that names a place there.
        for start in range(len(words)):
            name = " ".join(words[start:])
            if point := _points().get((code, _name(name))):
                return Place(f"{name}, {code}", *point)
    return None


def places(question: str) -> tuple[Place, ...]:
    """Every "City, ST" or "City, State" in the question the table knows, in order."""
    found: list[Place] = []
    for match in _NAMED.finditer(question):
        if (one := place(match[0])) and one not in found:
            found.append(one)
    return tuple(found)


def states(question: str) -> tuple[str, ...]:
    """Every US state named in full, in order (codes), whatever word precedes it."""
    names = re.finditer(r"\b(" + _STATE_NAMES + r")\b", question, re.I)
    return tuple(dict.fromkeys(STATES[_name(m[1])] for m in names))


def point(question: str) -> Place | None:
    """Coordinates written in the question, within the bounds of a latitude and longitude."""
    match = _POINT.search(question)
    if match is None:
        return None
    lat, lon = float(match[1]), float(match[2].replace("\u2212", "-"))
    if abs(lat) > 90 or abs(lon) > 180:
        return None
    return Place(f"{lat:g}, {lon:g}", lat, lon)


def state(question: str) -> str | None:
    """A US state named in full after "in", "across", "of" or "for"."""
    match = _STATE.search(question)
    return STATES[_name(match[1])] if match else None


def state_name(code: str) -> str:
    return next(name.title() for name, c in STATES.items() if c == code)
