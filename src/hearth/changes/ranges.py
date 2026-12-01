"""Collapse left-out version lists into compact runs with counts (D4)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from hearth.changes.versions import parse_numeric


@dataclass(frozen=True, slots=True)
class _Parsed:
    prefix: str
    nums: tuple[int, ...]
    version: str
    entry: str

    @property
    def sort_key(self) -> tuple[int, ...]:
        # Pad 2-part versions (`6.0`) to 3 parts so they sort cleanly beside `6.0.1`.
        return (*self.nums, 0) if len(self.nums) == 2 else self.nums

    @property
    def line(self) -> tuple[str, int, int]:
        return (self.prefix, self.nums[0], self.nums[1])

    @property
    def is_line_start(self) -> bool:
        return len(self.nums) == 2 or all(n == 0 for n in self.nums[2:])


def collapse_versions(
    versions: Sequence[str],
    entries: Sequence[str],
    *,
    shown: Sequence[str] = (),
) -> list[str]:
    """Collapse runs of numeric versions into `'A to B (N releases)'`; keep others as-is.

    Versions are grouped by `(prefix, major, minor)` line so backport releases interleaved
    by publish date still collapse cleanly (e.g. `8.3.1 to 8.3.8 (8 releases)`). A run is
    split whenever a `shown` version sits strictly between two omitted versions, so a shown
    release is never implied to be omitted. Consecutive `X.Y.0` (or `X.Y`) singletons on
    the same major line also collapse when no shown version lies between them.
    """
    by_line: dict[tuple[str, int, int], list[_Parsed]] = {}
    unparsed: list[str] = []
    for version, entry in zip(versions, entries, strict=True):
        parsed = parse_numeric(version)
        if parsed is None:
            unparsed.append(entry)
            continue
        item = _Parsed(parsed[0], parsed[1], version, entry)
        by_line.setdefault(item.line, []).append(item)

    shown_by_major = _shown_index(shown)
    runs: list[list[_Parsed]] = []
    for line in sorted(by_line, key=lambda key: (key[1], key[2], key[0]), reverse=True):
        ordered = sorted(by_line[line], key=lambda item: item.sort_key)
        blockers = shown_by_major.get((line[0], line[1]), ())
        # Reverse the split runs so newest sub-run on a line appears first.
        runs.extend(reversed(_split_by_shown(ordered, blockers)))

    merged = _merge_line_starts(runs, shown_by_major)
    return [*(_format_run(run) for run in merged), *unparsed]


def _shown_index(shown: Sequence[str]) -> dict[tuple[str, int], tuple[tuple[int, ...], ...]]:
    grouped: dict[tuple[str, int], list[tuple[int, ...]]] = {}
    for version in shown:
        parsed = parse_numeric(version)
        if parsed is None:
            continue
        prefix, nums = parsed
        key = (*nums, 0) if len(nums) == 2 else nums
        grouped.setdefault((prefix, nums[0]), []).append(key)
    return {major: tuple(sorted(keys)) for major, keys in grouped.items()}


def _has_between(
    low: tuple[int, ...], high: tuple[int, ...], blockers: Sequence[tuple[int, ...]]
) -> bool:
    return any(low < blocker < high for blocker in blockers)


def _split_by_shown(
    ordered: list[_Parsed], blockers: Sequence[tuple[int, ...]]
) -> list[list[_Parsed]]:
    if not ordered:
        return []
    result: list[list[_Parsed]] = [[ordered[0]]]
    for item in ordered[1:]:
        if _has_between(result[-1][-1].sort_key, item.sort_key, blockers):
            result.append([item])
        else:
            result[-1].append(item)
    return result


def _merge_line_starts(
    runs: list[list[_Parsed]],
    shown_by_major: dict[tuple[str, int], tuple[tuple[int, ...], ...]],
) -> list[list[_Parsed]]:
    """Collapse adjacent `X.Y.0` / `X.Y` singletons on the same major line (newest first)."""
    merged: list[list[_Parsed]] = []
    idx = 0
    while idx < len(runs):
        run = runs[idx]
        if len(run) == 1 and run[0].is_line_start:
            group = [run[0]]
            major = (run[0].prefix, run[0].nums[0])
            blockers = shown_by_major.get(major, ())
            while (
                idx + 1 < len(runs)
                and len(runs[idx + 1]) == 1
                and runs[idx + 1][0].is_line_start
                and (runs[idx + 1][0].prefix, runs[idx + 1][0].nums[0]) == major
                and not _has_between(runs[idx + 1][0].sort_key, group[-1].sort_key, blockers)
            ):
                idx += 1
                group.append(runs[idx][0])
            # `group` was collected descending; format expects ascending [lowest .. highest].
            merged.append(list(reversed(group)))
        else:
            merged.append(run)
        idx += 1
    return merged


def _format_run(run: Sequence[_Parsed]) -> str:
    if len(run) == 1:
        return run[0].entry
    return f"{run[0].version} to {run[-1].version} ({len(run)} releases)"
