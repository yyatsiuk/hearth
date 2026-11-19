"""Choose which release notes fit a character budget; pure, with exact size accounting.

Every release is listed with its version and date. Notes are added block by block in this
order, each block only if it still fits:

1. the newest release with notes: its key blocks (breaking changes, removals,
   deprecations), then its other blocks up to half of the room left;
2. the key blocks of every other release, major and minor releases before patches,
   newest first within each;
3. the rest of the newest release's notes;
4. the other blocks of the other releases, in the order of step 2.

A release whose notes were not all kept ends with a marker naming its full notes. When
even the version list does not fit, the oldest versions are summarised as one range.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from hearth.changes.notes import Block

PART_SEP = 2  # parts of the body are joined by a blank line
LEFT_OUT = "Notes left out to fit: "
NO_NOTES = "Without release notes: "
# The version list may take this share of the room when there are notes to show.
LISTING_SHARE = 0.6


@dataclass(frozen=True, slots=True)
class Item:
    """One release as the allocator sees it; texts are already sanitised for display."""

    title: str
    entry: str  # "1.2.3 (2026-01-02)" in the version lists
    marker: str  # the line that ends a release whose notes were cut
    blocks: tuple[Block, ...]
    patch: bool


@dataclass(frozen=True, slots=True)
class Plan:
    """Kept block numbers per release, and the releases summarised as one range."""

    kept: Mapping[int, frozenset[int]] = field(default_factory=dict)
    collapsed: tuple[int, ...] = ()

    def keep(self, index: int, block: int) -> Plan:
        blocks = self.kept.get(index, frozenset()) | {block}
        return Plan({**self.kept, index: blocks}, self.collapsed)

    def collapse_next(self, count: int) -> Plan:
        return Plan(self.kept, (*self.collapsed, count - 1 - len(self.collapsed)))

    def listed(self, items: Sequence[Item], with_notes: bool) -> list[int]:
        return [
            i
            for i, item in enumerate(items)
            if i not in self.kept and i not in self.collapsed and bool(item.blocks) == with_notes
        ]

    def cut(self, items: Sequence[Item]) -> list[int]:
        return [i for i, kept in self.kept.items() if len(kept) < len(items[i].blocks)]


def list_cost(label: str, entries: Sequence[str]) -> int:
    if not entries:
        return 0
    return len(label) + sum(map(len, entries)) + 2 * (len(entries) - 1) + PART_SEP


def summary(items: Sequence[Item], collapsed: Sequence[int]) -> str:
    if not collapsed:
        return ""
    newest, oldest = items[min(collapsed)].entry, items[max(collapsed)].entry
    return f"Older releases not listed one by one: {len(collapsed)}, from {oldest} to {newest}."


def listing_cost(items: Sequence[Item], plan: Plan) -> int:
    text = summary(items, plan.collapsed)
    return (
        list_cost(LEFT_OUT, [items[i].entry for i in plan.listed(items, True)])
        + list_cost(NO_NOTES, [items[i].entry for i in plan.listed(items, False)])
        + (len(text) + PART_SEP if text else 0)
    )


def allocate(items: Sequence[Item], budget: int) -> Plan:
    plan = Plan()
    has_notes = any(item.blocks for item in items)
    allowed = int(budget * LISTING_SHARE) if has_notes else budget
    if (need := _newest_need(items)) and need <= budget // 2:
        # The list leaves room for the newest release's first block of notes.
        allowed = min(allowed, budget - need)
    # The oldest versions go first into one summarised range when the list is too long.
    while listing_cost(items, plan) > allowed and len(plan.collapsed) < len(items):
        plan = plan.collapse_next(len(items))
    room = budget - listing_cost(items, plan)
    listed = len(plan.listed(items, True))
    for index, block in _units(items, plan, room):
        cost = _cost(items, plan, index, block, listed)
        if cost <= room:
            room -= cost
            listed -= index not in plan.kept
            plan = plan.keep(index, block)
    return plan


def _newest_need(items: Sequence[Item]) -> int:
    """Room for the newest release with notes to show its first key (or first) block."""
    newest = next((item for item in items if item.blocks), None)
    if newest is None:
        return 0
    block = next((b for b in newest.blocks if b.key), newest.blocks[0])
    return len(newest.title) + PART_SEP + 1 + len(block.text) + 1 + len(newest.marker)


def _units(items: Sequence[Item], plan: Plan, room: int) -> list[tuple[int, int]]:
    visible = [i for i in range(len(items)) if i not in plan.collapsed and items[i].blocks]
    if not visible:
        return []
    newest, others = visible[0], visible[1:]
    ranked = sorted(others, key=lambda i: (items[i].patch, i))
    key = [(i, b) for i in ranked for b, block in enumerate(items[i].blocks) if block.key]
    rest = [(i, b) for i in ranked for b, block in enumerate(items[i].blocks) if not block.key]
    own = items[newest].blocks
    first = [(newest, b) for b, block in enumerate(own) if block.key]
    ordinary = [(newest, b) for b, block in enumerate(own) if not block.key]
    # The newest release takes at most half the room before the others' key blocks, and
    # always its first block, so its notes are never all left out for older releases.
    head = min(1, len(ordinary))
    spent = len(own[ordinary[0][1]].text) + 1 if head else 0
    while head < len(ordinary) and spent + len(own[ordinary[head][1]].text) <= room // 2:
        spent += len(own[ordinary[head][1]].text) + 1
        head += 1
    return [*first, *ordinary[:head], *key, *ordinary[head:], *rest]


def _cost(items: Sequence[Item], plan: Plan, index: int, block: int, listed: int) -> int:
    """Characters the reply grows by when this block is kept; `listed` counts the list."""
    item = items[index]
    kept = plan.kept.get(index, frozenset())
    completes = len(kept) + 1 == len(item.blocks)
    cost = 1 + len(item.blocks[block].text)
    if kept:
        return cost - (1 + len(item.marker) if completes else 0)
    # The release leaves the "left out" list (the whole list when it was the last entry)
    # and gets its own section.
    refund = len(item.entry) + (len(LEFT_OUT) + PART_SEP if listed == 1 else 2)
    section = len(item.title) + PART_SEP + cost + (0 if completes else 1 + len(item.marker))
    return section - refund


def render_body(items: Sequence[Item], plan: Plan) -> str:
    parts = []
    for index in sorted(plan.kept):
        item = items[index]
        lines = [item.title, *(item.blocks[b].text for b in sorted(plan.kept[index]))]
        if len(plan.kept[index]) < len(item.blocks):
            lines.append(item.marker)
        parts.append("\n".join(lines))
    for label, with_notes in ((LEFT_OUT, True), (NO_NOTES, False)):
        if listed := plan.listed(items, with_notes):
            parts.append(label + ", ".join(items[i].entry for i in listed))
    if text := summary(items, plan.collapsed):
        parts.append(text)
    return "\n\n".join(parts)
