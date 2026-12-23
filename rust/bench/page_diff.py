"""One open page through hearth's switch both ways, and the lines of its Markdown that differ.
usage: page_diff.py made-up/made-00017"""

from __future__ import annotations

import difflib
import sys
from pathlib import Path

import by_python
import join_check
import pages
import rustlib

from hearth.engine import core


def main() -> None:
    which, _, wanted = sys.argv[1].partition("/")
    if which not in join_check.OPEN:
        raise SystemExit("only pages with invented text")
    library = Path(rustlib.built())
    if rustlib.TRIAL:
        by_python.register(rustlib.call)
    read = next(r for n, r in pages.pages(which) if n == wanted)
    texts = {}
    for mode in ("python", "rust"):
        core.use(mode, library)
        texts[mode] = join_check.fields(read())["markdown"].split("\n")
    print(
        "\n".join(
            line[:300]
            for line in difflib.unified_diff(
                texts["python"], texts["rust"], "Python", "Rust", lineterm="", n=3
            )
        )
    )


if __name__ == "__main__":
    main()
