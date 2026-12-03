"""Decide the read order of generated retail searches and their one retry per source.

A variant label (CR-V Hybrid) reads the base model's page first, because most sites file the
variant there: the full label missed on 6 of 6 sites for CR-V Hybrid and 5 of 6 for Bolt EV
(2026-11-26). The full label is the retry, only where the base page showed no variant row
(AutoTempest files RAV4 Hybrid as its own model). Any other label retries its other spelling.
Every search a car kind makes for a model label goes through model_search.
"""

from collections.abc import Awaitable, Callable

from hearth.offers.cars.analysis.evidence import claims
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget
from hearth.offers.cars.dealers.addresses import Source, targets
from hearth.offers.cars.marketplaces.addresses import search_url
from hearth.offers.cars.marketplaces.listings import for_vehicle, listings
from hearth.offers.cars.marketplaces.location_counts import LocationReport
from hearth.offers.cars.model_variants import base_note, base_query

_RETAIL: dict[str, Source] = {"lithia": "lithia", "carmax": "carmax", "carvana": "carvana"}
# Lithia's search printed "0 Vehicles Matching" within 50 mi of 98101 and 75201 while the same
# filters found 108 Camrys nationwide, and its cards print no place (2026-11-26). It is read
# only when the other sources of a generated search found fewer than this many cars in bounds.
_SPARE = frozenset({"lithia"})
_ENOUGH_IN_BOUNDS = 20
# The targets a search reads for a query, and a reader of targets parsed with a query. A run
# given extra slots reads them beyond the usual cap (the retries); None keeps the cap.
type Pick = Callable[[CarQuery], tuple[ReadTarget, ...]]
type Run = Callable[[CarQuery, tuple[ReadTarget, ...], int | None], Awaitable[tuple[Batch, ...]]]


def first_scope(q: CarQuery) -> CarQuery:
    """The query of the first reads: the base model for a variant label."""
    return q if q.urls else base_query(q) or q


def _missed(q: CarQuery, batch: Batch) -> str | None:
    if len(batch.coverage) != 1 or any(for_vehicle(q, row) for row in batch.rows):
        return None
    read = batch.coverage[0]
    # Transport errors, denied redirects, host policy and walls do not test a spelling.
    if read.status not in {"empty", "partial", "ok", "not_found"} and not (
        read.status == "error" and read.reason.startswith("Publisher")
    ):
        return None
    return read.source


def alternate_targets(q: CarQuery, batches: tuple[Batch, ...]) -> tuple[ReadTarget, ...]:
    """One retry for each source whose first read showed no row for the asked vehicle."""
    if q.urls or not q.model:
        return ()
    # After a base-model read the retry is the full label as asked, not another spelling.
    alternate = first_scope(q) is q
    result: list[ReadTarget] = []
    for batch in batches:
        if (source := _missed(q, batch)) is None:
            continue
        if retail := _RETAIL.get(source):
            result.extend(targets(retail, q, alternate=alternate))
        elif url := search_url(source, q, alternate=alternate):
            result.append(ReadTarget(source=source, url=url, role="inventory"))
    return tuple(result)


def base_receipts(q: CarQuery, batches: tuple[Batch, ...]) -> tuple[Batch, ...]:
    """Name the base-model pages on the receipts of a variant label's first reads."""
    if not q.model or (note := base_note(q.model)) is None:
        return batches
    return tuple(
        batch.model_copy(
            update={
                "coverage": tuple(
                    c.model_copy(update={"reason": f"{note}. {c.reason}".strip()})
                    for c in batch.coverage
                )
            }
        )
        for batch in batches
    )


async def retry_missed(
    q: CarQuery, scope: CarQuery, first: tuple[Batch, ...], run: Run
) -> tuple[Batch, ...]:
    """The one retry after a search's first reads, decided on the publishers' own receipts."""
    alternates = alternate_targets(q, first)
    found = base_receipts(q, first) if scope is not q else first
    if not alternates:
        return found
    return found + await run(q, alternates, len(alternates))


def _in_bounds(q: CarQuery, batches: tuple[Batch, ...]) -> int:
    report = listings(q, batches)
    if isinstance(report, LocationReport) and report.location_counts:
        return report.location_counts.in_bounds
    return sum(not claims(row, "unchecked_bound") for row in report.rows)


async def model_search(q: CarQuery, pick: Pick, run: Run) -> tuple[Batch, ...]:
    """Read a model label's search: the base model first for a variant, then one retry.

    A spare source of a generated search is read last, only if the others found too few cars.
    """
    scope = first_scope(q)
    picked = pick(scope)
    spare = () if q.urls else tuple(t for t in picked if t.source in _SPARE)
    first = tuple(t for t in picked if t not in spare)
    found = await retry_missed(q, scope, await run(scope, first, None), run)
    if not spare or _in_bounds(q, found) >= _ENOUGH_IN_BOUNDS:
        return found
    # Its own slot: before this gate the spare read counted within the first reads' cap.
    return found + await retry_missed(q, scope, await run(scope, spare, len(spare)), run)
