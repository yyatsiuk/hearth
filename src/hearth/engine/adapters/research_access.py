"""Bounded requests to the research publishers that offer small on-demand lookups."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx

from hearth.engine.adapters import ownership
from hearth.engine.adapters.official_queries import Record
from hearth.engine.direct.client import RawResource
from hearth.policy.gate import PolicyGate
from hearth.request_context import current_job

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

_CATALOGS = {"book", "edition", "ep_xml", "ep_publication", "ep_list", "ep_search"}
API_ONLY = _CATALOGS | {"npm_search"}


def on_demand_only(record: Record) -> bool:
    return current_job.get() == "crawl" and record.kind in _CATALOGS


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
            async with ctx.companion_budget(3.0, reserve_s=0.2):
                await ctx.fetch(filing.endpoint, headers=headers, one_hop=True)
        except (AdapterEndpointError, OSError, httpx.HTTPError, ValueError) as exc:
            logging.getLogger(__name__).info(
                "SEC ownership detail %s unavailable: %s", filing.accession, type(exc).__name__
            )
