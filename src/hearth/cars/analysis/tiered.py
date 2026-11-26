"""Select the narrowest public asking-price sample with enough distinct listings."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urlsplit

from hearth.cars.contracts import CarQuery, Row

from .evidence import (
    claims,
    combine,
    identity,
    label,
    labels,
    mileage_interval,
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
from .market import Comparable, comp, price_terms, title
from .selection import in_bounds, listing_distances, price

_MINIMUM = 5
_TRIM_FIELDS = ("body", "fuel", "drivetrain", "generation")
_UNKNOWN = {None, "unknown", "not stated", "unspecified", "unverified"}
_BRANDED = re.compile(r"\b(?:salvage|rebuilt|flood|junk|branded|total loss)\b", re.I)


@dataclass(frozen=True, slots=True)
class _Tier:
    name: str
    year_delta: int
    radius: int | None


def _tiers(q: CarQuery) -> tuple[_Tier, ...]:
    radius = q.radius_mi or 50
    if not q.zip:
        return (
            _Tier("source coverage, year ±1", 1, None),
            _Tier("source coverage, year ±2", 2, None),
        )
    return (
        *(_Tier(f"{radius * n:,} mi, year ±1", 1, radius * n) for n in (1, 2, 4)),
        _Tier(f"{radius * 4:,} mi, year ±2", 2, radius * 4),
        _Tier("widest source coverage, year ±2", 2, None),
    )


def _key(row: Row) -> str:
    links = claims(row, "listing_url")
    if len(links) == 1:
        p = urlsplit(str(links[0].value))
        return f"{(p.hostname or '').removeprefix('www.')}{p.path.rstrip('/')}#{p.fragment}"
    return row.key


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
    if _key(row) == _key(subject) or (identity(subject) and identity(row) == identity(subject)):
        return "subject listing"
    if row.kind != "listing" or sale_state(row) != "active":
        return "sale state"
    if any(
        not label(subject, f)
        or {re.sub(r"[^a-z0-9]", "", v) for v in labels(row, f)}
        != {re.sub(r"[^a-z0-9]", "", label(subject, f) or "")}
        for f in ("make", "model")
    ):
        return "different model"
    subject_year, year = numeric(subject, "year"), numeric(row, "year")
    if year is None or subject_year is None or abs(year - subject_year) > 2:
        return "model year outside ±2"
    if not _mileage(row):
        return "mileage unavailable or conflicting"
    if price(row) is None or (q.price_usd and not in_bounds(price(row) or Decimal(0), q.price_usd)):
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
    q: CarQuery, subject: Row, rows: tuple[Row, ...], excluded: Counter[str]
) -> tuple[Comparable, ...]:
    groups: dict[str, list[Row]] = defaultdict(list)
    link_vins: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if vin := identity(row):
            link_vins[_key(row)].add(vin)
    for row in rows:
        if reason := _match(q, subject, row):
            excluded[reason] += 1
            continue
        link = _key(row)
        known = link_vins.get(link, set())
        if len(known) > 1:
            excluded["conflicting VINs on one listing"] += 1
            continue
        key = next(iter(known), link)
        groups[key].append(row)
    result = []
    for key, group in groups.items():
        if len({price(row) for row in group}) != 1:
            excluded["conflicting asks for one vehicle"] += len(group)
            continue
        combined = combine(tuple(group))
        if not _mileage(combined) or len({numeric(row, "year") for row in group}) != 1:
            excluded["conflicting identity or mileage"] += len(group)
            continue
        excluded["duplicate offer"] += len(group) - 1
        amount = price(combined)
        assert amount is not None
        evidence = refs((combined,))
        result.append(Comparable(combined, key, amount, "ask_usd", evidence))
    return tuple(sorted(result, key=lambda item: (item.amount, item.vin)))


def _distance(q: CarQuery, row: Row) -> Decimal | None:
    distances = [n for c in listing_distances(q, row) if (n := number(c, "mi")) is not None]
    return max(distances) if distances else None


def _tier_group(
    tier: _Tier, year: Decimal, pool: tuple[Comparable, ...], distances: dict[str, Decimal | None]
) -> tuple[Comparable, ...]:
    selected = []
    for item in pool:
        observed = numeric(item.row, "year")
        distance = distances[item.vin]
        if (
            observed is not None
            and abs(observed - year) <= tier.year_delta
            and (tier.radius is None or (distance is not None and distance <= tier.radius))
        ):
            selected.append(item)
    return tuple(selected)


def _sample_notes(
    subject: Row, group: tuple[Comparable, ...], distances: dict[str, Decimal | None]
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
    if unlocated := sum(distances[item.vin] is None for item in group):
        notes.append(f"distance unverified for {unlocated}")
    if no_vin := sum(identity(row) is None for row in rows):
        notes.append(f"{no_vin} without VIN, counted by listing")
    return " · ".join(notes)


def tiered_fair(
    q: CarQuery, subject: Row, rows: tuple[Row, ...], excluded: Counter[str]
) -> tuple[Row, ...]:
    subject = red_flags(subject, rows)
    if (year := numeric(subject, "year")) is None:
        return (_abstain(subject, ("subject model year",)),)
    pool = _pool(q, subject, rows, excluded)
    distances = {item.vin: _distance(q, item.row) for item in pool}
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
    amount = price(subject)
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
            subject, _key(subject), amount, "ask_usd", refs((subject,))
        )
        result = _verdict(q, comparison, group, tiered=True)
    return (
        result.model_copy(update={"claims": (*result.claims, *stats)}),
        *(item.row for item in group),
    )
