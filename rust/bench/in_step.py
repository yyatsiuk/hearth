"""Does the library still read pages as the Python code does? `core/in_step.json` holds a digest of
every Python module's part of the page read, and the interface number they belong to.
tests/unit/engine/test_core_in_step.py fails when one of them changes.

usage: in_step.py                 names what changed since the file was written
       in_step.py --write         the reading changed: raise INTERFACE in engine/core.py first;
                                  older libraries are then refused and Python reads
       in_step.py --write --same  the output did not change (a rename, a speed-up), proven with
                                  check.py or join_check.py
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import source_map

ROOT = Path(__file__).resolve().parents[2]
KEPT = ROOT / "rust/core/in_step.json"


def interface() -> int:
    """The number this hearth asks a library for."""
    found = re.search(
        r"^INTERFACE = (\d+)$",
        (ROOT / "src/hearth/engine/core.py").read_text(encoding="utf-8"),
        re.M,
    )
    assert found
    return int(found[1])


def _code(node: ast.stmt) -> str:
    """The code without comments, line breaks and docstrings: what cannot change a page."""
    for inner in ast.walk(node):
        if (
            isinstance(inner, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and ast.get_docstring(inner, clean=False) is not None
        ):
            inner.body = inner.body[1:] or [ast.Pass()]
    return ast.unparse(node)


def digests() -> dict[str, str]:
    parts: dict[str, list[str]] = defaultdict(list)
    for key in source_map.items():
        name, item = key.split(":")
        module = source_map.load(name)
        # The switch itself says nothing about how a page reads.
        if module is not None and name != "hearth.engine.core":
            parts[name].append(f"{item}\n{_code(module.items[item][0])}")
    return {
        name: hashlib.sha256("\n".join(texts).encode()).hexdigest()[:16]
        for name, texts in sorted(parts.items())
    }


def changed() -> list[str]:
    held, now = json.loads(KEPT.read_text(encoding="utf-8"))["modules"], digests()
    return sorted(name for name in held.keys() | now.keys() if held.get(name) != now.get(name))


def main() -> None:
    wrong = changed() if KEPT.exists() else []
    if "--write" in sys.argv:
        if (
            wrong
            and "--same" not in sys.argv
            and json.loads(KEPT.read_text(encoding="utf-8"))["interface"] == interface()
        ):
            raise SystemExit(
                "Raise INTERFACE in src/hearth/engine/core.py first, or say --same. "
                f"Changed: {', '.join(wrong)}"
            )
        KEPT.write_text(
            json.dumps({"interface": interface(), "modules": digests()}, indent=1) + "\n",
            encoding="utf-8",
        )
    sys.stdout.write("\n".join(wrong) + "\n" if wrong else "in step\n")


if __name__ == "__main__":
    main()
