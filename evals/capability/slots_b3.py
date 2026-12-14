"""One slice of a benchmark 3 row's slots, drawn by its own part (PROTOCOL-3, 2026-12-13).

Each family's seeded stream is keyed by (row, family), so two parts that both drew one family
would read the same order and keep the same pages. A slice must therefore hold every slot of
each family it touches. CSV and XLSX count as one family: a data slot that runs out of one
order continues in the other.
"""

import re

Slice = tuple[int, int]

_LINKED = {"csv": "csv/xlsx", "xlsx": "csv/xlsx"}


def parse(text: str) -> Slice:
    """FIRST-LAST, 1-based and inclusive."""
    found = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", text)
    if found is None:
        raise ValueError(f"--slots takes FIRST-LAST, e.g. 1-8, not {text!r}")
    first, last = int(found[1]), int(found[2])
    if not 1 <= first <= last:
        raise ValueError(f"--slots {text}: FIRST must be at least 1 and at most LAST")
    return first, last


def check(row: str, families: tuple[str, ...], chosen: Slice) -> None:
    """Refuse a slice past the row's end or one that splits a family's slots."""
    first, last = chosen
    if last > len(families):
        raise ValueError(f"{row} has {len(families)} slots; --slots {first}-{last} goes past")
    groups: dict[str, list[int]] = {}
    for n, family in enumerate(families, 1):
        groups.setdefault(_LINKED.get(family, family), []).append(n)
    for group, ordinals in groups.items():
        inside = [n for n in ordinals if first <= n <= last]
        if inside and len(inside) != len(ordinals):
            raise ValueError(
                f"--slots {first}-{last} splits {row}'s {group} slots "
                f"({ordinals[0]}-{ordinals[-1]}); two parts would share its stream"
            )


def within(chosen: Slice | None, n: int) -> bool:
    return chosen is None or chosen[0] <= n <= chosen[1]
