"""Build chronological comparisons from individually attributed observations."""

import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from itertools import pairwise

from hearth.models import Frozen
from hearth.offers.cars.contracts import Ref
from hearth.offers.cars.history.observations import Observation

_LONG_GAP_DAYS = 365
_BRAND = re.compile(
    r"\b(?:salvage|rebuilt|reconstructed|branded|flood|lemon|junk|non[- ]repairable|parts only)\b",
    re.I,
)


class TimelineNote(Frozen):
    text: str
    refs: tuple[Ref, ...]
    priority: int = 0


def timeline(records: Iterable[Observation]) -> tuple[Observation, ...]:
    return tuple(
        sorted(
            dict.fromkeys(records),
            key=lambda item: (item.day is None, item.day, item.ref.url),
        )
    )


def states_seen(entries: tuple[Observation, ...]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(
            loc.rsplit(", ", 1)[-1].upper() for entry in entries if (loc := entry.location)
        )
    )


def _mileage(entries: tuple[Observation, ...]) -> list[TimelineNote]:
    readings: dict[date, list[Observation]] = defaultdict(list)
    for entry in entries:
        if entry.day and entry.miles is not None:
            readings[entry.day].append(entry)
    groups = [
        items
        for items in readings.values()
        if all(e.exact_mileage and e.miles == items[0].miles for e in items)
    ]
    notes = []
    high = None
    for i, items in enumerate(groups):
        end = items[0]
        assert end.day is not None and end.miles is not None
        if high is not None and high.miles is not None and high.miles > end.miles:
            notes.append(
                TimelineNote(
                    text=(
                        f"Odometer decreased · {high.miles:,} mi ({high.day})"
                        f" → {end.miles:,} mi ({end.day})"
                    ),
                    refs=(high.ref, end.ref),
                    priority=100,
                )
            )
        else:
            high = end
        if i and (start := groups[i - 1][0]).day is not None and start.miles is not None:
            change = end.miles - start.miles
            if change >= 0:
                annual = round(change * 365.25 / (end.day - start.day).days)
                notes.append(
                    TimelineNote(
                        text=f"{annual:,} mi/year · {start.day} to {end.day}",
                        refs=(start.ref, end.ref),
                    )
                )
    return notes


def _price_changes(entries: tuple[Observation, ...]) -> list[TimelineNote]:
    groups: dict[tuple[date, str], list[Observation]] = defaultdict(list)
    notes = []
    for entry in entries:
        if entry.price_change:
            old, changed = entry.price_change
            notes.append(
                TimelineNote(
                    text=f"Listing ask changed from ${old:,} to ${changed:,}", refs=(entry.ref,)
                )
            )
        if entry.day and entry.price_kind in {"ask", "sold"} and entry.price is not None:
            groups[entry.day, entry.price_kind].append(entry)
    last: dict[str, Observation] = {}
    for (_, kind), items in groups.items():
        if len({item.price for item in items}) != 1:
            continue
        new = items[0]
        before = last.get(kind)
        last[kind] = new
        if before and before.price != new.price:
            assert before.price is not None and new.price is not None
            change = new.price - before.price
            label = "ask" if kind == "ask" else "sale price"
            direction = "up" if change > 0 else "down"
            notes.append(
                TimelineNote(
                    text=(
                        f"{label.capitalize()} {direction} ${abs(change):,}"
                        f" · {before.day} to {new.day}"
                    ),
                    refs=(before.ref, new.ref),
                )
            )
    return notes


def insights(entries: tuple[Observation, ...]) -> tuple[TimelineNote, ...]:
    notes = _mileage(entries)
    for entry in entries:
        if entry.title and _BRAND.search(entry.title):
            notes.append(
                TimelineNote(text=f"Title brand · {entry.title}", refs=(entry.ref,), priority=95)
            )
    if first := next((entry for entry in entries if entry.auction), None):
        title = "Salvage auction appearance" if first.salvage_venue else "Auction appearance"
        when = f" · {first.day}" if first.day else ""
        notes.append(TimelineNote(text=title + when, refs=(first.ref,), priority=90))
    if (
        first
        and not first.salvage_venue
        and (other := next((entry for entry in entries if entry.salvage_venue), None))
    ):
        notes.append(
            TimelineNote(text="Salvage auction appearance", refs=(other.ref,), priority=90)
        )
    unique = {entry.day: entry for entry in reversed(entries) if entry.day}
    dated = tuple(unique[day] for day in sorted(unique))
    gaps = []
    for earlier, later in pairwise(dated):
        assert earlier.day is not None and later.day is not None
        span = (later.day - earlier.day).days
        if span >= _LONG_GAP_DAYS:
            gaps.append(
                (
                    span,
                    TimelineNote(
                        text=f"no public record between {earlier.day} and {later.day}",
                        refs=(earlier.ref, later.ref),
                        priority=80,
                    ),
                )
            )
    notes.sort(key=lambda note: -note.priority)
    gaps.sort(key=lambda pair: -pair[0])
    first_notes = [note for note in notes if note.priority]
    other_notes = [note for note in notes if not note.priority]
    return (*first_notes, *(gap for _, gap in gaps), *other_notes, *_price_changes(entries))


def spotlight(entries: tuple[Observation, ...], limit: int) -> tuple[Observation, ...]:
    """Keep flag-bearing rows when clipped and retain chronological order in the reply."""
    preference = sorted(
        entries,
        key=lambda entry: (
            not (entry.salvage_venue or (entry.title and _BRAND.search(entry.title))),
            not entry.auction,
            entry.day is None,
        ),
    )
    selected = frozenset(preference[:limit])
    return tuple(entry for entry in entries if entry in selected)


def price_text(price: Decimal) -> str:
    return f"${price:,.0f}" if price == price.to_integral_value() else f"${price:,.2f}"
