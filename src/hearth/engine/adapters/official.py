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
from decimal import InvalidOperation
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlsplit
from xml.etree.ElementTree import ParseError

import httpx

from hearth import __version__
from hearth.cache.maintenance import private_database
from hearth.config import hearth_home
from hearth.config.policy_files import policy_document
from hearth.engine.adapters import (
    finance_urls,
    insiders,
    nasdaq,
    official_listings,
    official_register,
    official_releases,
    official_sec,
    official_text,
    ownership,
    patents,
    public_lists,
    public_now,
    public_records,
    public_views,
    research_access,
    research_data,
    scholarly,
)
from hearth.engine.adapters import official_data as data
from hearth.engine.adapters.cooldown import endpoint_host
from hearth.engine.adapters.official_output import parse_failure, render, with_price_changes
from hearth.engine.adapters.official_text import Summary
from hearth.engine.adapters.official_urls import NWS, Record, target
from hearth.engine.direct.client import RawResource
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.reading.request_budget import check_host_pause, lost_to_deadline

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
    "nasdaq_earnings": nasdaq.calendar,
    "sec_insiders": insiders.report,
    "fda_label": public_views.label,
    "fda_recalls": public_views.recalls,
    "quakes": public_views.quakes,
    "ecb_rates": public_views.rates,
    "fda_shortages": public_lists.shortages,
    "gh_release": public_lists.release,
    "fr_search": public_lists.register_search,
    "gh_search": public_lists.repositories,
    **public_now.PARSERS,
}
# openFDA answers a search that matches nothing with HTTP 404 and NOT_FOUND: a record.
_OPENFDA = {"fda_label", "fda_recalls", "fda_shortages"}
_RESOLVE: dict[str, Callable[[Record, bytes], Record]] = {
    "ep_publication": patents.resolve,
    "issuer": official_sec.issuer,
    "ownership_issuer": official_sec.issuer,
    "vehicle_search": official_listings.vehicle_search,
    "category": lambda _, body: official_listings.category_recall(body),
    "sec_insiders_ticker": insiders.resolve,
}


def _release(record: Record, first: RawResource, table: RawResource | None) -> Summary:
    summary = official_releases.release(record, first.body)
    return with_price_changes(summary, table) if table else summary


# A record read with one companion request: the record first, the companion if it answered.
_PAIRED: dict[str, Callable[[Record, RawResource, RawResource | None], Summary]] = {
    "release": _release,
    "nasdaq_quote": nasdaq.quote,
    "pubmed_search": public_lists.pubmed,
    **public_now.PAIRED,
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
        path = private_database(hearth_home() / f"{service}-requests.sqlite3")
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
            "sec_insiders": 0.1,
            "sec_insiders_ticker": 0.1,
            "pubmed": 1 / 3,
            "pubmed_search": 1 / 3,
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
        related = record
        if resolve := _RESOLVE.get(record.kind):
            related = resolve(record, raw.body)
            if isinstance(ctx.gate, PolicyGate):
                ctx.gate.set_service_floor(
                    related.endpoint,
                    0.1 if record.kind in {"issuer", "sec_insiders_ticker"} else 1.0,
                )
            raw = await ctx.fetch(
                related.endpoint,
                headers=headers,
                one_hop=True,
                max_bytes=1_000_000 if related.kind == "ep_xml" else None,
            )
        if not await _follow_up(ctx, record, related, raw, headers):
            return None
    except AdapterEndpointError as exc:
        raw = exc.resource
        if record.kind in _OPENFDA and public_lists.openfda_empty(raw):
            ctx.resources.append(raw)
            return "official"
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


async def _follow_up(
    ctx: FetchContext, record: Record, related: Record, raw: RawResource, headers: dict[str, str]
) -> bool:
    """The record's further requests, as its own page makes them. False: no usable record."""
    if record.kind in {"ownership", "ownership_issuer"}:
        await research_access.ownership_details(ctx, related, raw, headers)
    elif record.kind == "release" and record.key in {
        "/news.release/cpi.nr0.htm",
        "/news.release/cpi.t01.htm",
        "/cpi/latest-numbers.htm",
    }:
        # Table 5 names each observation month even when the current release lacks
        # a year-on-year comparison. A failed table read must still leave the release.
        await _companion(ctx, official_releases.TABLE5, headers, "CPI companion")
    elif record.kind == "register":
        await official_register.fetch_body(ctx, record, raw, headers)
    elif record.kind == "nasdaq_quote":
        # The quote page's second request; a failure leaves the last sale readable.
        await _companion(ctx, finance_urls.summary_url(record), headers, "Quote summary")
    elif record.kind == "forecast":
        return await _forecast(ctx, raw, headers)
    elif record.kind == "fed_range":
        # The calendar says which meeting last kept the range the table shows.
        await _companion(ctx, public_now.FOMC_CALENDAR, headers, "FOMC calendar")
    elif record.kind == "pubmed_search" and (summaries := public_records.esummary(raw.body)):
        # The search lists PMIDs only; their titles, journals and dates are a second read.
        await _companion(ctx, summaries, headers, "PubMed summaries")
    return True


async def _forecast(ctx: FetchContext, raw: RawResource, headers: dict[str, str]) -> bool:
    # Only the documented API endpoint, never an arbitrary URL from a response.
    forecast_url = data.obj(raw.body).get("properties")
    forecast_url = forecast_url.get("forecast") if isinstance(forecast_url, dict) else None
    if not isinstance(forecast_url, str) or not re.fullmatch(
        re.escape(NWS) + r"/gridpoints/[A-Z]{3}/\d+,\d+/forecast", forecast_url
    ):
        return False
    await ctx.fetch(forecast_url, headers=headers, one_hop=True)
    return True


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


async def _companion(ctx: FetchContext, endpoint: str, headers: dict[str, str], name: str) -> None:
    from hearth.engine.adapters.fetch import AdapterEndpointError  # noqa: PLC0415

    if ctx.cooldown.remembered(endpoint_host(endpoint)):
        return
    if isinstance(ctx.gate, PolicyGate):
        ctx.gate.set_service_floor(endpoint, 1.0)
    left = ctx.deadline - time.monotonic() - 0.2
    try:
        async with asyncio.timeout(max(0, min(2.0, left))):
            await ctx.fetch(endpoint, headers=headers, one_hop=True)
    except (AdapterEndpointError, OSError, httpx.HTTPError) as exc:
        if isinstance(exc, TimeoutError) and left < 2.0:
            lost_to_deadline()  # the read's deadline, not the companion's own limit
        logging.getLogger(__name__).info("%s unavailable: %s", name, type(exc).__name__)


def parse(url: str, resources: tuple[RawResource, ...], options: ScrapeOptions) -> Document:
    record = target(url)
    if record is None:
        raise ValueError("Unknown official source URL")
    resource = resources[0] if record.kind == "register" else resources[-1]
    try:
        if record.kind in _OPENFDA and public_lists.openfda_empty(resource):
            return _dated_document(
                url, record, record, resource, public_lists.no_match(record), options
            )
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
            return official_register.parse(url, record, resources, options)
        elif record.kind == "filing_index":
            accession = urlsplit(url).path.split("/")[-1].split("-index")[0]
            summary = official_sec.facts(record, resource.body, accession)
        elif record.kind == "label":
            version = dict(parse_qsl(urlsplit(url).query)).get("version")
            summary = official_text.label(record, resource.body, version)
        elif paired := _PAIRED.get(record.kind):
            resource = resources[0]
            summary = paired(record, resource, resources[1] if len(resources) > 1 else None)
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
        return parse_failure(url, record, resource, exc)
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
    return render(url, record, resource, summary, options)
