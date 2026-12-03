"""Select, compare and value attributed car observations without network access."""

from collections import Counter, defaultdict

from hearth.offers.cars.contracts import Batch, CarQuery, Report, Row

from .differences import annotate_price, compare_msrp
from .evidence import combine, is_vehicle, refs, sale_state
from .fair import _subject, fair_price
from .flags import red_flags
from .market import channel, market_sample
from .offer_identity import ModelKey, active_listing, model_key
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
from .subjects import origin
from .tiered import FittedMarket, fitted_market, fitted_quote, tiered_fair

__all__ = ["analyze"]


def _select(
    q: CarQuery, rows: tuple[Row, ...], duplicates: dict[Row, int], excluded: Counter[str]
) -> tuple[Row, ...]:
    if q.effective_topic == "fair":
        vehicles = tuple(row for row in rows if is_vehicle(row))
        if (
            (observations := _subject(q, vehicles))
            and _can_fit(q, observations[0])
            and (fit := fitted_market(q, observations, rows, excluded))
        ):
            subject = red_flags(combine(observations), rows)
            return (fitted_quote(subject, fit), *(item.row for item in fit.cars))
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


def _quote(
    q: CarQuery,
    row: Row,
    rows: tuple[Row, ...],
    duplicates: dict[Row, int],
    excluded: Counter[str],
    *,
    other_subjects: tuple[Row, ...] = (),
) -> tuple[Row, ...]:
    zip_code = origin(q, row)
    fair = q.model_copy(
        update={
            "kind": "value",
            "topic": "fair",
            "zip": zip_code,
            "radius_mi": (q.radius_mi or 50) if zip_code else None,
        }
    )
    if row.kind == "listing" and sale_state(row) == "active":
        return tiered_fair(fair, row, rows, excluded, other_subjects=other_subjects)
    return fair_price(fair, rows, duplicates, excluded, selected=row)


def _can_fit(q: CarQuery, row: Row) -> bool:
    return q.market != "salvage" and channel(row) != "salvage" and active_listing(row)


def _compare_fits(
    q: CarQuery, subjects: tuple[Row, ...], rows: tuple[Row, ...]
) -> dict[ModelKey, FittedMarket]:
    groups: dict[ModelKey, list[Row]] = defaultdict(list)
    for row in subjects:
        if _can_fit(q, row) and (key := model_key(row)) is not None:
            groups[key].append(row)
    return {
        key: fit
        for key, group in groups.items()
        if (fit := fitted_market(q, tuple(group), rows, Counter())) is not None
    }


def _selected(
    q: CarQuery,
    selected: tuple[Row | None, ...],
    rows: tuple[Row, ...],
    duplicates: dict[Row, int],
    excluded: Counter[str],
) -> tuple[Row, ...]:
    if q.kind == "compare":
        subjects = by_vin(tuple(item for item in selected if item is not None))
        fits = _compare_fits(q, subjects, rows)
        return tuple(
            fitted_quote(red_flags(row, rows), fit)
            if _can_fit(q, row) and (key := model_key(row)) is not None and (fit := fits.get(key))
            else _quote(q, row, rows, duplicates, Counter(), other_subjects=subjects)[0]
            for row in subjects
        )
    if selected and (row := selected[0]) is not None:
        if _can_fit(q, row) and (fit := fitted_market(q, (row,), rows, excluded)):
            return (
                fitted_quote(red_flags(row, rows), fit),
                *(item.row for item in fit.cars),
            )
        return _quote(q, row, rows, duplicates, excluded)
    return _select(q, rows, duplicates, excluded)


def analyze(
    q: CarQuery,
    batches: tuple[Batch, ...],
    *,
    selected: tuple[Row | None, ...] | None = None,
) -> Report:
    """Return eligible rows in display order, with separate source and exclusion counts."""
    observations = tuple(row for batch in batches for row in batch.rows)
    if q.effective_topic == "complaints":
        # Raw denominator includes publisher repeats; grouping deduplicates by ODI.
        rows = observations
        duplicates: dict[Row, int] = {}
    else:
        rows, duplicates = stable_rows(observations)
    excluded: Counter[str] = Counter()
    selected_rows = (
        _select(q, rows, duplicates, excluded)
        if selected is None
        else _selected(q, selected, rows, duplicates, excluded)
    )
    rows = tuple(annotate_price(row) for row in selected_rows)
    if q.kind == "facts" and q.effective_topic == "recalls":
        visible = len(rows)
    elif selected is not None and q.effective_topic == "fair":
        visible = min(len(rows), 1)
    else:
        visible = min(len(rows), q.limit)
    return Report(
        rows=rows,
        coverage=tuple(dict.fromkeys(item for batch in batches for item in batch.coverage)),
        eligible=len(rows),
        shown=visible,
        excluded=tuple(
            (reason, excluded[reason])
            for reason in dict.fromkeys((*REASONS, *excluded))
            if excluded[reason]
        ),
        sources=refs(rows),
    )
