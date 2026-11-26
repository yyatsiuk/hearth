"""Map openFDA, USGS and ECB data addresses to the publisher's record. Other forms fall through.

docs/DESIGN.md section 6, Publisher records for evidence. Each is a documented public
interface read with a plain request and no key: openFDA's drug label and enforcement
endpoints, the USGS event service and the ECB data portal. Only the controls listed here
are records; any other parameter keeps the ordinary reading of the address.
"""

from __future__ import annotations

import re

from hearth.engine.adapters.official_queries import Record

_DAY = r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?"
_NUMBER = r"-?\d{1,3}(?:\.\d{1,6})?"
_QUAKE_CONTROLS = {
    "starttime": _DAY,
    "endtime": _DAY,
    "minmagnitude": r"\d(?:\.\d{1,2})?",
    "maxmagnitude": r"\d{1,2}(?:\.\d{1,2})?",
    "minlatitude": _NUMBER,
    "maxlatitude": _NUMBER,
    "minlongitude": _NUMBER,
    "maxlongitude": _NUMBER,
    "latitude": _NUMBER,
    "longitude": _NUMBER,
    "maxradiuskm": r"\d{1,5}(?:\.\d{1,3})?",
    "orderby": r"time|time-asc|magnitude|magnitude-asc",
    "limit": r"[1-9]\d{0,3}",
}
_SERIES = re.compile(r"/service/data/EXR/(D\.[A-Z]{3}(?:\+[A-Z]{3}){0,5}\.EUR\.SP00\.A)")


def fda(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    """One drug label, newest first by effective date; or drug recall reports by report date."""
    search = q.get("search", "")
    if not search.strip() or len(search) > 600:
        return None
    if (
        path == "/drug/label.json"
        and q.keys() <= {"search", "sort", "limit"}
        and q.get("limit") == "1"
        and q.get("sort", "effective_time:desc") == "effective_time:desc"
    ):
        return Record("fda_label", search, url)
    if (
        path == "/drug/enforcement.json"
        and q.keys() <= {"search", "sort", "limit"}
        and re.fullmatch(r"[1-9]\d?|100", q.get("limit", "1"))
        and q.get("sort", "report_date:desc") == "report_date:desc"
    ):
        return Record("fda_recalls", search, url)
    return None


def usgs(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    """The event service's GeoJSON answer for a time window and an area."""
    if path != "/fdsnws/event/1/query" or q.get("format") != "geojson" or "starttime" not in q:
        return None
    controls = {k: v for k, v in q.items() if k != "format"}
    if not all(
        (pattern := _QUAKE_CONTROLS.get(key)) and re.fullmatch(pattern, value)
        for key, value in controls.items()
    ):
        return None
    return Record("quakes", q["starttime"], url)


def ecb(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    """The ECB's daily euro reference rates for up to six currencies, as SDMX JSON."""
    match = _SERIES.fullmatch(path)
    if (
        match is None
        or q.get("format") != "jsondata"
        or not q.keys() <= {"format", "lastNObservations", "startPeriod", "endPeriod"}
        or not re.fullmatch(r"[1-9]\d?", q.get("lastNObservations", "2"))
    ):
        return None
    return Record("ecb_rates", match[1], url)


MATCHERS = {
    "api.fda.gov": fda,
    "earthquake.usgs.gov": usgs,
    "data-api.ecb.europa.eu": ecb,
}
