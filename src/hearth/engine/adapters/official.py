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
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

from hearth import __version__
from hearth.config import hearth_home
from hearth.engine.adapters import official_data as data
from hearth.engine.adapters import official_sec, official_text
from hearth.engine.adapters.common import document
from hearth.engine.adapters.official_text import Summary, excerpt
from hearth.engine.adapters.official_urls import NWS, Record, target
from hearth.engine.direct import RawResource
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy import PolicyGate
from hearth.policy_files import policy_document

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

_PARSERS: dict[str, Callable[[Record, bytes], Summary]] = {
    "trial": data.trial,
    "vehicle": data.vehicle,
    "product": data.product,
    "forecast": data.forecast,
    "alerts": data.alerts,
    "bls": data.bls,
    "register": data.register,
    "pubmed": official_text.pubmed,
    "label": official_text.label,
    "treasury": official_text.treasury,
    "sec": official_sec.filings,
    "facts": official_sec.facts,
}
_IDENTIFIED = {"sec", "facts", "forecast", "alerts"}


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
    try:
        with closing(sqlite3.connect(hearth_home() / "bls-requests.sqlite3", timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS requests (sent REAL NOT NULL)")
            db.execute("DELETE FROM requests WHERE sent <= ?", (now - 86400,))
            if db.execute("SELECT count(*) FROM requests").fetchone()[0] >= 25:
                return False
            db.execute("INSERT INTO requests VALUES (?)", (now,))
    except sqlite3.Error as exc:
        logging.getLogger(__name__).warning("BLS request quota unavailable: %s", exc)
        return False
    return True


async def read(ctx: FetchContext, record: Record) -> str | None:
    from hearth.engine.adapters.fetch import AdapterEndpointError  # noqa: PLC0415 - fetch dispatch

    contact = _contact() if record.kind in _IDENTIFIED else None
    headers = {"User-Agent": f"hearth/{__version__}" + (f" ({contact})" if contact else "")}
    if isinstance(ctx.gate, PolicyGate):
        # Conservative local one per second where the publisher gives no numerical limit.
        floor = {"sec": 0.1, "facts": 0.1, "pubmed": 1 / 3, "trial": 2.0}.get(record.kind, 1.0)
        ctx.gate.set_service_floor(record.endpoint, floor)
    if record.kind == "bls" and not await asyncio.to_thread(_bls_request, time.time()):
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
                max_bytes=16 * 1024 * 1024 if record.kind == "facts" else None,
            )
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
        if raw.status in {404, 410}:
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


def refusal(url: str, raw: RawResource, *, contact: bool) -> Document:
    advice = (
        "Configure [official_sources] contact with your email address and request a fresh read."
        if contact
        else "Wait for the service's rate limit to clear."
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


def parse(url: str, resources: tuple[RawResource, ...], options: ScrapeOptions) -> Document:
    record = target(url)
    if record is None:
        raise ValueError("Unknown official source URL")
    resource = resources[-1]
    try:
        summary = _PARSERS[record.kind](record, resource.body)
        if record.kind == "forecast":
            grid = data.obj(resources[0].body)["properties"]
            location = grid["relativeLocation"]["properties"]
            place = f"{location['city']}, {location['state']}"
            office = f"NWS forecast office {grid['gridId']} · grid {grid['gridX']},{grid['gridY']}"
            summary = Summary(
                f"NWS forecast near {place}", (office, *summary.fields), summary.outline
            )
        if record.kind == "register" and (
            data.obj(resource.body)["publication_date"].replace("-", "/")
            != "/".join(url.split("/")[4:7])
        ):
            raise ValueError("Federal Register issue date does not match the page")
    except (
        IndexError,
        TypeError,
        AttributeError,
        KeyError,
        ParseError,
        RecursionError,
        InvalidOperation,
    ) as exc:
        raise ValueError("Official service returned an incomplete record") from exc
    fields: list[str] = []
    for field in summary.fields:
        if sum(map(len, fields)) + len(field) > 4950:
            fields.append("Additional fields omitted.")
            break
        fields.append(field)
    title = excerpt(summary.title, 280)
    outline = excerpt(", ".join(summary.outline), 480)
    md = "\n\n".join(
        [f"# {title}", *fields, f"Record outline: {outline}", f"[Publisher data]({resource.url})"]
    )
    doc = document(url, title, md, options)
    if record.kind in {"forecast", "alerts"}:
        return doc.model_copy(update={"meta": {**doc.meta, "official_weather": record.kind}})
    return doc
