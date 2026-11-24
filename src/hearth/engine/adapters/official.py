"""Official record reads share the engine's admission, endpoint cool-down and capture replay."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from decimal import InvalidOperation
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit
from xml.etree.ElementTree import ParseError

import httpx

from hearth import __version__
from hearth.config import hearth_home
from hearth.engine.adapters import official_data as data
from hearth.engine.adapters import (
    official_listings,
    official_releases,
    official_sec,
    official_text,
    ownership,
    patents,
    research_access,
    research_data,
    scholarly,
)
from hearth.engine.adapters.common import document
from hearth.engine.adapters.cooldown import endpoint_host
from hearth.engine.adapters.official_text import Summary, excerpt
from hearth.engine.adapters.official_urls import NWS, Record, target
from hearth.engine.direct import RawResource
from hearth.host_pause import HostCooldown
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy import PolicyGate
from hearth.policy_files import policy_document
from hearth.request_budget import check_host_pause

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

_RESEARCH: dict[str, Callable[[Record, bytes], Summary]] = {
    "ep_search": patents.search,
    "ep_list": patents.publications,
    "ep_xml": patents.xml,
    "oa_work": scholarly.works,
    "oa_works": scholarly.works,
    "oa_author": scholarly.authors,
    "oa_authors": scholarly.authors,
    "preprints": scholarly.preprints,
    "book": research_data.book,
    "edition": research_data.book,
    "npm_search": research_data.npm_search,
    "ownership_xml": ownership.xml,
}
_PARSERS: dict[str, Callable[[Record, bytes], Summary]] = {
    **_RESEARCH,
    "trial": data.trial,
    "studies": official_listings.studies,
    "campaign": official_listings.campaign,
    "product_number": data.product,
    "products": official_listings.products,
    "grid": data.forecast,
    "zone": data.forecast,
    "vehicle": data.vehicle,
    "product": data.product,
    "forecast": data.forecast,
    "alerts": data.alerts,
    "bls": data.bls,
    "pubmed": official_text.pubmed,
    "treasury": official_text.treasury,
    "facts": official_sec.facts,
}
_RESOLVE: dict[str, Callable[[Record, bytes], Record]] = {
    "ep_publication": patents.resolve,
    "issuer": official_sec.issuer,
    "ownership_issuer": official_sec.issuer,
    "vehicle_search": official_listings.vehicle_search,
    "category": lambda _, body: official_listings.category_recall(body),
}
_IDENTIFIED = {
    "ownership",
    "ownership_xml",
    "ownership_issuer",
    "book",
    "edition",
    "sec",
    "issuer",
    "filing_index",
    "facts",
    "forecast",
    "grid",
    "zone",
    "alerts",
}


def _contact() -> str | None:
    # Only this explicit top-level TOML table. No ambient identity or environment lookup.
    config, _, _ = policy_document(hearth_home() / "config.toml", "home", required=False)
    section = config.get("official_sources", {})
    if isinstance(section, dict):
        address = section.get("contact")
        if address is None:
            return None
        if (
            isinstance(address, str)
            and len(address) <= 254
            and re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", address)
        ):
            return address
    raise ValueError("Expected an email address in [official_sources] contact")


def _bls_request(now: float) -> bool:
    # v1 allows 25 requests per IP per day. Reserve before dispatch; share across restarts.
    return _reserve("bls", now, 86400, 25)


def _reserve(service: str, now: float, window: int, limit: int) -> bool:
    try:
        path = hearth_home() / f"{service}-requests.sqlite3"
        with closing(sqlite3.connect(path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS requests (sent REAL NOT NULL)")
            db.execute("DELETE FROM requests WHERE sent <= ?", (now - window,))
            if db.execute("SELECT count(*) FROM requests").fetchone()[0] >= limit:
                return False
            db.execute("INSERT INTO requests VALUES (?)", (now,))
    except sqlite3.Error as exc:
        logging.getLogger(__name__).warning("%s request quota unavailable: %s", service, exc)
        return False
    return True


def _set_floor(ctx: FetchContext, record: Record) -> None:
    if isinstance(ctx.gate, PolicyGate):
        # Conservative local one per second where the publisher gives no numerical limit.
        floor = {
            "sec": 0.1,
            "issuer": 0.1,
            "filing_index": 0.1,
            "facts": 0.1,
            "pubmed": 1 / 3,
            "trial": 2.0,
            "studies": 2.0,
        }.get(record.kind, 1.0)
        ctx.gate.set_service_floor(record.endpoint, floor)


async def read(ctx: FetchContext, record: Record) -> str | None:
    if research_access.on_demand_only(record):
        return "research_ondemand"
    # A fetch may reserve quota or wait for a poll slot before reaching transport admission.
    if ctx.cooldown.remembered(endpoint_host(record.endpoint)) is None:
        check_host_pause(ctx.gate, record.endpoint, ctx.deadline)
    return await _read(ctx, record)


async def _read(ctx: FetchContext, record: Record) -> str | None:  # noqa: PLR0911
    from hearth.engine.adapters.fetch import AdapterEndpointError  # noqa: PLC0415 - fetch dispatch

    native_bls = record.kind == "bls" and urlsplit(ctx.url).hostname == "api.bls.gov"
    contact = _contact() if record.kind in _IDENTIFIED else None
    headers = {"User-Agent": f"hearth/{__version__}" + (f" ({contact})" if contact else "")}
    _set_floor(ctx, record)
    # Each reservation permits one 1 MB XML file under the 5 GB sliding weekly limit.
    if record.kind in {"ep_xml", "ep_publication"} and not await asyncio.to_thread(
        _reserve, "epo", time.time(), 7 * 86400, 5000
    ):
        return "official_ep_quota"
    if record.kind == "bls":
        reserved = await asyncio.to_thread(_bls_request, time.time())
        if native_bls:
            return await _native_bls(ctx, record, headers) if reserved else "official_bls_quota"
        if not reserved:
            return None
    try:
        host = urlsplit(record.endpoint).netloc
        poll = record.kind == "alerts" and ctx.cooldown.remembered(host) is None
        async with (
            ctx.cooldown.nws_alert_poll(ctx.deadline) if poll else nullcontext(True) as ready
        ):
            if not ready:
                return "official_poll_wait" if urlsplit(ctx.url).netloc == host else None
            raw = await ctx.fetch(
                record.endpoint,
                headers=headers,
                one_hop=True,
                max_bytes={
                    "facts": 16 * 1024 * 1024,
                    "filing_index": 16 * 1024 * 1024,
                    "ep_xml": 1_000_000,
                }.get(record.kind),
            )
        if resolve := _RESOLVE.get(record.kind):
            related = resolve(record, raw.body)
            if isinstance(ctx.gate, PolicyGate):
                ctx.gate.set_service_floor(
                    related.endpoint, 0.1 if record.kind == "issuer" else 1.0
                )
            raw = await ctx.fetch(
                related.endpoint,
                headers=headers,
                one_hop=True,
                max_bytes=1_000_000 if related.kind == "ep_xml" else None,
            )
        if record.kind in {"ownership", "ownership_issuer"}:
            issuer = related if record.kind == "ownership_issuer" else record
            await research_access.ownership_details(ctx, issuer, raw, headers)
        elif record.kind == "release" and record.key in {
            "/news.release/cpi.nr0.htm",
            "/news.release/cpi.t01.htm",
            "/cpi/latest-numbers.htm",
        }:
            # Table 5 names each observation month even when the current release lacks
            # a year-on-year comparison. A failed table read must still leave the release.
            await _cpi_companion(ctx, headers)
        if record.kind == "forecast":
            # Only the documented API endpoint, never an arbitrary URL from a response.
            forecast_url = data.obj(raw.body).get("properties")
            forecast_url = forecast_url.get("forecast") if isinstance(forecast_url, dict) else None
            if not isinstance(forecast_url, str) or not re.fullmatch(
                re.escape(NWS) + r"/gridpoints/[A-Z]{3}/\d+,\d+/forecast", forecast_url
            ):
                return None
            await ctx.fetch(forecast_url, headers=headers, one_hop=True)
    except AdapterEndpointError as exc:
        raw = exc.resource
        if raw.status in {404, 410} and record.kind not in research_access.API_ONLY:
            return None
        missing_contact = raw.status in {401, 403} and record.kind in _IDENTIFIED and not contact
        # A page read of the very same API URL would immediately repeat its refusal.
        same_host = urlsplit(ctx.url).hostname == urlsplit(record.endpoint).hostname
        if missing_contact or (raw.status == 429 and same_host):
            ctx.resources.append(
                replace(raw, url=record.endpoint, final_url=record.endpoint, body=b"", headers={})
            )
            return "official_contact" if missing_contact else "official_limited"
        raise
    return "official"


async def _native_bls(ctx: FetchContext, record: Record, headers: dict[str, str]) -> str:
    from hearth.engine.adapters.fetch import AdapterEndpointError  # noqa: PLC0415

    # Falling through to the original URL would issue a second, unreserved BLS request.
    try:
        async with asyncio.timeout(max(0, ctx.deadline - time.monotonic() - 0.1)):
            await ctx.fetch(record.endpoint, headers=headers, one_hop=True)
    except AdapterEndpointError as exc:
        ctx.resources.append(exc.resource)
    except HostCooldown:
        raise
    except (ValueError, OSError, httpx.HTTPError) as exc:
        logging.getLogger(__name__).info("BLS request failed: %s", type(exc).__name__)
        return "official_bls_unavailable"
    return "official"


async def _cpi_companion(ctx: FetchContext, headers: dict[str, str]) -> None:
    from hearth.engine.adapters.fetch import AdapterEndpointError  # noqa: PLC0415

    endpoint = official_releases.TABLE5
    if ctx.cooldown.remembered("www.bls.gov"):
        return
    if isinstance(ctx.gate, PolicyGate):
        ctx.gate.set_service_floor(endpoint, 1.0)
    try:
        async with asyncio.timeout(max(0, min(2.0, ctx.deadline - time.monotonic() - 0.2))):
            await ctx.fetch(endpoint, headers=headers, one_hop=True)
    except (AdapterEndpointError, OSError, httpx.HTTPError) as exc:
        logging.getLogger(__name__).info("CPI companion unavailable: %s", type(exc).__name__)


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


def _with_price_changes(summary: Summary, raw: RawResource) -> Summary:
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


def parse(url: str, resources: tuple[RawResource, ...], options: ScrapeOptions) -> Document:
    record = target(url)
    if record is None:
        raise ValueError("Unknown official source URL")
    resource = resources[-1]
    try:
        if resource.status != 200:
            raise ValueError("Publisher service did not return a record")
        source = record
        if resolve := _RESOLVE.get(record.kind):
            record = resolve(record, resources[0].body)
        if source.kind in {"ownership", "ownership_issuer"}:
            resource = resources[int(source.kind == "ownership_issuer")]
            form, limit = ownership.selection(url)
            summary = ownership.listing(
                record,
                resource.body,
                form,
                {r.url: r.body for r in resources if r.url.endswith(".xml")},
                limit,
            )
        elif record.kind == "sec":
            summary = official_sec.filings(record, resource.body, url)
        elif record.kind == "register":
            summary = data.register(record, resource.body, url)
        elif record.kind == "filing_index":
            accession = urlsplit(url).path.split("/")[-1].split("-index")[0]
            summary = official_sec.facts(record, resource.body, accession)
        elif record.kind == "label":
            version = dict(parse_qsl(urlsplit(url).query)).get("version")
            summary = official_text.label(record, resource.body, version)
        elif record.kind == "release":
            resource = resources[0]
            summary = official_releases.release(record, resource.body)
            if len(resources) > 1:
                summary = _with_price_changes(summary, resources[1])
        else:
            summary = _PARSERS[record.kind](record, resource.body)
        if source.kind == "category":
            summary = replace(
                summary,
                fields=(
                    f"CPSC category: {source.key} · [Recall notice]({record.key})",
                    *summary.fields,
                ),
            )
        if record.kind == "forecast":
            grid = data.obj(resources[0].body)["properties"]
            location = grid["relativeLocation"]["properties"]
            place = f"{location['city']}, {location['state']}"
            office = f"NWS forecast office {grid['gridId']} · grid {grid['gridX']},{grid['gridY']}"
            summary = Summary(
                f"NWS forecast near {place}", (office, *summary.fields), summary.outline
            )
    except (
        IndexError,
        TypeError,
        AttributeError,
        KeyError,
        ParseError,
        RecursionError,
        InvalidOperation,
        ValueError,
    ) as exc:
        return _parse_failure(url, record, resource, exc)
    return _dated_document(url, source, record, resource, summary, options)


def _dated_document(
    url: str,
    source: Record,
    record: Record,
    resource: RawResource,
    summary: Summary,
    options: ScrapeOptions,
) -> Document:
    if source.kind in _RESEARCH or source.kind in {
        "ep_publication",
        "ownership",
        "ownership_issuer",
    }:
        summary = replace(
            summary, fields=(f"As of {resource.fetched_at.date()} UTC", *summary.fields)
        )
    return _document(url, record, resource, summary, options)


def _parse_failure(url: str, record: Record, resource: RawResource, exc: Exception) -> Document:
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


def _document(
    url: str, record: Record, resource: RawResource, summary: Summary, options: ScrapeOptions
) -> Document:
    fields: list[str] = []
    for field in summary.fields:
        if sum(map(len, fields)) + len(field) > 4950 and record.kind != "ep_xml":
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
