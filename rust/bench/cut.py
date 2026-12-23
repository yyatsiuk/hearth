"""The cut as a table: lines, functions the bench records, regular expressions, share of CPU,
calls into other parcels.

usage: cut.py [PROFILE.json]   (the profile holds own CPU for each function, from plan/prof.py)
"""

from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

import gen_patterns
import source_map
from parcels import PARCELS, parcel


def shares(path: Path) -> dict[str, Counter[str]]:
    """Percent of CPU by parcel, for each kind of page in the profile."""
    held = {}
    for name, run in json.loads(path.read_text()).items():
        total, by = sum(run["own"].values()), Counter()  # type: ignore[var-annotated]
        for key, seconds in run["own"].items():
            module, _, line = key.split(":")
            owner = next(
                (
                    k
                    for k, i in source_map.items().items()
                    if k.startswith(module + ":") and i.start <= int(line) <= i.end
                ),
                None,
            )
            by[parcel(owner) if owner else "elsewhere"] += 100 * seconds / total
        held[name] = by
    return held


def main() -> None:
    items = source_map.items()
    held = shares(Path(sys.argv[1])) if len(sys.argv) > 1 else {}
    made, left = gen_patterns.patterns()
    patterns, fancy = (
        Counter(parcel(p.key) for p in made),
        Counter(parcel(p.key) for p in made if not p.fast),
    )
    by_hand = Counter(parcel(f"{one.module}:{one.item}") for one, _ in left)
    soft: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for key, item in items.items():
        for used in item.uses:
            if (
                used in items
                and parcel(used) not in {parcel(key), "core", "shared", "join"}
                and parcel(key) != "join"
            ):
                soft[parcel(key)][parcel(used)].add(used.split(":")[1])
    print(
        "| parcel | lines | functions | patterns (fancy, by hand) |"
        + "".join(f" CPU % {k} |" for k in held)
        + " calls into |"
    )
    print("|---|---|---|---|" + "---|" * len(held) + "---|")
    for name in [*PARCELS, "shared"]:
        keys = {k for k in items if parcel(k) == name}
        calls = "; ".join(f"{p}: {', '.join(sorted(u))}" for p, u in sorted(soft[name].items()))
        print(
            (
                f"| {name} | {source_map.lines(keys)} | {len(source_map.recorded((name,)))} | "
                f"{patterns[name]} ({fancy[name]}, {by_hand[name]}) |"
            )
            + "".join(f" {by[name]:.1f} |" for by in held.values())
            + f" {calls} |"
        )


if __name__ == "__main__":
    main()
