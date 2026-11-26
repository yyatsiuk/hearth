"""Schedule bounded public evidence reads and analyze only attributed observations."""

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from hearth.cars.analysis import analyze, subjects
from hearth.cars.analysis.evidence import claims, combine, identity, labels, refs
from hearth.cars.compare_hints import compare_targets
from hearth.cars.contracts import (
    Batch,
    CarQuery,
    Claim,
    Provider,
    ReadTarget,
    Report,
    Row,
)
from hearth.cars.inventory_hints import InventoryHint, hint_scope, remember
from hearth.cars.marketplaces.alternate import (
    Pick,
    Run,
    first_scope,
    model_search,
    retry_missed,
)
from hearth.cars.marketplaces.listings import listings
from hearth.cars.official.reconcile import reconcile_investigations
from hearth.cars.source_reads import (
    CarArgumentError,
    Read,
    SkippedRead,
    _attempt,
    _coverage,
    _explicit,
    _result,
    projection_query,
    wall_status,
)
from hearth.cars.vin import normalize_vin
from hearth.engine.adapters.official_urls import target as official_target

if TYPE_CHECKING:
    from hearth.cars.history.flags import ExpectedPrice
    from hearth.cars.history.web import HistoryWeb

__all__ = [
    "CarArgumentError",
    "Read",
    "SkippedRead",
    "_coverage",
    "_explicit",
    "_result",
    "host_key",
    "projection_query",
    "research",
    "wall_status",
]

log = logging.getLogger(__name__)
_READ_CAP = 8
_HOST_CAP = 2
_SPACING_S = 3.0
_READ_DEADLINE_S = 55.0
_CALL_DEADLINE_S = 115.0


def host_key(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _host(target: ReadTarget) -> str:
    adapter = official_target(target.url) if target.source == "nhtsa" else None
    return host_key(adapter.endpoint if adapter and adapter.kind == "vehicle" else target.url)


@dataclass(slots=True)
class _Queue:
    deadline: float
    total: int = 0
    seen: set[str] = field(default_factory=set)
    counts: Counter[str] = field(default_factory=Counter)
    stopped: set[str] = field(default_factory=set)
    started: dict[str, float] = field(default_factory=dict)

    def reserve(self, target: ReadTarget, host: str, read_cap: int) -> Batch | None:
        reason = None
        if target.source in self.stopped or host in self.stopped:
            reason = "Publisher already refused a read."
        elif target.url in self.seen:
            reason = "This address was already selected."
        elif (
            self.total >= read_cap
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
    *,
    read_cap: int = _READ_CAP,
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
                # CarMax's refusal teardown can close the shared browser under another read.
                alone = (
                    not q.urls
                    and q.kind == "listings"
                    and ("carmax" in active or target.source == "carmax")
                )
                if (
                    len(wave) == 2
                    or not {host, target.source}.isdisjoint(active)
                    or (wave and alone)
                ):
                    remaining.append((index, target))
                elif (provider := providers.get(target.source)) is None or not provider.matches(
                    target.url
                ):
                    # Generated routes may not be included in a reply without a public binding.
                    log.warning("A car provider proposed an unsupported address")
                elif skipped := queue.reserve(target, host, read_cap):
                    batches[index] = skipped
                else:
                    active.update((host, target.source))
                    wave[index] = group.create_task(queue.read(q, read, provider, target, host))
        batches.update({index: task.result() for index, task in wave.items()})
        pending = remaining
    return tuple(batches[index] for index in sorted(batches))


def _runner(read: Read, queue: _Queue, providers: dict[str, Provider], cap: int = _READ_CAP) -> Run:
    async def run(
        q: CarQuery, targets: tuple[ReadTarget, ...], extra: int | None
    ) -> tuple[Batch, ...]:
        limit = cap if extra is None else queue.total + extra
        return await _stage(q, read, queue, providers, targets, read_cap=limit)

    return run


def _generated(providers: dict[str, Provider], q: CarQuery) -> tuple[ReadTarget, ...]:
    return tuple(dict.fromkeys(t for p in providers.values() for t in p.targets(q)))


async def _value_search(
    q: CarQuery,
    read: Read,
    queue: _Queue,
    providers: dict[str, Provider],
    targets: tuple[ReadTarget, ...],
) -> Report:
    low, high = q.years or (None, None)
    wide = q.model_copy(
        update={
            "years": (max(1886, low - 3) if low else None, high + 3 if high else None)
            if q.years
            else None,
            "trim": None,
            "price_usd": None,
            "miles": None,
            "radius_mi": 200 if q.zip else None,
        }
    )
    run = _runner(read, queue, providers)

    def pick(*sources: str, excluded: bool = False) -> Pick:
        def chosen(scope: CarQuery) -> tuple[ReadTarget, ...]:
            return tuple(
                t for t in _generated(providers, scope) if (t.source in sources) != excluded
            )

        return chosen

    first = pick("autotrader", "truecar", "carmax", excluded=True)
    batches = await model_search(q, first, run)
    fit_batches = await model_search(wide, pick("autotrader", "truecar"), run)
    aggregate = next(iter(pick("autotempest")(first_scope(wide))), None)
    if aggregate and aggregate in first(first_scope(q)):
        fit_batches += tuple(b for b in batches if any(c.url == aggregate.url for c in b.coverage))
    elif aggregate:
        count = len(first(first_scope(q)))
        fit_batches += await model_search(
            wide, pick("autotempest"), _runner(read, queue, providers, count + 4)
        )
    batches += await model_search(q, pick("carmax"), run)
    # A variant's sample is all of its base model's rows plus any filed under the full label:
    # the price model takes its slope from them and its level from the variant's rows.
    sampled = {
        r.key: r
        for scope in dict.fromkeys((wide, first_scope(wide)))
        for r in listings(scope, fit_batches, training=()).rows
    }
    training = tuple(
        r
        for r in sampled.values()
        if not claims(r, "unchecked_bound") and not (q.zip and claims(r, "fulfillment"))
    )
    observed = tuple(dict.fromkeys((*batches, *fit_batches)))
    return await asyncio.to_thread(remember, q, listings(q, observed, training=training))


async def research(
    q: CarQuery,
    read: Read,
    *,
    families: tuple[Provider, ...],
    vin_selectors: tuple[str, ...] = (),
    history_web: "HistoryWeb | None" = None,
    expected_price: "ExpectedPrice | None" = None,
    subject: Row | None = None,
) -> Report:
    """Read only the selected public forms, then analyze the complete bounded sample."""
    if q.kind == "history" and q.topic is None:
        from hearth.cars.history_report import history_report  # noqa: PLC0415

        return await history_report(
            q, read, families=families, web=history_web, expected_price=expected_price
        )
    vins = tuple(normalize_vin(vin) for vin in vin_selectors)
    if vins and (
        q.kind != "compare"
        or q.urls
        or not 2 <= len(vins) <= 5
        or len(set(vins)) != len(vins)
        or None in vins
    ):
        raise CarArgumentError("Compare requires 2 to 5 distinct full VINs or public listing URLs.")
    providers = {p.key: p for p in families}
    queue = _Queue(deadline=asyncio.get_running_loop().time() + _CALL_DEADLINE_S)
    if q.effective_topic == "fair" and q.state != "sold" and q.market in {None, "used", "new"}:
        from hearth.cars.fair_service import research_fair  # noqa: PLC0415 - shared car scheduler

        return await research_fair(q, _MarketReads(read, queue, providers), subject=subject)
    hints: dict[str, InventoryHint] = {}
    if q.urls and q.kind == "compare" and subjects.supports_market(q):
        targets, hints = await compare_targets(q, providers)
    elif q.urls:
        targets = _explicit(q, providers)
    else:
        targets = tuple(dict.fromkeys(t for p in families for t in p.targets(q)))
    if subjects.supports_market(q):
        return await _research_market(
            q, read, queue, providers, targets, tuple(vin for vin in vins if vin), hints
        )
    return await _research_standard(q, read, queue, providers, targets)


def _carmax_last(q: CarQuery, targets: tuple[ReadTarget, ...]) -> tuple[ReadTarget, ...]:
    if q.urls or q.kind != "listings":
        return targets
    return tuple(sorted(targets, key=lambda t: t.source == "carmax"))


async def _retail_reads(
    q: CarQuery,
    read: Read,
    queue: _Queue,
    providers: dict[str, Provider],
    targets: tuple[ReadTarget, ...],
) -> tuple[Batch, ...]:
    """A variant label reads its base model first, then retries the full label (alternate.py)."""

    def pick(scope: CarQuery) -> tuple[ReadTarget, ...]:
        return _carmax_last(q, targets if scope is q else _generated(providers, scope))

    # Only distinct model alternatives get extra slots; detail followups keep the usual cap.
    return await model_search(q, pick, _runner(read, queue, providers))


async def _research_standard(
    q: CarQuery,
    read: Read,
    queue: _Queue,
    providers: dict[str, Provider],
    targets: tuple[ReadTarget, ...],
) -> Report:
    if (
        not q.urls
        and q.kind == "listings"
        and q.sort == "value"
        and (q.effective_market in {"new", "used"} and q.effective_state == "active")
    ):
        return await _value_search(q, read, queue, providers, targets)
    subject_targets = tuple(t for t in targets if t.role == "subject")
    rest = _carmax_last(q, tuple(t for t in targets if t.role != "subject"))
    batches = await _stage(q, read, queue, providers, subject_targets)
    retail_listings = (
        q.kind == "listings"
        and q.effective_market in {"used", "new"}
        and q.effective_state == "active"
    )
    if retail_listings:
        batches += await _retail_reads(q, read, queue, providers, rest)
    else:
        batches += await _stage(q, read, queue, providers, rest)
    if retail_listings and (inventory := listings(q, batches)).rows:
        return await asyncio.to_thread(remember, q, inventory)
    followups = tuple(
        t for t in dict.fromkeys(t for b in batches for t in b.followups) if t.url not in queue.seen
    )
    batches += await _stage(q, read, queue, providers, followups)
    if q.effective_topic == "investigations":
        batches = reconcile_investigations(batches)
    if retail_listings:
        return await asyncio.to_thread(remember, q, listings(q, batches))
    report = analyze(q, batches)
    return _guide(report, q.limit) if q.effective_topic == "guide" else report


@dataclass(slots=True)
class _MarketReads:
    read: Read
    queue: _Queue
    providers: dict[str, Provider]
    batches: tuple[Batch, ...] = ()
    scheduled: set[str] = field(default_factory=set)

    async def stage(
        self, q: CarQuery, targets: tuple[ReadTarget, ...], extra: int | None = None
    ) -> tuple[Batch, ...]:
        # Later subjects share observed search pages within this bounded request.
        unseen = tuple(
            {
                t.url: t
                for t in targets
                if t.url not in self.queue.seen and t.url not in self.scheduled
            }.values()
        )
        self.scheduled.update(t.url for t in unseen)
        cap = _READ_CAP if extra is None else self.queue.total + extra
        return await _stage(q, self.read, self.queue, self.providers, unseen, read_cap=cap)

    async def extend(self, q: CarQuery, targets: tuple[ReadTarget, ...]) -> None:
        self.batches += await self.stage(q, targets)

    async def search(self, q: CarQuery, pick: Pick) -> None:
        """A model-label search: the base model first for a variant, then one retry."""
        self.batches += await model_search(q, pick, self.stage)


def _market_selectors(
    q: CarQuery,
    targets: tuple[ReadTarget, ...],
    hints: dict[str, InventoryHint] | None = None,
) -> tuple[subjects.Selector, ...]:
    if not q.urls:
        return (subjects.Selector(vin=q.vin),)
    selected = targets if q.kind == "compare" else targets[:1]
    remembered = hints or {}
    return tuple(
        subjects.Selector(
            t, q.vin, card_from=remembered[t.url].target.url if t.url in remembered else None
        )
        for t in selected
    )


async def _named_market(
    q: CarQuery,
    reads: _MarketReads,
    targets: tuple[ReadTarget, ...],
    hints: dict[str, InventoryHint] | None = None,
) -> None:
    remembered = hints or {}
    supplied = targets if q.kind == "compare" else targets[:1]
    extras = () if q.kind == "compare" else targets[1:]
    selectors = _market_selectors(q, supplied, remembered)
    # A preflight inventory read can outlive a later detail refusal. Never try that
    # publisher again after it has refused. Keep explicit non-inventory reads after details.
    prior = tuple(t for t in extras if subjects.inventory(t))
    await reads.extend(q, prior)
    room = _READ_CAP - len(targets)
    named_hosts = Counter(map(_host, supplied))
    for selector in selectors:
        target = selector.target
        if (
            not target
            or room <= 0
            or named_hosts[_host(target)] >= _HOST_CAP
            or any(t.source == target.source for t in prior)
        ):
            continue
        hint = subjects.search(q, selector, None)
        if (hint and (hint.zip or q.make)) or target.source == "autolist":
            before = len(reads.scheduled)
            await reads.extend(hint or q, subjects.prior_search(selector, q, reads.providers)[:1])
            room -= len(reads.scheduled) - before
    await reads.extend(q, tuple(t for t in supplied if t.url not in remembered))
    for card in remembered.values():
        # As in a check, the remembered page is read again instead of the listing address.
        await reads.extend(hint_scope(q, card), (card.target,))
    await reads.extend(q, extras)


async def _vin_market(q: CarQuery, reads: _MarketReads) -> None:
    assert q.vin
    selector = subjects.Selector(vin=q.vin)
    decoded: Row | None = None
    if not (q.make and q.model) and (provider := reads.providers.get("vpic")):
        decode = CarQuery(kind="facts", topic="decode", vin=q.vin)
        await reads.extend(decode, provider.targets(decode))
        decoded = next(
            (
                r
                for batch in reads.batches
                for r in batch.rows
                if r.kind == "record" and identity(r, checksum=False) == q.vin
            ),
            None,
        )
    if hint := subjects.search(q, selector, decoded):
        await reads.search(
            hint, lambda scope: subjects.sources(scope, selector, reads.providers, finding=True)
        )


async def _market_searches(
    q: CarQuery, reads: _MarketReads, selectors: tuple[subjects.Selector, ...]
) -> None:
    resolved = tuple(
        (selector, row)
        for selector in selectors
        if (row := subjects.resolve(selector, reads.batches))
    )
    for wide in (False, True):
        # A variant label's first reads are its base model's pages (alternate.model_search).
        proposed = tuple(
            (
                hint,
                subjects.sources(
                    first_scope(hint), selector, reads.providers, finding=not subjects.usable(row)
                ),
            )
            for selector, row in resolved
            if (hint := subjects.search(q, selector, row, wide=wide)) and hint.zip
        )
        first: dict[CarQuery, tuple[Batch, ...]] = {}
        for index in range(max((len(items) for _, items in proposed), default=0)):
            wave: dict[CarQuery, list[ReadTarget]] = {}
            for hint, items in proposed:
                if index < len(items):
                    wave.setdefault(hint, []).append(items[index])
            # Subjects take turns, one source each, under the shared read cap.
            for hint, items_at_scope in wave.items():
                found = await reads.stage(first_scope(hint), tuple(items_at_scope))
                first[hint] = first.get(hint, ()) + found
        for hint, found in first.items():
            reads.batches += await retry_missed(hint, first_scope(hint), found, reads.stage)


async def _research_market(
    q: CarQuery,
    read: Read,
    queue: _Queue,
    providers: dict[str, Provider],
    targets: tuple[ReadTarget, ...],
    vins: tuple[str, ...],
    hints: dict[str, InventoryHint],
) -> Report:
    reads = _MarketReads(read, queue, providers)
    selectors = (
        tuple(subjects.Selector(vin=vin) for vin in vins)
        if vins
        else _market_selectors(q, targets, hints)
    )
    if q.urls:
        await _named_market(q, reads, targets, hints)
    else:
        for selector in selectors:
            if not subjects.resolve(selector, reads.batches):
                await _vin_market(q.model_copy(update={"vin": selector.vin}), reads)
    explicit_inventory = any(subjects.inventory(t) for t in targets[1:])
    if not explicit_inventory:
        await _market_searches(q, reads, selectors)
    selected = tuple(subjects.resolve(selector, reads.batches) for selector in selectors)
    return analyze(q, reads.batches, selected=selected)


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
