"""The Python source of a parcel's items, module by module: what a builder ports.

usage: show.py PARCEL [MODULE-PART]   show.py --calls PARCEL   (the signatures of what it calls in
                              other parcels)
"""

from __future__ import annotations

import sys

import source_map
from parcels import parcel


def source(key: str) -> str:
    item, module = source_map.items()[key], source_map.load(key.split(":", maxsplit=1)[0])
    assert module
    return "\n".join(module.text.split("\n")[item.start - 1 : item.end])


def main() -> None:
    calls = "--calls" in sys.argv
    name, *part = [a for a in sys.argv[1:] if not a.startswith("--")]
    items = source_map.items()
    keys = [k for k in items if parcel(k) == name]
    if calls:
        used = {
            u
            for k in keys
            for u in items[k].uses
            if u in items and parcel(u) not in {name, "core", "join"}
        }
        keys = sorted(used, key=lambda k: (parcel(k), k))
    module, end = "", 0
    for key in sorted(keys, key=lambda k: (k.split(":")[0], items[k].start)):
        if part and part[0] not in key:
            continue
        if key.split(":")[0] != module:
            module, end = key.split(":")[0], 0
            print(f"\n# ===== {module} ({parcel(key)})")
        if items[key].start <= end:
            continue
        end = items[key].end
        text = source(key)
        if calls and items[key].kind != "Assign" and "def " in text:
            text = (
                text[: text.index("\n", text.index(":\n") if ":\n" in text else 0) + 1].rstrip()
                + "  ..."
            )
        print(text)


if __name__ == "__main__":
    main()
