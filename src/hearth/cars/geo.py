"""Offline US place and ZIP-area reference points for approximate listing distances."""

import gzip
import re
import unicodedata
from functools import cache, lru_cache
from importlib.resources import files
from math import asin, cos, radians, sin, sqrt
from pathlib import Path

# Public-domain 2025 Census Gazetteer files:
# https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/2025_Gaz_place_national.zip
# https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/2025_Gaz_zcta_national.zip
# Keep USPS, NAME (without the LSAD legal suffix) or GEOID (for ZCTAs), INTPTLAT and
# INTPTLONG to five decimals. INTPT is a Census internal point, a proxy for the centre.
# The table sits in the core, whose publisher records read it too (record_places.py).
_POINTS = Path(str(files("hearth") / "census_2025_points.tsv.gz"))
_LOCATION = re.compile(r"([^,]+),\s*([A-Za-z]{2})(?:,\s*(?:US|USA))?", re.IGNORECASE)
# The Gazetteer's place for listings that say Boise, ID is Boise City.
_PLACE_ALIASES = {("ID", "boise"): ("ID", "boise city")}
_EARTH_RADIUS_MI = 3958.7613
_Point = tuple[float, float]


def _place_name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


@cache
def _points() -> dict[tuple[str, str], _Point | None]:
    points: dict[tuple[str, str], _Point | None] = {}
    with gzip.open(_POINTS, "rt", encoding="utf-8") as data:
        next(data)  # provenance header
        for line in data:
            state, name, lat, lon = line.rstrip("\n").split("\t")
            key = state, _place_name(name)
            point = float(lat), float(lon)
            points[key] = None if key in points and points[key] != point else point
    return points


@lru_cache(maxsize=128)
def nearest_zip(place: str) -> str | None:
    match = _LOCATION.fullmatch(place.strip())
    if not match:
        return None
    key = match[2].upper(), _place_name(match[1])
    city = _points().get(_PLACE_ALIASES.get(key, key))
    if city is None:
        return None
    return min(
        (_distance(zip_point, city), zip_code)
        for (state, zip_code), zip_point in _points().items()
        if not state and zip_point is not None
    )[1]


def city_distance_mi(zip_code: str, location: str) -> float | None:
    """Approximate straight-line distance from a ZIP area to a stated city and state."""
    match = _LOCATION.fullmatch(location.strip())
    if match is None:
        return None
    origin = _points().get(("", zip_code))
    place = match[2].upper(), _place_name(match[1])
    city = _points().get(_PLACE_ALIASES.get(place, place))
    if origin is None or city is None:
        return None
    return _distance(origin, city)


def _distance(origin: _Point, city: _Point) -> float:
    lat1, lon1 = map(radians, origin)
    lat2, lon2 = map(radians, city)
    a = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * _EARTH_RADIUS_MI * asin(sqrt(min(1.0, a)))
