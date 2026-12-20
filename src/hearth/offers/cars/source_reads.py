"""Turn each admitted car source read into a bounded, sanitized batch."""

import asyncio
import logging
import re
from contextvars import ContextVar
from datetime import datetime
from typing import Literal

from hearth.models import Document
from hearth.offers.cars.contracts import (
    Batch,
    CarArgumentError,
    CarQuery,
    Coverage,
    Provider,
    Read,
    ReadTarget,
)
from hearth.offers.cars.marketplaces import autotrader_detail
from hearth.offers.cars.marketplaces.addresses import address as marketplace_address
from hearth.offers.cars.marketplaces.addresses import dropped_model
from hearth.offers.cars.marketplaces.listings import merge_inventory
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.read_limits import limit_note
from hearth.offers.cars.retailers import carvana_detail
from hearth.request_context import PUBLIC_REFUSALS

log = logging.getLogger(__name__)
# The public reader can project snapshots using the derived listing query rather than
# the outer fair/compare selectors.
projection_query: ContextVar[CarQuery | None] = ContextVar("car_projection_query", default=None)
_REFUSAL = re.compile(
    r"verification failed|verify (?:that )?you are (?:a )?human|checking your browser|"
    r"complete (?:the|this) security check|captcha challenge|just a moment|"
    r"access denied|sign in to continue",
    re.I,
)
_PAYWALL = re.compile(r"subscribe to continue|subscription required", re.I)
# Document.meta key for a refusal answered from the daemon's memory, not a new request.
REMEMBERED_REFUSAL = "remembered_refusal"
# The browser's error for a redirect the car reader refused, and the meta key naming where
# that redirect pointed.
REDIRECT_LEFT = "Redirect left the supported original public page"
REFUSED_REDIRECT = "refused_redirect"


class SkippedRead(ValueError):
    """An evaluation transport withheld a read before dispatch."""


def _coverage(
    target: ReadTarget,
    status: Literal["error", "not_found", "refused", "paywall", "skipped", "unsupported", "empty"],
    reason: str,
    at: datetime | None = None,
    action: str | None = None,
) -> Batch:
    return Batch(
        rows=(),
        coverage=(
            Coverage(
                source=target.source,
                url=target.url,
                read_at=at,
                status=status,
                reason=reason,
                human_action=action
                or (
                    "Open this public page in your browser."
                    if status in {"refused", "paywall"}
                    else None
                ),
            ),
        ),
    )


def wall_status(doc: Document) -> Literal["refused", "paywall"] | None:
    if (
        doc.status in {"blocked", "login_wall", "consent_wall"}
        or doc.http_status in PUBLIC_REFUSALS
    ):
        return "refused"
    # The first screen of an otherwise OK page can be a verification or subscription wall.
    opening = f"{doc.title or ''}\n{doc.markdown[:400]}"
    if (
        doc.http_status == 402
        or (doc.block and doc.block.kind == "paywall")
        or "possible_paywall" in doc.diagnostics.warnings
        or _PAYWALL.search(opening)
    ):
        return "paywall"
    return "refused" if _REFUSAL.search(opening) else None


def _result(q: CarQuery, provider: Provider, target: ReadTarget, doc: Document) -> Batch:
    batch = _public_result(q, provider, target, doc)
    if (
        q.kind != "listings"
        or q.effective_market != "salvage"
        or target.role != "inventory"
        or batch.rows
    ):
        return batch
    action = (
        "Open this public page in your browser. Supply a lot URL for auction history, "
        "or a VIN for cars facts --vin."
    )
    return batch.model_copy(
        update={
            "coverage": tuple(
                item.model_copy(update={"human_action": action}) for item in batch.coverage
            )
        }
    )


def _public_result(  # noqa: PLR0911 - each read outcome has its own coverage record
    q: CarQuery, provider: Provider, target: ReadTarget, doc: Document
) -> Batch:
    code = f" (HTTP {doc.http_status})" if doc.http_status is not None else ""
    if note := limit_note(doc):
        reason = doc.meta.get(REMEMBERED_REFUSAL) or note.reason
        return _coverage(target, note.status, reason, doc.fetched_at, note.action)
    if wall := wall_status(doc):
        # A refusal the daemon remembers from an earlier call says so instead of a new read.
        reason = doc.meta.get(REMEMBERED_REFUSAL) or f"Public source refused this read{code}."
        return _coverage(target, wall, reason, doc.fetched_at)
    if (
        target.source in {"copart", "iaa"}
        and target.role == "inventory"
        and doc.http_status == 200
        and not doc.markdown.strip()
    ):
        return _coverage(
            target,
            "empty",
            "Public page returned HTTP 200 with no readable text or lots.",
            doc.fetched_at,
        )
    if doc.ok:
        addr = (
            marketplace_address(target.source, target.url)
            if target.source == "autotrader"
            else None
        )
        if addr and addr.listing_id:
            doc = autotrader_detail.subject_document(q, doc)
        batch = provider.parse(q, target, doc)
        if any(c.status in {"refused", "paywall", "unsupported"} for c in batch.coverage):
            return batch
        if isinstance(doc, InventoryDocument):
            batch = merge_inventory(batch, doc)
        if not batch.rows and doc.markdown.startswith("## Application error:"):
            return _coverage(
                target, "error", "Publisher page reported an application error.", doc.fetched_at
            )
        return _detail(q, target, doc, batch)
    if doc.status == "not_found":
        return _coverage(target, "not_found", f"Public page was unavailable{code}.", doc.fetched_at)
    if doc.status == "unsupported":
        return _coverage(target, "unsupported", f"No usable document{code}.", doc.fetched_at)
    kind = doc.block.kind if doc.block else ""
    reason = {
        "error_page": f"Publisher returned an error page{code}.",
        "dns": "The host did not resolve.",
        "timeout": "Public read reached its deadline.",
        "policy": "Public read was denied by network policy.",
        "private_address": "A private or non-public address was denied.",
        "egress_unavailable": "The configured network route was unavailable.",
    }.get(kind, f"Public read failed{code}.")
    if kind == "network" and "Target page, context or browser has been closed" in (doc.error or ""):
        reason = "Reader browser closed during this read."
    if doc.error == REDIRECT_LEFT:
        return _redirect(target, doc)
    return _coverage(target, "error", reason, doc.fetched_at)


def _redirect(target: ReadTarget, doc: Document) -> Batch:
    landed = doc.meta.get(REFUSED_REDIRECT, "")
    # Autotrader answers a model it does not know (cr-v-hybrid, bolt-ev) with its make and
    # city page (2026-11-26). Only that shape is a miss; other redirects test nothing.
    if target.role == "inventory" and dropped_model(target.url, landed):
        return _coverage(target, "not_found", "Publisher does not list this model.", doc.fetched_at)
    return _coverage(target, "error", "Redirect left the supported public search.", doc.fetched_at)


def _detail(q: CarQuery, target: ReadTarget, doc: Document, batch: Batch) -> Batch:
    if target.source not in {"autotrader", "carvana"} or len(batch.rows) != 1:
        return batch
    selected = marketplace_address(target.source, target.url)
    if selected is None or not selected.listing_id:
        return batch
    row = batch.rows[0]
    if row.key != f"{target.source}/{selected.listing_id}":
        return batch
    enriched = (
        autotrader_detail.enrich(q, doc, row)
        if target.source == "autotrader"
        else carvana_detail.enrich(doc, row)
    )
    return batch.model_copy(update={"rows": (enriched,)})


async def _attempt(
    q: CarQuery, read: Read, provider: Provider, target: ReadTarget, deadline: float
) -> Batch:
    try:
        async with asyncio.timeout_at(deadline):
            token = projection_query.set(q)
            try:
                doc = await read(target)
            finally:
                projection_query.reset(token)
            return await asyncio.to_thread(_result, q, provider, target, doc)
    except SkippedRead:
        return _coverage(target, "skipped", "Outside the live panel budget or allowlist.")
    except TimeoutError:
        return _coverage(target, "error", "Public read reached its deadline.")
    except Exception as exc:
        # Provider/runtime errors can include raw page contents or private URL parameters.
        log.warning("Car source %s failed (%s)", provider.key, type(exc).__name__)
        return _coverage(target, "error", "Public read or parsing failed.")


def _explicit(q: CarQuery, providers: dict[str, Provider]) -> tuple[ReadTarget, ...]:
    targets: list[ReadTarget] = []
    for index, url in enumerate(q.urls or ()):
        provider = next((p for p in providers.values() if p.matches(url)), None)
        if provider is None:
            raise CarArgumentError(f"urls[{index + 1}] must be a supported public car source page.")
        role: Literal["subject", "inventory", "detail", "record"] = "record"
        if index == 0 and q.effective_topic in {"fair", "price"}:
            role = "subject"
        elif q.kind == "compare":
            role = "detail"
        elif q.kind == "listings":
            role = "inventory"
        known = next((t for t in provider.targets(q) if t.url == url), None)
        targets.append(
            known
            if known and role != "subject"
            else ReadTarget(source=provider.key, url=url, role=role)
        )
    return tuple(targets)
