"""Schedule bounded public evidence reads and analyze only attributed observations."""

import asyncio
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from hearth.cars.analysis import analyze
from hearth.cars.analysis.evidence import combine, labels, refs
from hearth.cars.contracts import (
    Batch,
    CarQuery,
    Claim,
    Coverage,
    Provider,
    ReadTarget,
    Report,
    Row,
)
from hearth.cars.marketplaces.listings import listings, merge_inventory
from hearth.cars.marketplaces.structured import InventoryDocument
from hearth.cars.official.reconcile import reconcile_investigations
from hearth.engine.adapters.official_urls import target as official_target
from hearth.models import Document
from hearth.request_context import PUBLIC_REFUSALS

Read = Callable[[ReadTarget], Awaitable[Document]]
log = logging.getLogger(__name__)
_READ_CAP = 8
_HOST_CAP = 2
_SPACING_S = 3.0
_READ_DEADLINE_S = 55.0
_CALL_DEADLINE_S = 115.0
_REFUSAL = re.compile(
    r"verification failed|verify (?:that )?you are (?:a )?human|checking your browser|"
    r"complete (?:the|this) security check|captcha challenge|just a moment|"
    r"access denied|sign in to continue",
    re.I,
)
_PAYWALL = re.compile(r"subscribe to continue|subscription required", re.I)


class CarArgumentError(ValueError):
    """Fixed text that may be returned without echoing argument contents."""


class SkippedRead(ValueError):
    """An evaluation transport withheld a read before dispatch."""


def host_key(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _host(target: ReadTarget) -> str:
    adapter = official_target(target.url) if target.source == "nhtsa" else None
    return host_key(adapter.endpoint if adapter and adapter.kind == "vehicle" else target.url)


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


def _coverage(
    target: ReadTarget,
    status: Literal["error", "not_found", "refused", "paywall", "skipped", "unsupported", "empty"],
    reason: str,
    at: datetime | None = None,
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
                human_action=(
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


def _public_result(  # noqa: PLR0911 - each read outcome carries its own coverage
    q: CarQuery, provider: Provider, target: ReadTarget, doc: Document
) -> Batch:
    code = f" (HTTP {doc.http_status})" if doc.http_status is not None else ""
    if wall := wall_status(doc):
        return _coverage(target, wall, f"Public source refused this read{code}.", doc.fetched_at)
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
        batch = provider.parse(q, target, doc)
        if isinstance(doc, InventoryDocument) and not any(
            c.status in {"refused", "paywall", "unsupported"} for c in batch.coverage
        ):
            return merge_inventory(batch, doc)
        return batch
    if doc.status == "not_found":
        return _coverage(target, "not_found", f"Public page was unavailable{code}.", doc.fetched_at)
    if doc.status == "unsupported":
        return _coverage(target, "unsupported", f"No usable document{code}.", doc.fetched_at)
    kind = doc.block.kind if doc.block else ""
    reason = {
        "dns": "The host did not resolve.",
        "timeout": "Public read reached its deadline.",
        "policy": "Public read was denied by network policy.",
        "private_address": "A private or non-public address was denied.",
        "egress_unavailable": "The configured network route was unavailable.",
    }.get(kind, f"Public read failed{code}.")
    return _coverage(target, "error", reason, doc.fetched_at)


async def _attempt(
    q: CarQuery, read: Read, provider: Provider, target: ReadTarget, deadline: float
) -> Batch:
    try:
        async with asyncio.timeout_at(deadline):
            doc = await read(target)
            return await asyncio.to_thread(_result, q, provider, target, doc)
    except SkippedRead:
        return _coverage(target, "skipped", "Outside the live panel budget or allowlist.")
    except TimeoutError:
        return _coverage(target, "error", "Public read reached its deadline.")
    except Exception as exc:
        # Provider/runtime errors can include raw page contents or private URL parameters.
        log.warning("Car source %s failed (%s)", provider.key, type(exc).__name__)
        return _coverage(target, "error", "Public read or parsing failed.")


@dataclass(slots=True)
class _Queue:
    deadline: float
    total: int = 0
    seen: set[str] = field(default_factory=set)
    counts: Counter[str] = field(default_factory=Counter)
    stopped: set[str] = field(default_factory=set)
    started: dict[str, float] = field(default_factory=dict)

    def reserve(self, target: ReadTarget, host: str) -> Batch | None:
        reason = None
        if target.source in self.stopped or host in self.stopped:
            reason = "Publisher already refused a read."
        elif target.url in self.seen:
            reason = "This address was already selected."
        elif (
            self.total >= _READ_CAP
            or self.counts[host] >= _HOST_CAP
            or asyncio.get_running_loop().time() >= self.deadline
        ):
            reason = "Public read budget reached."
        if reason:
            return _coverage(target, "skipped", reason)
        self.seen.add(target.url)
        self.total += 1
        self.counts[host] += 1
        return None

    async def read(
        self, q: CarQuery, read: Read, provider: Provider, target: ReadTarget, host: str
    ) -> Batch:
        loop = asyncio.get_running_loop()
        if host in self.started:
            await asyncio.sleep(
                max(0, min(self.deadline, self.started[host] + _SPACING_S) - loop.time())
            )
        if loop.time() >= self.deadline:
            return _coverage(target, "skipped", "Public read deadline reached.")
        self.started[host] = loop.time()
        batch = await _attempt(
            q, read, provider, target, min(self.deadline, self.started[host] + _READ_DEADLINE_S)
        )
        if any(c.status in {"refused", "paywall"} for c in batch.coverage):
            self.stopped.update((target.source, host))
        return batch


async def _stage(
    q: CarQuery,
    read: Read,
    queue: _Queue,
    providers: dict[str, Provider],
    targets: tuple[ReadTarget, ...],
) -> tuple[Batch, ...]:
    pending = list(enumerate(targets))
    batches: dict[int, Batch] = {}
    while pending:
        active: set[str] = set()
        wave: dict[int, asyncio.Task[Batch]] = {}
        remaining: list[tuple[int, ReadTarget]] = []
        async with asyncio.TaskGroup() as group:
            for index, target in pending:
                host = _host(target)
                if len(wave) == 2 or not {host, target.source}.isdisjoint(active):
                    remaining.append((index, target))
                elif (provider := providers.get(target.source)) is None or not provider.matches(
                    target.url
                ):
                    # Generated routes may not be included in a reply without a public binding.
                    log.warning("A car provider proposed an unsupported address")
                elif skipped := queue.reserve(target, host):
                    batches[index] = skipped
                else:
                    active.update((host, target.source))
                    wave[index] = group.create_task(queue.read(q, read, provider, target, host))
        batches.update({index: task.result() for index, task in wave.items()})
        pending = remaining
    return tuple(batches[index] for index in sorted(batches))


async def research(q: CarQuery, read: Read, *, families: tuple[Provider, ...]) -> Report:
    """Read only the selected public forms, then analyze the complete bounded sample."""
    providers = {p.key: p for p in families}
    targets = (
        _explicit(q, providers)
        if q.urls
        else tuple(dict.fromkeys(t for p in families for t in p.targets(q)))
    )
    queue = _Queue(deadline=asyncio.get_running_loop().time() + _CALL_DEADLINE_S)
    subjects = tuple(t for t in targets if t.role == "subject")
    rest = tuple(t for t in targets if t.role != "subject")
    batches = await _stage(q, read, queue, providers, subjects)
    batches += await _stage(q, read, queue, providers, rest)
    retail_listings = (
        q.kind == "listings"
        and q.effective_market in {"used", "new"}
        and q.effective_state == "active"
    )
    if retail_listings and (inventory := listings(q, batches)).rows:
        return inventory
    followups = tuple(
        t for t in dict.fromkeys(t for b in batches for t in b.followups) if t.url not in queue.seen
    )
    batches += await _stage(q, read, queue, providers, followups)
    if q.effective_topic == "investigations":
        batches = reconcile_investigations(batches)
    if retail_listings:
        return listings(q, batches)
    report = analyze(q, batches)
    return _guide(report, q.limit) if q.effective_topic == "guide" else report


_GUIDE_PRICES = frozenset({"resale_usd", "trade_in_usd"})
_GUIDE_SCOPE = ("year", "make", "model", "trim", "zip", "region", "condition", "miles")


def _guide(report: Report, limit: int) -> Report:
    unique: dict[object, Row] = {}
    for observation in report.rows:
        row = observation
        prices = frozenset(
            (c.field, c.value, c.unit) for c in row.claims if c.field in _GUIDE_PRICES
        )
        if (
            not prices
            or not row.refs
            or row.refs[0].source != "kbb"
            or labels(row, "valuation_period") not in ({"now"}, {"current"})
        ):
            unique[row.key] = row
            continue
        key = (
            row.refs[0].url,
            row.refs[0].read_at,
            prices,
            *(frozenset(c.value for c in row.claims if c.field == field) for field in _GUIDE_SCOPE),
        )
        if (previous := unique.get(key)) is not None:
            row = combine((previous, row))
            fields: dict[object, Claim] = {}
            for claim in row.claims:
                c = claim
                item = (c.field, c.value, c.unit) if c.field in _GUIDE_PRICES else c
                if (earlier := fields.get(item)) is not None:
                    c = earlier.model_copy(
                        update={"refs": tuple(dict.fromkeys((*earlier.refs, *c.refs)))}
                    )
                fields[item] = c
            row = row.model_copy(update={"claims": tuple(fields.values())})
        unique[key] = row
    rows = tuple(unique.values())
    return report.model_copy(
        update={
            "rows": rows,
            "eligible": len(rows),
            "shown": min(limit, len(rows)),
            "sources": refs(rows),
        }
    )
