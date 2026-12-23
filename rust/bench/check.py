"""Is a parcel right? Runs its recorded cases in Rust and compares every answer with Python's.

usage: check.py PARCEL [PARCEL ...] [--set SET ...] [--only FUNCTION] [--limit PAGES] [--show
                PAGE:NUMBER]
       check.py --all

    identical   the same answer, down to every node, attribute and number
    waiting     stopped at a function of a parcel that is not ported yet (listed)
    left        Rust leaves such a page to today's Python (listed by reason)
    different   wrong: the first differences are shown, letters as x and digits as 9 unless the
                page is made up
    missing     the parcel's `call` does not know the function yet
Ends with 0 when nothing is different or missing.
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pages
import rustlib
import source_map
import zstandard
from parcels import PARCELS, rust_function

SHOWN = 6


def functions(parcel: str) -> list[str]:
    return sorted(rust_function(key) for key in source_map.recorded((parcel,)))


def request(parcel: str, file: Path, names: list[str], times: int, extra: str = "") -> bytes:
    clock = file.with_name(file.name.replace(".case.zst", ".time"))
    python = clock.read_bytes() if clock.exists() else b""
    is_open = int(file.parent.name in pages.OPEN)
    head = f"{parcel} {is_open} {times} {','.join(names)} {extra}".strip() + "\n"
    return (
        head.encode()
        + struct.pack("<I", len(python) // 8)
        + python
        + zstandard.ZstdDecompressor().decompress(file.read_bytes())
    )


def files(sets: list[str], limit: int) -> list[Path]:
    found = [f for name in sets for f in sorted((pages.HOME / name).glob("*.case.zst"))[:limit]]
    if not found:
        raise SystemExit(f"no recordings in {pages.HOME}; run record.py first")
    return found


def check(parcel: str, a: argparse.Namespace) -> int:
    skip = os.environ.get(
        "HEARTH_RUST_SKIP", ""
    ).split()  # functions checked on another folder of recordings
    names = [n for n in functions(parcel) if (not a.only or a.only in n) and n not in skip]
    if not names:
        raise SystemExit(f"{parcel} has no function {a.only}")
    sums: dict[str, Counter[str]] = defaultdict(Counter)
    notes: dict[str, Counter[str]] = {"waiting": Counter(), "left": Counter()}
    wrong: list[str] = []
    seen: Counter[str] = Counter()
    for file in files(a.set, a.limit):
        try:
            reply = rustlib.call("check", request(parcel, file, names, a.times)).decode()
        except rustlib.LeftToPython as why:
            notes["left"][f"whole page: {why}"] += 1
            continue
        for row in filter(None, reply.split("\n")):
            kind, name, *rest = row.split("\t")
            if kind == "sum":
                keys = ("identical", "waiting", "left", "different", "missing", "rust", "python")
                sums[name].update(dict(zip(keys, map(int, rest), strict=True)))
                continue
            number, what, path, python, rust = rest
            if what in notes:
                notes[what][path] += 1
                continue
            seen[name] += 1
            if seen[name] <= 2:
                page = f"{file.parent.name}/{file.name.removesuffix('.case.zst')}:{number}"
                wrong.append(
                    f"  {name}  {page}  {what}{path}\n    Python  {python}\n    Rust    {rust}"
                )
    return report(parcel, names, sums, notes, wrong)


def report(
    parcel: str,
    names: list[str],
    sums: dict[str, Counter[str]],
    notes: dict[str, Counter[str]],
    wrong: list[str],
) -> int:
    whole: Counter[str] = Counter()
    print(f"\n{parcel}: {PARCELS[parcel][0] if parcel in PARCELS else 'joint pieces'}")
    print(
        f"  {'function':52} {'identical':>9} {'waiting':>8} {'left':>6} {'different':>9} "
        f"{'missing':>8} {'Python ms':>10} {'Rust ms':>8}"
    )
    for name in sorted({*names, *sums}):
        s = sums.get(name)
        if s is None:
            if not name.split(".")[1][0].isupper():  # a class is asked for because of its methods
                print(f"  {name:52} {'-':>9}  not called on these pages")
            continue
        whole.update(s)
        print(
            f"  {name:52} {s['identical']:9} {s['waiting']:8} {s['left']:6} "
            f"{s['different']:9} {s['missing']:8} {s['python'] / 1e6:10.2f} "
            f"{s['rust'] / 1e6:8.2f}"
        )
    share = (
        f"Rust takes {100 * whole['rust'] / whole['python']:.0f}% of Python's time on them"
        if whole["python"]
        else "no times recorded (record.py --time)"
    )
    print(
        f"  together: {whole['identical']} identical, {whole['waiting']} waiting, "
        f"{whole['left']} left to Python, {whole['different']} different, "
        f"{whole['missing']} missing; {share}"
    )
    for kind, held in notes.items():
        for why, count in held.most_common(12):
            print(f"  {kind}: {why} ({count})")
    print("\n".join(wrong[:SHOWN]))
    return whole["different"] + whole["missing"]


def show(parcel: str, place: str) -> None:
    page, number = place.rsplit(":", 1)
    file = pages.HOME / f"{page}.case.zst"
    print(rustlib.call("show", request(parcel, file, functions(parcel), 1, number)).decode())


def main() -> None:
    ask = argparse.ArgumentParser()
    ask.add_argument("parcels", nargs="*")
    ask.add_argument("--all", action="store_true")
    ask.add_argument(
        "--set", nargs="+", default=[s for s in pages.SETS if (pages.HOME / s).is_dir()]
    )
    ask.add_argument("--only", default="")
    ask.add_argument("--limit", type=int, default=10_000)
    ask.add_argument("--times", type=int, default=1, help="runs of each case; the best counts")
    ask.add_argument("--show", default="", metavar="PAGE:NUMBER")
    a = ask.parse_args()
    known = [*PARCELS, "shared"]
    chosen = [p for p in known if p != "join"] if a.all else a.parcels
    if not chosen or not {*chosen} <= {*known}:
        raise SystemExit(f"which parcel? one of {' '.join(known)}")
    if a.show:
        return show(chosen[0], a.show)
    sys.exit(1 if sum(check(parcel, a) for parcel in chosen) else 0)


if __name__ == "__main__":
    main()
