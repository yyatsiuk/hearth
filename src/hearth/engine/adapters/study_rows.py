"""One ClinicalTrials.gov study as a row: id, title, phase, sponsor, status, last update, and
the site nearest the point a search asked about.

docs/DESIGN.md section 6, Publisher records for evidence. A tester asked for five trials near
Boston "with the trial identifier, title, phase, sponsor, site and the date the record was
last updated"; the rows read from the API left out the update date and the sites, and the
list view had no phase, sponsor or site (health run, 2026-11-26, task H1).
"""

from __future__ import annotations

import re
from math import asin, cos, radians, sin, sqrt
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from hearth.engine.adapters.official_text import excerpt

_EARTH_MI = 3958.76
_POINT = re.compile(r"distance\((-?[\d.]+),(-?[\d.]+),\d+(?:mi|km)\)")


def asked_point(endpoint: str) -> tuple[float, float] | None:
    """The point of a search by distance (`filter.geo=distance(lat,lon,50mi)`)."""
    geo = dict(parse_qsl(urlsplit(endpoint).query)).get("filter.geo", "")
    match = _POINT.fullmatch(geo)
    return (float(match[1]), float(match[2])) if match else None


def _miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 2 * _EARTH_MI * asin(sqrt(min(1.0, h)))


def _phase(design: dict[str, Any]) -> str:
    phases = [p for p in design.get("phases", []) if p != "NA"]
    if not phases:
        return "no phase" if design.get("phases") else ""
    numbers = [p.removeprefix("EARLY_").removeprefix("PHASE") for p in phases]
    return "Phase " + "/".join(numbers)


def _site(locations: list[dict[str, Any]], point: tuple[float, float]) -> str:
    placed = [
        (_miles(point, (g["lat"], g["lon"])), loc)
        for loc in locations
        if isinstance(g := loc.get("geoPoint"), dict) and "lat" in g and "lon" in g
    ]
    if not placed:
        return ""
    distance, loc = min(placed, key=lambda item: item[0])
    where = ", ".join(filter(None, (loc.get("facility"), loc.get("city"), loc.get("state"))))
    status = f" ({loc['status']})" if loc.get("status") else ""
    return f"Nearest site: {where}{status}, {distance:.0f} mi"


def row(study: dict[str, Any], point: tuple[float, float] | None) -> str:
    p = study["protocolSection"]
    ident, status = p["identificationModule"], p["statusModule"]
    nct = ident["nctId"]
    if not re.fullmatch(r"NCT\d{8}", nct):
        raise ValueError("Invalid study ID")
    sponsor = p.get("sponsorCollaboratorsModule", {}).get("leadSponsor", {}).get("name", "")
    posted = status.get("lastUpdatePostDateStruct", {}).get("date", "")
    head = " · ".join(
        filter(
            None,
            (
                f"[{nct}](https://clinicaltrials.gov/study/{nct})",
                ident["briefTitle"],
                _phase(p.get("designModule", {})),
                sponsor,
                status["overallStatus"],
                f"last update posted {posted}" if posted else "",
            ),
        )
    )
    lines = [head]
    locations = p.get("contactsLocationsModule", {}).get("locations", [])
    if point and (site := _site(locations, point)):
        lines.append(site)
    if condition := ", ".join(p.get("conditionsModule", {}).get("conditions", [])):
        lines.append("Conditions: " + excerpt(condition, 120))
    return "\n".join(lines)
