"""Choose which release notes fit a character budget; pure, with exact size accounting.

Blocks shared by releases are printed once. When the resulting notes do not fit,
they are added in this order of preference (D4):

1. the newest release (newest stable release with notes, or newest pre-release if all
   releases are pre-releases);
2. every other release that starts a new major version (`X.0.0`), newest first;
3. every other release that starts a new minor version (`X.Y.0`), newest first;
4. patch releases, newest first;
5. pre-releases without a final release in the range, newest first.

Inside any entry that must be cut, sections under a breaking-change, migration, removal
or deprecation heading come first, then lines announcing one, then the rest in order;
every shown block carries its full parent heading chain, and the entry ends with a single
line stating how much was left out and where the full notes are. Left-out runs collapse
into compact ranges (`8.3.1 to 8.3.8 (8 releases)`).
"""

from __future__ import annotations

from collections import ChainMap
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from hearth.changes.notes import (
    Appearance,
    Block,
    including,
    render_blocks,
    rendered_chars,
    repeat_markers,
)
from hearth.changes.ranges import collapse_versions
from hearth.changes.versions import ReleaseKind, release_groups

PART_SEP = 2  # parts of the body are joined by a blank line
LEFT_OUT = "Notes left out to fit: "
NO_NOTES = "Without release notes: "
# The version list may take this share of the room when there are notes to show.
LISTING_SHARE = 0.6
# Fair-share floor per minor release so active minor lines keep substantive sections
# rather than fragmenting into ten one-line stubs (D4).
MINOR_SHARE_FLOOR = 600


@dataclass(frozen=True, slots=True)
class Item:
    """One release as the allocator sees it; texts are already sanitised for display."""

    title: str
    version: str
    entry: str  # "1.2.3 (2026-01-02)" in the version lists
    url: str | None
    blocks: tuple[Block, ...]
    download_start: int  # first deferred table, or len(blocks)
    kind: ReleaseKind
    full_chars: int = 0
    changelog_url: str | None = None
    notes_error: str | None = None


@dataclass(frozen=True, slots=True)
class Plan:
    """Kept block numbers per release, and the releases summarised as one range."""

    kept: Mapping[int, frozenset[int]] = field(default_factory=dict)
    collapsed: tuple[int, ...] = ()

    def listed(self, items: Sequence[Item], with_notes: bool) -> list[int]:
        return [
            i
            for i, item in enumerate(items)
            if i not in self.kept and i not in self.collapsed and bool(item.blocks) == with_notes
        ]

    def cut(self, items: Sequence[Item]) -> list[int]:
        return [i for i, kept in self.kept.items() if len(kept) < len(items[i].blocks)]


def cut_marker(item: Item, kept: Sequence[int], *, shown_chars: int | None = None) -> str:
    """One line saying how much of `item` was left out and where the full notes are."""
    total = item.full_chars or rendered_chars(item.blocks, range(len(item.blocks)))
    shown = rendered_chars(item.blocks, kept) if shown_chars is None else shown_chars
    omitted = max(1, total - shown)
    url = item.changelog_url or item.url
    where = f"; full notes: {url}" if url else ""
    return f"[notes cut: {omitted:,} of {total:,} chars left out{where}]"


def entry_chars(item: Item, kept: Sequence[int], markers: Mapping[int, str] | None = None) -> int:
    """Exact rendered character length of one release entry for sorted `kept` indices."""
    shown = rendered_chars(item.blocks, kept, markers=markers)
    length = len(item.title) + 1 + shown
    if len(kept) < len(item.blocks):
        length += 1 + len(cut_marker(item, kept, shown_chars=None if markers else shown))
    return length


def summary(items: Sequence[Item], collapsed: Sequence[int]) -> str:
    if not collapsed:
        return ""
    newest, oldest = items[min(collapsed)].entry, items[max(collapsed)].entry
    return f"Older releases not listed one by one: {len(collapsed)}, from {oldest} to {newest}."


def _listing_parts(
    items: Sequence[Item], kept_indices: Collection[int], collapsed: Sequence[int]
) -> list[str]:
    collapsed_set = frozenset(collapsed)
    left_with = [
        i
        for i, item in enumerate(items)
        if i not in kept_indices and i not in collapsed_set and item.blocks
    ]
    left_without = [
        i
        for i, item in enumerate(items)
        if i not in kept_indices and i not in collapsed_set and not item.blocks
    ]
    unread: dict[str, list[int]] = {}
    for i in left_without:
        if reason := items[i].notes_error:
            unread.setdefault(reason, []).append(i)
    left_without = [i for i in left_without if not items[i].notes_error]
    parts: list[str] = []
    if left_with:
        shown = [items[i].version for i in sorted(kept_indices)]
        collapsed_runs = collapse_versions(
            [items[i].version for i in left_with],
            [items[i].entry for i in left_with],
            shown=shown,
        )
        parts.append(LEFT_OUT + ", ".join(collapsed_runs))
    if left_without:
        parts.append(NO_NOTES + ", ".join(items[i].entry for i in left_without))
    for reason, indices in unread.items():
        entries = collapse_versions(
            [items[i].version for i in indices],
            [items[i].entry for i in indices],
            shown=[item.version for item in items if item.notes_error != reason],
        )
        parts.append(f"Release notes could not be read ({reason}): " + ", ".join(entries))
    if text := summary(items, collapsed):
        parts.append(text)
    return parts


def _joined_len(lengths: Sequence[int]) -> int:
    return sum(lengths) + PART_SEP * (len(lengths) - 1) if lengths else 0


def _body_len(entry_lens: Mapping[int, int], listing_len: int) -> int:
    kept_len = _joined_len(tuple(entry_lens.values()))
    if kept_len and listing_len:
        return kept_len + PART_SEP + listing_len
    return kept_len + listing_len


def _block_groups(item: Item) -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
    changes = item.blocks[: item.download_start]
    section = tuple(b for b, blk in enumerate(changes) if blk.section_key)
    inline = tuple(b for b, blk in enumerate(changes) if blk.key and not blk.section_key)
    ordinary = tuple(b for b, blk in enumerate(changes) if not blk.key)
    return section, inline, ordinary


class _Builder:
    """Mutable exact-size state inside `allocate`; converted to a frozen `Plan` on return."""

    def __init__(self, items: Sequence[Item], budget: int, collapsed: tuple[int, ...]) -> None:
        self.items = items
        self.budget = budget
        self.collapsed = collapsed
        self.kept: dict[int, set[int]] = {}
        self.seen: dict[str, Appearance] = {}
        self.entry_lens: dict[int, int] = {}
        self.listing_len = self._compute_listing(())

    def _compute_listing(self, kept_indices: Collection[int]) -> int:
        return _joined_len(
            [len(p) for p in _listing_parts(self.items, kept_indices, self.collapsed)]
        )

    def remaining(self) -> int:
        return self.budget - _body_len(self.entry_lens, self.listing_len)

    def _candidate_lengths(
        self,
        seen: Mapping[str, Appearance],
        index: int,
        candidate: Sequence[int],
        previous: Appearance | None,
    ) -> dict[int, int]:
        """Charge the first *displayed* release for the text, even if selected out of order."""
        item = self.items[index]
        markers = repeat_markers(seen, index, item.blocks, candidate)
        lengths = {**self.entry_lens, index: entry_chars(item, candidate, markers)}
        if previous and (owner := previous.first[0]) != index:
            old = self.items[owner]
            kept = sorted(self.kept[owner])
            lengths[owner] = entry_chars(old, kept, repeat_markers(seen, owner, old.blocks, kept))
        return lengths

    def try_keep(
        self,
        index: int,
        block: int,
        *,
        cap: int | None = None,
        opening_listing: int | None = None,
    ) -> bool:
        existing = self.kept.get(index)
        if existing is not None and block in existing:
            return False
        candidate = sorted((existing or set()) | {block})
        text = self.items[index].blocks[block].identity
        previous = self.seen.get(text)
        appearance = including(previous, index, block)
        seen = ChainMap({text: appearance}, self.seen)
        new_lens = self._candidate_lengths(
            seen, index, candidate, previous if previous != appearance else None
        )
        if cap is not None and new_lens[index] > cap:
            return False
        if existing is not None:
            new_listing = self.listing_len
        elif opening_listing is not None:
            new_listing = opening_listing
        else:
            new_listing = self._compute_listing((*self.kept, index))
        if _body_len(new_lens, new_listing) > self.budget:
            return False
        self.kept[index] = set(candidate)
        self.seen[text] = appearance
        self.entry_lens = new_lens
        self.listing_len = new_listing
        return True

    def fill(
        self,
        index: int,
        groups: Sequence[Sequence[int]],
        *,
        cap: int | None = None,
        ordered_tail: bool = True,
        allow_first_over_cap: bool = False,
    ) -> None:
        """Add blocks from each group; when `ordered_tail`, the final group stops at first miss."""
        if not any(groups):
            return
        # Adding the first block of `index` changes the left-out list the same way regardless
        # of which block is tried, so compute that new listing length once per `fill`.
        opening_listing = None if index in self.kept else self._compute_listing((*self.kept, index))
        last_group = len(groups) - 1
        for g_idx, group in enumerate(groups):
            stop_on_miss = ordered_tail and g_idx == last_group
            for block in group:
                if block in self.kept.get(index, ()):
                    continue
                use_cap = None if (allow_first_over_cap and index not in self.kept) else cap
                added = self.try_keep(index, block, cap=use_cap, opening_listing=opening_listing)
                if added:
                    opening_listing = None
                elif stop_on_miss and index in self.kept:
                    break

    def plan(self) -> Plan:
        return Plan(
            kept={index: frozenset(blocks) for index, blocks in self.kept.items()},
            collapsed=self.collapsed,
        )


def allocate(items: Sequence[Item], budget: int) -> Plan:
    """Allocate a shortened reply after the complete rendering has exceeded max_chars."""
    collapsed = _collapse_listing(items, budget)
    alloc = _Builder(items, budget, collapsed)
    visible = [i for i in range(len(items)) if i not in collapsed and items[i].blocks]
    if not visible:
        return alloc.plan()
    newest, majors, minors, patches, prereleases = release_groups(
        {i: items[i].kind for i in visible}
    )
    groups = {i: _block_groups(items[i]) for i in visible}
    _allocate_newest(
        alloc,
        newest,
        groups[newest],
        bool(majors or minors or patches or prereleases),
        len(majors) + len(minors),
    )
    _allocate_majors(alloc, majors, groups)
    _allocate_minors(alloc, minors, groups)
    for i in patches:
        sec, line, _ = groups[i]
        alloc.fill(i, (sec, line), ordered_tail=False)
    # Give any leftover budget back to the newest release before patch ordinary lines.
    alloc.fill(newest, groups[newest])
    for i in patches:
        alloc.fill(i, (groups[i][2],))
    for i in prereleases:
        alloc.fill(i, groups[i])
    for i in (newest, *majors, *minors, *patches, *prereleases):
        item = items[i]
        if item.download_start < len(item.blocks):
            alloc.fill(i, (range(item.download_start, len(item.blocks)),))
    return alloc.plan()


def _newest_need(items: Sequence[Item]) -> int:
    """Room for the newest release with notes to show its highest-priority first block."""
    with_notes = [i for i, item in enumerate(items) if item.download_start]
    if not with_notes:
        return 0
    stable = [i for i in with_notes if items[i].kind != "prerelease"]
    newest = items[stable[0] if stable else with_notes[0]]
    sec, line, ordinary = _block_groups(newest)
    first = (sec or line or ordinary)[0]
    return entry_chars(newest, (first,)) + PART_SEP


def _collapse_listing(items: Sequence[Item], budget: int) -> tuple[int, ...]:
    has_notes = any(item.blocks for item in items)
    allowed = int(budget * LISTING_SHARE) if has_notes else budget
    if (need := _newest_need(items)) and need <= budget // 2:
        allowed = min(allowed, budget - need)
    collapsed: list[int] = []
    while len(collapsed) < len(items):
        listing_len = _joined_len([len(p) for p in _listing_parts(items, (), collapsed)])
        if listing_len <= allowed:
            break
        collapsed.append(len(items) - 1 - len(collapsed))
    return tuple(collapsed)


def _allocate_newest(
    alloc: _Builder,
    newest: int,
    groups: tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]],
    has_others: bool,
    major_and_minor_count: int,
) -> None:
    if not has_others:
        alloc.fill(newest, groups)
        return
    room = alloc.remaining()
    # Leave room for major and minor releases before the newest release expands further,
    # while never giving the newest release less than a single minor's floor share.
    cap = (
        max(room // 3, min(MINOR_SHARE_FLOOR, room // 2))
        if major_and_minor_count >= 2
        else room // 2
    )
    alloc.fill(newest, groups, cap=max(0, cap), allow_first_over_cap=True)


def _allocate_majors(
    alloc: _Builder,
    majors: Sequence[int],
    groups: Mapping[int, tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]],
) -> None:
    if not majors:
        return
    # Pass 2a: fair-share breaking/migration sections (or foothold) so no major is dropped.
    for pos, i in enumerate(majors):
        rem = alloc.remaining()
        if rem <= 0:
            break
        share = rem // (len(majors) - pos)
        sec, line, ordinary = groups[i]
        if sec or line:
            alloc.fill(i, (sec, line), cap=share, ordered_tail=False, allow_first_over_cap=True)
        if i not in alloc.kept:
            alloc.fill(i, (ordinary,), cap=share, allow_first_over_cap=True)
    # Pass 2b: fill the rest of each major in order, fair-shared then greedy newest-first.
    for pos, i in enumerate(majors):
        rem = alloc.remaining()
        if rem <= 0:
            break
        cap = alloc.entry_lens.get(i, 0) + rem // (len(majors) - pos)
        alloc.fill(i, groups[i], cap=cap)
    for i in majors:
        alloc.fill(i, groups[i])


def _allocate_minors(
    alloc: _Builder,
    minors: Sequence[int],
    groups: Mapping[int, tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]],
) -> None:
    if not minors:
        return
    for pos, i in enumerate(minors):
        rem = alloc.remaining()
        if rem <= 0:
            break
        share = max(min(MINOR_SHARE_FLOOR, rem), rem // (len(minors) - pos))
        sec, line, ordinary = groups[i]
        if sec or line:
            alloc.fill(i, (sec, line), cap=share, ordered_tail=False)
        if i not in alloc.kept:
            alloc.fill(i, (ordinary,), cap=share)
    for i in minors:
        alloc.fill(i, groups[i])


def render_body(items: Sequence[Item], plan: Plan) -> str:
    parts: list[str] = []
    seen: dict[str, Appearance] = {}
    for index, selected in plan.kept.items():
        for b in selected:
            text = items[index].blocks[b].identity
            seen[text] = including(seen.get(text), index, b)
    for index in sorted(plan.kept):
        item = items[index]
        kept = sorted(plan.kept[index])
        markers = repeat_markers(seen, index, item.blocks, kept)
        lines = [item.title, *render_blocks(item.blocks, kept, markers=markers)]
        if len(kept) < len(item.blocks):
            lines.append(cut_marker(item, kept))
        parts.append("\n".join(lines))
    parts.extend(_listing_parts(items, plan.kept, plan.collapsed))
    return "\n\n".join(parts)
