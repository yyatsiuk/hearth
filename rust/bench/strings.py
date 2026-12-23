"""Texts from the recordings, for `patterns_check.py --strings`: a seeded sample of up to 4,000
different ones.

usage: strings.py FILE   (a file outside the repository: it holds page text)
"""

from __future__ import annotations

import pickle
import random
import struct
import sys
from pathlib import Path

import pages
import zstandard

LIMIT, LONGEST = 4_000, 4_000


def main() -> None:
    held: set[str] = set()
    for file in sorted(pages.HOME.glob("*/*.case.zst")):
        raw = zstandard.ZstdDecompressor().decompress(file.read_bytes())
        count, _, _ = struct.unpack("<III", raw[4:16])
        sizes, at = struct.unpack(f"<{count}I", raw[16 : 16 + 4 * count]), 16 + 4 * count
        for size in sizes:
            if size > 2 and len(held) < 2_000_000:
                held.add(raw[at : at + size].decode("utf-8", "replace")[:LONGEST])
            at += size
    rnd = random.Random(1222)  # noqa: S311
    chosen = rnd.sample(sorted(held), min(LIMIT, len(held)))
    Path(sys.argv[1]).write_bytes(pickle.dumps(chosen))
    print(len(chosen), "texts of", len(held), "together", sum(map(len, chosen)), "characters")


if __name__ == "__main__":
    main()
