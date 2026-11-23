"""Bounded requests to the research publishers that offer small on-demand lookups."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from dataclasses import replace
from typing import TYPE_CHECKING

import httpx

from hearth.egress.errors import EgressUnavailable
from hearth.engine.adapters import ownership
from hearth.engine.adapters.official_queries import Record
from hearth.engine.direct import RawResource
from hearth.policy import PolicyGate
from hearth.request_context import current_job

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

_CATALOGS = {"book", "edition", "ep_xml", "ep_publication", "ep_list", "ep_search"}
API_ONLY = _CATALOGS | {"npm_search"}


def on_demand_only(record: Record) -> bool:
    return current_job.get() == "crawl" and record.kind in _CATALOGS


async def public_api(ctx: FetchContext, read: Awaitable[str | None]) -> str:
    """Read registered API routes without retrying a refusal against the public website."""
    from hearth.engine.adapters.fetch import AdapterEndpointError  # noqa: PLC0415

    try:
        async with asyncio.timeout(max(0, ctx.deadline - time.monotonic() - 0.1)):
            name = await read
            return name or "research_unavailable"
    except AdapterEndpointError as exc:
        ctx.resources.append(replace(exc.resource, body=b"", headers={}))
        return "research_unavailable"
    except EgressUnavailable:
        raise
    except (TimeoutError, httpx.TimeoutException):
        return "research_timeout"
    except (ValueError, OSError, httpx.HTTPError) as exc:
        logging.getLogger(__name__).info("Publisher record unavailable: %s", type(exc).__name__)
        return "research_unavailable"


async def ownership_details(
    ctx: FetchContext, record: Record, raw: RawResource, headers: dict[str, str]
) -> None:
    from hearth.engine.adapters.fetch import AdapterEndpointError  # noqa: PLC0415

    form, limit = ownership.selection(ctx.url)
    _, filings = ownership.recent(record, raw.body, form)
    for filing in filings[:limit]:
        if not filing.endpoint.endswith(".xml"):
            continue
        if isinstance(ctx.gate, PolicyGate):
            ctx.gate.set_service_floor(filing.endpoint, 0.1)
        try:
            async with asyncio.timeout(max(0, min(3.0, ctx.deadline - time.monotonic() - 0.2))):
                await ctx.fetch(filing.endpoint, headers=headers, one_hop=True)
        except (AdapterEndpointError, OSError, httpx.HTTPError, ValueError) as exc:
            logging.getLogger(__name__).info(
                "SEC ownership detail %s unavailable: %s", filing.accession, type(exc).__name__
            )
