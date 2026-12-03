"""Join public asking-price observations without merging distinct known VINs."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

from hearth.offers.cars.contracts import Row
from hearth.offers.cars.model_variants import model_fits

from .evidence import (
    claims,
    combine,
    compatible_identity,
    exact_miles,
    identity,
    label,
    labels,
    model_year,
    sale_state,
    sourced,
)
from .market_model import trim_word

SAME_ODOMETER = "same car (matching year and odometer)"
type ModelKey = tuple[str, str]
type OdometerKey = tuple[ModelKey, int, int, str]


def name_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def model_key(row: Row) -> ModelKey | None:
    make, model = (name_key(label(row, field) or "") for field in ("make", "model"))
    return (make, model) if make and model else None


def fits_subject_model(subject: Row, row: Row) -> bool:
    """Same make, and the row names the subject's model or its base showing the variant."""
    key, found, asked = model_key(subject), model_key(row), label(subject, "model")
    if key is None or found is None or asked is None or found[0] != key[0]:
        return False
    # A base-model row ("CR-V", trim "Hybrid EX") fits a subject named "CR-V Hybrid".
    return model_fits(
        asked, labels(row, "model"), labels(row, "trim"), labels(row, "fuel"), key=name_key
    )


def row_trim(row: Row) -> str | None:
    words = {trim_word(trim) for trim in labels(row, "trim")}
    return next(iter(words)) if len(words) == 1 else None


def _odometer_key(row: Row) -> OdometerKey | None:
    model, year, miles, trim = model_key(row), model_year(row), exact_miles(row), row_trim(row)
    # Round odometers, conflicting fields and unknown trims are weak identity signals.
    if model and year is not None and miles is not None and miles % 1000 and trim:
        return model, year, miles, trim
    return None


def listing_keys(row: Row) -> frozenset[str]:
    return frozenset(
        f"{(p.hostname or '').removeprefix('www.')}{p.path.rstrip('/')}?{p.query}#{p.fragment}"
        for claim in claims(row, "listing_url")
        if (p := urlsplit(str(claim.value))).hostname and p.path
    )


def _vin_conflict(rows: tuple[Row, ...]) -> bool:
    return len({vin for row in rows for vin in labels(row, "vin")}) > 1


def same_offer(left: Row, right: Row) -> bool:
    if left.key == right.key or listing_keys(left) & listing_keys(right):
        return True
    if (vin := identity(left)) is not None and vin == identity(right):
        return compatible_identity((left, right))
    key = _odometer_key(left)
    return key is not None and key == _odometer_key(right) and not _vin_conflict((left, right))


def _strong_groups(rows: tuple[Row, ...]) -> tuple[tuple[Row, ...], ...]:
    groups: dict[tuple[str, str], list[Row]] = defaultdict(list)
    link_vins: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        if vin := identity(row):
            for link in listing_keys(row):
                link_vins[link].add(vin)
    for row in rows:
        links = listing_keys(row)
        known = {vin for link in links for vin in link_vins[link]}
        if vin := identity(row) or (next(iter(known)) if len(known) == 1 else None):
            key = ("vin", vin)
        elif len(links) == 1:
            key = ("link", next(iter(links)))
        else:
            key = ("row", row.key)
        groups[key].append(row)
    return tuple(tuple(group) for group in groups.values())


def offer_groups(rows: tuple[Row, ...]) -> tuple[tuple[Row, ...], ...]:
    """Group active listings by VIN or URL first, then exact non-round odometer."""
    buckets: dict[OdometerKey, list[tuple[Row, ...]]] = defaultdict(list)
    result: list[tuple[Row, ...]] = []
    for group in _strong_groups(rows):
        if not compatible_identity(group) or _vin_conflict(group):
            result.extend((row,) for row in group)
            continue
        keys = {_odometer_key(row) for row in group}
        key = next(iter(keys)) if len(keys) == 1 else None
        if key is not None:
            buckets[key].append(group)
        else:
            result.append(group)
    for groups in buckets.values():
        combined = tuple(row for group in groups for row in group)
        if _vin_conflict(combined):
            result.extend(groups)
        else:
            result.append(combined)
    return tuple(result)


def joined_offer(group: tuple[Row, ...]) -> Row:
    if len(group) == 1:
        return group[0]
    vin = next((vin for row in group if (vin := identity(row)) is not None), None)
    keys = [_odometer_key(row) for row in group]
    fuzzy = (
        keys[0] is not None
        and len(set(keys)) == 1
        and not all(identity(row) for row in group)
        and len({link for row in group for link in listing_keys(row)}) > 1
    )
    row = combine(group, key=f"vin/{vin}" if vin else None)
    if fuzzy:
        row = row.model_copy(
            update={
                "claims": (*row.claims, sourced("offer_join", SAME_ODOMETER, row.refs)),
            }
        )
    return row


def active_listing(row: Row) -> bool:
    return row.kind == "listing" and sale_state(row) == "active"
