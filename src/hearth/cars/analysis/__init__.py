"""Select, compare and value attributed car observations without network access."""

from collections import Counter

from hearth.cars.contracts import Batch, CarQuery, Report, Row

from .differences import annotate_price, compare_msrp
from .evidence import refs
from .fair import fair_price
from .market import market_sample
from .records import complaint_groups, record_order
from .selection import (
    REASONS,
    by_vin,
    choose,
    comparison_subjects,
    exclusion,
    history_subject,
    listing_order,
    requested_order,
    stable_rows,
    unchecked_auction_origin,
)

__all__ = ["analyze"]


def _select(
    q: CarQuery, rows: tuple[Row, ...], duplicates: dict[Row, int], excluded: Counter[str]
) -> tuple[Row, ...]:
    if q.effective_topic == "fair":
        return fair_price(q, rows, duplicates, excluded)
    if q.effective_topic == "median":
        return market_sample(q, rows, duplicates, excluded)
    rows = choose(rows, duplicates, lambda row: exclusion(q, row), excluded)
    if q.kind == "compare":
        rows = comparison_subjects(q, rows, excluded)
    if (q.kind == "history" and q.effective_topic != "reports") or q.effective_topic == "price":
        rows = history_subject(q, rows, excluded)
    return _ordered(q, rows)


def _ordered(q: CarQuery, rows: tuple[Row, ...]) -> tuple[Row, ...]:
    if q.kind == "compare":
        return by_vin(tuple(sorted(rows, key=lambda row: requested_order(q, row))))
    if q.kind == "listings":
        return tuple(sorted((unchecked_auction_origin(q, row) for row in rows), key=listing_order))
    if q.kind == "history":
        rows = tuple(sorted(rows, key=record_order))
        return by_vin(rows) if q.effective_topic == "listing" and q.vin else rows
    if q.effective_topic == "complaints":
        return complaint_groups(rows)
    if q.effective_topic == "msrp":
        return compare_msrp(rows)
    return tuple(sorted(rows, key=record_order)) if q.kind == "facts" else rows


def analyze(q: CarQuery, batches: tuple[Batch, ...]) -> Report:
    """Return eligible rows in display order, with separate source and exclusion counts."""
    observations = tuple(row for batch in batches for row in batch.rows)
    if q.effective_topic == "complaints":
        # Raw denominator includes publisher repeats; grouping deduplicates by ODI.
        rows = observations
        duplicates: dict[Row, int] = {}
    else:
        rows, duplicates = stable_rows(observations)
    excluded: Counter[str] = Counter()
    rows = tuple(annotate_price(row) for row in _select(q, rows, duplicates, excluded))
    return Report(
        rows=rows,
        coverage=tuple(dict.fromkeys(item for batch in batches for item in batch.coverage)),
        eligible=len(rows),
        shown=min(len(rows), q.limit),
        excluded=tuple((reason, excluded[reason]) for reason in REASONS if excluded[reason]),
        sources=refs(rows),
    )
