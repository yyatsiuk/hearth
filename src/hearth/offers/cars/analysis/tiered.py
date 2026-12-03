"""Use wide public asking-price samples, with narrow tiers for a median fallback."""

import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from hearth.offers.cars.contracts import CarQuery, Claim, Row

from .asking_fit import estimate_claims, group_ask, market_point, money
from .evidence import (
    claims,
    exact_miles,
    identity,
    label,
    labels,
    mileage_interval,
    model_year,
    number,
    numeric,
    refs,
    sale_state,
    sourced,
    uncertain_odometer,
    us_location,
)
from .fair import _abstain, _simultaneous, _verdict
from .flags import red_flags
from .market import Comparable, comp, comparables_area, price_terms, title
from .market_model import MarketModel, fit_market_model
from .offer_identity import (
    fits_subject_model,
    joined_offer,
    offer_groups,
    row_trim,
    same_offer,
)
from .selection import in_bounds, listing_distances, price
from .subjects import origin

_MINIMUM = 5
_WIDE_RADIUS = 200
_WIDE_YEARS = 3
_TRIM_FIELDS = ("body", "fuel", "drivetrain", "generation")
_UNKNOWN = {None, "unknown", "not stated", "unspecified", "unverified"}
_BRANDED = re.compile(r"\b(?:salvage|rebuilt|flood|junk|branded|total loss)\b", re.I)


@dataclass(frozen=True, slots=True)
class _Tier:
    name: str
    year_delta: int
    radius: int | None


def _tiers(q: CarQuery) -> tuple[_Tier, ...]:
    if not q.zip:
        return (_Tier("source coverage, year ±1", 1, None),)
    radius = q.radius_mi or 50
    radii = tuple(dict.fromkeys(min(_WIDE_RADIUS, radius * n) for n in (1, 2, 4)))
    return (
        *(_Tier(f"{distance:,} mi, year ±1", 1, distance) for distance in radii),
        _Tier("widest source coverage, year ±1", 1, None),
    )


def _mileage(row: Row) -> bool:
    spans = [mileage_interval(c) for c in claims(row, "miles")]
    valid = [span for span in spans if span is not None]
    return bool(
        valid
        and len(spans) == len(valid)
        and not uncertain_odometer(row)
        and max(lo for lo, _ in valid) <= min(hi for _, hi in valid)
    )


def _match(q: CarQuery, subject: Row, row: Row) -> str | None:  # noqa: PLR0911
    if row.kind != "listing" or sale_state(row) != "active":
        return "sale state"
    if not fits_subject_model(subject, row):
        return "different model"
    if not _mileage(row):
        return "mileage unavailable or conflicting"
    if (amount := price(row)) is None or (q.price_usd and not in_bounds(amount, q.price_usd)):
        return "asking price unavailable or outside bound"
    if labels(row, "country") and not us_location(row):
        return "outside the US"
    if _BRANDED.search(title(row) or "") and title(row) != title(subject):
        return "branded title"
    conditions = labels(row, "condition") | labels(row, "market")
    condition = label(subject, "condition") or q.market or "used"
    if ("new" in conditions and condition != "new") or (
        condition == "new" and conditions.intersection({"used", "cpo", "certified used"})
    ):
        return "different vehicle condition"
    if not _simultaneous((subject, row)):
        return "reads outside 24 hours"
    return None


def _pool(
    q: CarQuery,
    subjects: tuple[Row, ...],
    rows: tuple[Row, ...],
    excluded: Counter[str],
    *,
    years: int,
    other_subjects: tuple[Row, ...] = (),
) -> tuple[Comparable, ...]:
    anchors = (*subjects, *other_subjects)
    centers = tuple(year for subject in subjects if (year := model_year(subject)) is not None)
    candidates = []
    for row in rows:
        if any(same_offer(row, subject) for subject in anchors):
            excluded["subject listing"] += 1
            continue
        if reason := next(
            (reason for subject in subjects if (reason := _match(q, subject, row))), None
        ):
            excluded[reason] += 1
            continue
        year = model_year(row)
        if year is None or not any(abs(year - center) <= years for center in centers):
            excluded[f"model year outside ±{years}"] += 1
        else:
            candidates.append(row)
    result = []
    for group in offer_groups(tuple(candidates)):
        combined = joined_offer(group)
        if not _mileage(combined):
            excluded["conflicting identity or mileage"] += len(group)
            continue
        excluded["duplicate offer"] += len(group) - 1
        amount = group_ask(group)
        assert amount is not None
        key = identity(combined) or combined.key
        result.append(Comparable(combined, key, amount, "ask_usd", refs((combined,))))
    return tuple(sorted(result, key=lambda item: (item.amount, item.vin)))


def _distance(q: CarQuery, row: Row) -> Decimal | None:
    distances = [n for c in listing_distances(q, row) if (n := number(c, "mi")) is not None]
    return max(distances) if distances else None


def _tier_group(
    tier: _Tier, year: Decimal, pool: tuple[Comparable, ...], distances: dict[Row, Decimal | None]
) -> tuple[Comparable, ...]:
    selected = []
    for item in pool:
        observed = numeric(item.row, "year")
        distance = distances[item.row]
        if (
            observed is not None
            and abs(observed - year) <= tier.year_delta
            and (tier.radius is None or (distance is not None and distance <= tier.radius))
        ):
            selected.append(item)
    return tuple(selected)


def _sample_notes(
    subject: Row, group: tuple[Comparable, ...], distances: dict[Row, Decimal | None]
) -> str:
    rows = tuple(item.row for item in group)
    notes = ["asking prices"]
    if any(
        label(row, "trim") is None or label(row, "trim") != label(subject, "trim") for row in rows
    ):
        notes.append("trim not matched")
    if any(
        label(row, field) is None or label(row, field) != label(subject, field)
        for field in _TRIM_FIELDS
        for row in rows
    ):
        notes.append("configuration not matched")
    if unknown_title := sum(title(row) in _UNKNOWN for row in rows):
        notes.append(f"title not stated for {unknown_title}")
    if any(price_terms(row) != price_terms(subject) or None in price_terms(row) for row in rows):
        notes.append("fee or tax basis not matched")
    if unlocated := sum(distances[item.row] is None for item in group):
        notes.append(f"distance unverified for {unlocated}")
    if joined := sum(bool(claims(row, "offer_join")) for row in rows):
        notes.append(f"{joined} same car (matching year and odometer)")
    return " · ".join(notes)


@dataclass(frozen=True, slots=True)
class FittedMarket:
    model: MarketModel
    cars: tuple[Comparable, ...]
    scope: str
    area: str


def fitted_market(
    q: CarQuery,
    subjects: tuple[Row, ...],
    rows: tuple[Row, ...],
    excluded: Counter[str],
    *,
    allow_unlocalized: bool = False,
) -> FittedMarket | None:
    """Use the subject year windows together with one verified origin."""
    if not subjects or not any(model_year(subject) is not None for subject in subjects):
        return None
    zip_code = next((z for subject in subjects if (z := origin(q, subject))), None)
    if zip_code is None and not allow_unlocalized:
        return None
    area = q.model_copy(update={"zip": zip_code, "radius_mi": _WIDE_RADIUS})
    rejected: Counter[str] = Counter()
    pool = _pool(area, subjects, rows, rejected, years=_WIDE_YEARS)
    cars = []
    points = []
    distances = []
    for item in pool:
        distance = _distance(area, item.row)
        point = market_point(item.row, item.amount)
        if zip_code and (distance is None or distance > _WIDE_RADIUS):
            rejected["outside or unverified 200 mi radius"] += 1
        elif point is None:
            rejected["exact mileage or model year unavailable"] += 1
        else:
            cars.append(item)
            points.append(point)
            if distance is not None:
                distances.append(distance)
    if (model := fit_market_model(tuple(points))) is None or not _simultaneous(
        (*subjects, *(item.row for item in cars))
    ):
        return None
    excluded.update(rejected)
    low, high = model.year_bounds
    local = bool(distances and zip_code)
    scope = f"Years {low} to {high} within ±{_WIDE_YEARS} of subject years · " + (
        f"up to {_WIDE_RADIUS} mi from {zip_code} (farthest verified {round(max(distances)):,} mi)"
        if local
        else "U.S. listing sample · no local radius verified"
    )
    where = comparables_area(zip_code if local else None, _WIDE_RADIUS)
    return FittedMarket(model, tuple(cars), scope, where)


def fitted_quote(subject: Row, fit: FittedMarket) -> Row:
    amount = numeric(subject, "subject_ask_usd", "USD") or price(subject)
    evidence = refs((subject, *(item.row for item in fit.cars)))
    summary = (
        sourced("sample_scope", fit.scope, evidence),
        sourced("sample_area", fit.area, evidence),
        sourced("unique_vehicles", fit.model.sample_size, evidence, "count"),
    )
    derived: tuple[Claim, ...]
    if amount is None:
        estimate = fit.model.estimate(model_year(subject), exact_miles(subject), row_trim(subject))
        sample_evidence = refs(item.row for item in fit.cars)
        derived = (
            sourced("market_expected_usd", money(estimate.expected), sample_evidence, "USD"),
        )
        if estimate.unapplied:
            derived += (sourced("market_adjustments", " · ".join(estimate.unapplied), evidence),)
    else:
        derived = estimate_claims(fit.model, subject, amount, evidence)
    return subject.model_copy(update={"claims": (*subject.claims, *summary, *derived)})


def tiered_fair(
    q: CarQuery,
    subject: Row,
    rows: tuple[Row, ...],
    excluded: Counter[str],
    *,
    other_subjects: tuple[Row, ...] = (),
) -> tuple[Row, ...]:
    subject = red_flags(subject, rows)
    if (year := numeric(subject, "year")) is None:
        return (_abstain(subject, ("subject model year",)),)
    pool = _pool(q, (subject,), rows, excluded, years=1, other_subjects=other_subjects)
    distances = {item.row: _distance(q, item.row) for item in pool}
    tiers = _tiers(q)
    groups = tuple(_tier_group(tier, year, pool, distances) for tier in tiers)
    index = next((i for i, group in enumerate(groups) if len(group) >= _MINIMUM), len(tiers) - 1)
    group = groups[index]
    evidence = refs((subject, *(item.row for item in pool)))
    stats = (
        sourced(
            "tier_counts",
            " · ".join(f"{t.name}: {len(g)}" for t, g in zip(tiers, groups, strict=True)),
            evidence,
        ),
        sourced("market_tier", f"tier {index + 1} ({tiers[index].name})", evidence),
        sourced("market_notes", _sample_notes(subject, group, distances), evidence),
    )
    if omitted := len(pool) - len(group):
        excluded["outside selected tier"] += omitted
    amount = numeric(subject, "subject_ask_usd", "USD") or price(subject)
    incomplete = []
    if len(group) < _MINIMUM:
        incomplete.append("Fewer than five comparable listings")
    if not _mileage(subject):
        incomplete.append("one unambiguous subject mileage")
    if amount is None or sale_state(subject) != "active":
        incomplete.append("one active subject ask")
    if group and not _simultaneous((subject, *(item.row for item in group))):
        incomplete.append("selected observations span more than 24 hours")
    if incomplete or amount is None:
        result = _abstain(subject, tuple(incomplete), group)
    else:
        comparison = comp(subject) or Comparable(
            subject, subject.key, amount, "ask_usd", refs((subject,))
        )
        result = _verdict(q, comparison, group, tiered=True)
    return (
        result.model_copy(update={"claims": (*result.claims, *stats)}),
        *(item.row for item in group),
    )
