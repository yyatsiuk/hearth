"""Map openFDA, USGS and ECB data addresses to the publisher's record. Other forms fall through.

docs/DESIGN.md section 6, Publisher records for evidence. Each is a documented public
interface read with a plain request and no key: openFDA's drug label and enforcement
endpoints, the USGS event service and the ECB data portal. Only the controls listed here
are records; any other parameter keeps the ordinary reading of the address.
"""

from __future__ import annotations

import json
import re

from hearth.engine.adapters import public_now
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
    if (
        path == "/drug/shortages.json"
        and q.keys() <= {"search", "sort", "limit"}
        and re.fullmatch(r"[1-9]\d?|100", q.get("limit", "1"))
        and q.get("sort", "update_date:desc") == "update_date:desc"
    ):
        return Record("fda_shortages", search, url)
    return None


def pubmed_search(path: str, q: dict[str, str], url: str) -> Record | None:
    """PubMed's E-utilities search as JSON; its first records' summaries are read with it."""
    if (
        path != "/entrez/eutils/esearch.fcgi"
        or q.get("db") != "pubmed"
        or q.get("retmode") != "json"
        or not q.keys() <= {"db", "term", "retmode", "sort", "retmax", "tool"}
        or not q.get("term", "").strip()
        or len(q["term"]) > 500
        or q.get("sort", "relevance") not in {"relevance", "pub_date"}
        or not re.fullmatch(r"[1-9]|1\d|20", q.get("retmax", "20"))
    ):
        return None
    return Record("pubmed_search", q["term"], url)


def esummary(body: bytes) -> str | None:
    """The summaries address for the PMIDs an esearch answer lists, or None for none."""
    ids = json.loads(body)["esearchresult"]["idlist"]
    if not ids or not all(isinstance(i, str) and i.isdigit() for i in ids):
        return None
    return (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&id="
        + ",".join(ids)
        + "&retmode=json&tool=hearth"
    )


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


_REGISTER_KEYS = {
    "conditions[agencies][]",
    "conditions[term]",
    "conditions[type][]",
    "conditions[publication_date][gte]",
    "conditions[publication_date][lte]",
    "order",
    "per_page",
}


def register_search(q: dict[str, str], url: str) -> Record | None:
    """The Federal Register's document search with an agency, a term or a date window."""
    if not q.keys() <= _REGISTER_KEYS or not q.keys() & {
        "conditions[agencies][]",
        "conditions[term]",
        "conditions[publication_date][gte]",
    }:
        return None
    dates = [q.get(f"conditions[publication_date][{k}]", "") for k in ("gte", "lte")]
    if not all(re.fullmatch(r"(?:\d{4}-\d{2}-\d{2})?", d) for d in dates):
        return None
    if not re.fullmatch(r"[1-9]\d?|1\d\d", q.get("per_page", "20")):
        return None
    return Record("fr_search", " to ".join(d for d in dates if d), url)


def github_release(_host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    """A repository's latest release (GitHub's newest published, non-draft, non-prerelease)."""
    match = re.fullmatch(r"/repos/([A-Za-z0-9][\w-]{0,38})/([\w.-]{1,100})/releases/latest", path)
    if match is None or q:
        return None
    return Record("gh_release", f"{match[1]}/{match[2]}", url)


def github(host: str, path: str, q: dict[str, str], url: str) -> Record | None:
    """GitHub's latest-release record, or its repository search by words."""
    if path == "/search/repositories":
        if not q.get("q", "").strip() or not q.keys() <= {"q", "sort", "order", "per_page"}:
            return None
        return Record("gh_search", q["q"], url)
    return github_release(host, path, q, url)


MATCHERS = {
    **public_now.MATCHERS,
    "api.github.com": github,
    "api.fda.gov": fda,
    "earthquake.usgs.gov": usgs,
    "data-api.ecb.europa.eu": ecb,
}
