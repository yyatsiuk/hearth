"""Select and schedule evidence shared by the market research paths."""

from collections import Counter
from dataclasses import dataclass, field

from hearth.offers.cars.analysis import subjects
from hearth.offers.cars.analysis.evidence import identity
from hearth.offers.cars.contracts import (
    Batch,
    CarQuery,
    Provider,
    Read,
    ReadTarget,
    Row,
)
from hearth.offers.cars.inventory_hints import InventoryHint, hint_scope
from hearth.offers.cars.marketplaces.alternate import Pick, model_search
from hearth.offers.cars.scheduler import _HOST_CAP, _READ_CAP, _host, _Queue, _stage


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
