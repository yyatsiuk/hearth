"""Translate public search controls only when every supplied field has a native equivalent."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlencode


@dataclass(frozen=True, slots=True)
class Record:
    kind: str
    key: str
    endpoint: str


@dataclass(frozen=True)
class Summary:
    title: str
    fields: tuple[str, ...]
    outline: tuple[str, ...]


def studies(path: str, query: dict[str, str]) -> str | None:
    names = {
        "cond": "query.cond",
        "intr": "query.intr",
        "term": "query.term",
    }
    if path == "/search" and query.keys() <= names.keys():
        query = {names[k]: v for k, v in query.items()}
    elif path != "/api/v2/studies":
        return None
    filters = {
        *names.values(),
        "query.locn",
        "query.titles",
        "query.id",
        "query.spons",
        "query.lead",
        "filter.overallStatus",
        "filter.ids",
        "filter.geo",
    }
    if "fields" in query:
        fields = set(query["fields"].split(","))
        if (
            not {"NCTId", "BriefTitle", "OverallStatus"}
            <= fields
            <= {
                "NCTId",
                "BriefTitle",
                "OverallStatus",
                "LastUpdatePostDate",
                "Condition",
                "InterventionName",
                "Phase",
                "LeadSponsorName",
                "LocationFacility",
                "LocationCity",
                "LocationState",
                "LocationStatus",
                "LocationGeoPoint",
            }
        ):
            return None
    if not (filters & query.keys()) or query.keys() - (
        filters | {"fields", "format", "pageSize", "countTotal", "sort", "pageToken", "aggFilters"}
    ):
        return None
    # A distance from a point, as the registry's own "near" search: distance(lat,lon,50mi);
    # and the registry's own facets, such as its age groups: aggFilters=ages:adult.
    geo = query.get("filter.geo", "distance(0,0,1mi)")
    facets = query.get("aggFilters", "")
    if not re.fullmatch(
        r"distance\(-?\d{1,2}(?:\.\d+)?,-?\d{1,3}(?:\.\d+)?,\d{1,4}(?:mi|km)\)", geo
    ) or not re.fullmatch(r"(?:[a-z]+:[a-z0-9 ]+(?:,|$))*", facets):
        return None
    if (
        any(not v.strip() or len(v) > 1500 for v in query.values())
        or query.get("format", "json") != "json"
        or query.get("countTotal", "false") not in {"true", "false"}
        or not re.fullmatch(r"[1-9]\d{0,2}|1000", query.get("pageSize", "10"))
    ):
        return None
    return "https://clinicaltrials.gov/api/v2/studies?" + urlencode(query)


def company_query(path: str, q: dict[str, str]) -> str | None:
    """Exact current issuer name/ticker. Historical, insider-only and paged searches stay pages."""
    if path == "/edgar/browse" and q.keys() <= {"CIK", "owner"}:
        name = q.get("CIK", "")
    elif (
        path == "/cgi-bin/browse-edgar"
        and q.get("action") == "getcompany"
        and q.keys() <= {"action", "company", "CIK", "type", "owner"}
        and ("company" in q) != ("CIK" in q)
    ):
        name = q.get("company") or q.get("CIK", "")
    else:
        return None
    form = q.get("type", "")
    if q.get("owner", "include") not in {"include", "exclude"} or (
        form and not re.fullmatch(r"[A-Z\d][A-Z\d /-]{0,20}", form)
    ):
        return None
    if not re.fullmatch(r"[\w .,&'()-]{1,100}", name) or not name.strip():
        return None
    return name.strip()
