"""Shared official-record rendering and endpoint failure documents."""

import logging
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlsplit

from hearth.cache.freshness import RECORD_TTL
from hearth.engine.adapters import official_releases, research_access
from hearth.engine.adapters.common import document
from hearth.engine.adapters.official_data import obj
from hearth.engine.adapters.official_text import FIELD_CHARS, Summary, excerpt
from hearth.engine.adapters.official_urls import Record
from hearth.engine.direct.client import RawResource
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.request_context import original_redirect

# A quote moves by the second during trading; calendars and insider filings change daily.
# An earthquake list grows by the minute; reference rates and recall reports once a day.
_MARKET_TTL = {
    "nasdaq_quote": 60,
    "nasdaq_earnings": 3600,
    "sec_insiders": 3600,
    "quakes": 300,
    "ecb_rates": 3600,
    "fda_recalls": 3600,
    "fda_shortages": 3600,
    "pubmed_search": 3600,
    "gh_release": 3600,
    "scoreboard": 60,
    "pmms": 3600,
    "fed_range": 3600,
    "fomc": 3600,
    "fr_search": 3600,
    "gh_search": 3600,
}
# Records read whole: a patent's XML, and a drug label whose sections a question picks from.
_UNCAPPED = {"ep_xml", "fda_label"}


def refusal(url: str, raw: RawResource, *, contact: bool) -> Document:
    advice = (
        "Configure [official_sources] contact with your email address and request a fresh read."
        if contact
        else (
            "Wait for the service's rate limit to clear."
            if raw.status == 429
            else "The publisher declined this API request."
        )
    )
    evidence = f"The official service returned HTTP {raw.status}."
    return Document(
        url=url,
        final_url=url,
        status="blocked",
        tier="adapter",
        http_status=raw.status,
        content_type="adapter",
        fetched_at=raw.fetched_at,
        block=BlockInfo(kind="http_" + str(raw.status), evidence=evidence, suggestion=advice),
    )


def bls_failure(url: str, *, quota: bool) -> Document:
    return Document(
        url=url,
        final_url=url,
        tier="adapter",
        status="error",
        content_type="adapter",
        error=(
            "The local BLS daily request allowance is unavailable. Try later."
            if quota
            else "The BLS service could not be read. Try later."
        ),
        fetched_at=datetime.now(UTC),
    )


def with_price_changes(summary: Summary, raw: RawResource) -> Summary:
    try:
        changes = official_releases.price_changes(raw.body)
    except (IndexError, KeyError, TypeError, ValueError):
        return summary
    # Keep the newest row and latest published value across any gap in observations.
    latest = changes.annual[0]
    available = next((v for v in changes.annual if "unavailable" not in v), latest)
    quoted = tuple(dict.fromkeys((latest, available)))
    table = f"[BLS CPI Table 5]({raw.url})"
    return replace(summary, fields=(*summary.fields[:1], table, *quoted, *summary.fields[1:]))


def with_source_context(
    summary: Summary, source: Record, record: Record, first: RawResource
) -> Summary:
    if source.kind == "category":
        summary = replace(
            summary,
            fields=(
                f"CPSC category: {source.key} · [Recall notice]({record.key})",
                *summary.fields,
            ),
        )
    if record.kind == "forecast":
        grid = obj(first.body)["properties"]
        location = grid["relativeLocation"]["properties"]
        place = f"{location['city']}, {location['state']}"
        office = f"NWS forecast office {grid['gridId']} · grid {grid['gridX']},{grid['gridY']}"
        summary = Summary(f"NWS forecast near {place}", (office, *summary.fields), summary.outline)
    return summary


def parse_failure(url: str, record: Record, resource: RawResource, exc: Exception) -> Document:
    if record.kind == "bls" and urlsplit(url).hostname == "api.bls.gov":
        if resource.status == 429:
            return refusal(url, resource, contact=False)
        return Document(
            url=url,
            final_url=url,
            status="not_found" if resource.status in {404, 410} else "error",
            tier="adapter",
            error=f"BLS series unavailable (HTTP {resource.status}).",
            http_status=resource.status,
            fetched_at=resource.fetched_at,
        )
    if record.kind in research_access.API_ONLY:
        logging.getLogger(__name__).info(
            "Incomplete %s payload: %s", record.kind, type(exc).__name__
        )
        return Document(
            url=url,
            final_url=url,
            tier="adapter",
            status="error",
            fetched_at=resource.fetched_at,
            error="The publisher API returned an incomplete or mismatched record.",
        )
    raise ValueError("Official service returned an incomplete record") from exc


def render(
    url: str, record: Record, resource: RawResource, summary: Summary, options: ScrapeOptions
) -> Document:
    fields: list[str] = []
    complete = record.kind == "vehicle" and original_redirect.get() is not None
    for field in summary.fields:
        if (
            sum(map(len, fields)) + len(field) > FIELD_CHARS
            and record.kind not in _UNCAPPED
            and not complete
        ):
            fields.append("Additional fields omitted.")
            break
        fields.append(field)
    title = excerpt(summary.title, 280)
    outline = excerpt(", ".join(summary.outline), 480)
    # The input already carries the full SELECT and literals; repeating it can cost 350 tokens.
    link = (
        "https://data.epo.org/linked-data/sparql-query"
        if record.kind == "ep_search"
        else resource.url
    )
    md = "\n\n".join(
        [f"# {title}", *fields, f"Record outline: {outline}", f"[Publisher data]({link})"]
    )
    doc = document(url, title, md, options)
    if limit := _MARKET_TTL.get(record.kind):
        return doc.model_copy(update={"meta": {**doc.meta, RECORD_TTL: str(limit)}})
    if record.kind in {"forecast", "grid", "zone", "alerts"}:
        return doc.model_copy(
            update={
                "meta": {
                    **doc.meta,
                    "official_weather": "alerts" if record.kind == "alerts" else "forecast",
                }
            }
        )
    return doc
