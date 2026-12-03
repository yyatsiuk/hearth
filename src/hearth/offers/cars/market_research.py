"""Read named subjects (addresses or VINs), then their comparable markets, then analyze."""

from hearth.offers.cars.analysis import analyze, subjects
from hearth.offers.cars.compare_gaps import CompareReport, compare_place, left_out
from hearth.offers.cars.compare_hints import compare_targets
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Report, Row
from hearth.offers.cars.market_reads import (
    _market_selectors,
    _MarketReads,
    _named_market,
    _vin_market,
)
from hearth.offers.cars.marketplaces.alternate import first_scope, retry_missed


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


async def _searches(
    q: CarQuery,
    reads: _MarketReads,
    targets: tuple[ReadTarget, ...],
    selectors: tuple[subjects.Selector, ...],
) -> tuple[Row | None, ...]:
    if not any(subjects.inventory(t) for t in targets[1:]):
        await _market_searches(q, reads, selectors)
    return tuple(subjects.resolve(selector, reads.batches) for selector in selectors)


async def research_market(
    q: CarQuery, reads: _MarketReads, targets: tuple[ReadTarget, ...], vins: tuple[str, ...]
) -> Report:
    selectors = (
        tuple(subjects.Selector(vin=vin) for vin in vins) if vins else _market_selectors(q, targets)
    )
    if q.urls:
        await _named_market(q, reads, targets)
    else:
        for selector in selectors:
            if not subjects.resolve(selector, reads.batches):
                await _vin_market(q.model_copy(update={"vin": selector.vin}), reads)
    selected = await _searches(q, reads, targets, selectors)
    return analyze(q, reads.batches, selected=selected)


async def research_compare(q: CarQuery, reads: _MarketReads) -> CompareReport:
    """Compare the readable addresses; name each one that gave no car instead of failing."""
    found = await compare_targets(q, reads.providers)
    selectors = _market_selectors(q, found.targets, found.hints)
    await _named_market(q, reads, found.targets, found.hints)
    # Without a caller place, comparables are searched around the first listing's place.
    named = tuple(subjects.resolve(selector, reads.batches) for selector in selectors)
    where = compare_place(q, named)
    selected = await _searches(where.scope, reads, found.targets, selectors)
    report = analyze(where.scope, reads.batches, selected=selected)
    coverage = tuple(c for batch in reads.batches for c in batch.coverage)
    fields = {name: getattr(report, name) for name in Report.model_fields}
    return CompareReport(
        **fields,
        left_out=left_out(q.urls or (), selectors, selected, coverage, found.unreadable),
        requested=len(q.urls or ()),
        place=where.place,
        place_from=where.source,
        place_needed=not where.scope.zip and any(row is not None for row in selected),
    )
