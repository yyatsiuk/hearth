"""A changed Python page read must not leave people with a library that reads differently."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from hearth.engine import core

RUST = Path(__file__).resolve().parents[3] / "rust"


def test_the_page_read_did_not_change_without_a_new_interface_number() -> None:
    told = subprocess.run(
        [sys.executable, "in_step.py"],
        cwd=RUST / "bench",
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    assert told.stdout == "in step\n", (
        "The page read changed in the modules below. If a page can read differently, raise "
        "INTERFACE in engine/core.py and run rust/bench/in_step.py --write: Python then reads "
        "every page until a library with that number is released. If no page can, run it with "
        f"--write --same.\n{told.stdout}"
    )
    kept = json.loads((RUST / "core/in_step.json").read_text(encoding="utf-8"))
    assert kept["interface"] == core.INTERFACE
