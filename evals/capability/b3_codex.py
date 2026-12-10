"""Fail setup when Codex's built-in default effort is not the pin.

cx_default passes no effort flag and ignores the user config, so the effort in
the run is the one compiled into the Codex binary.
"""

import re
from pathlib import Path

from evals.capability.commands import Pins

_EFFORT = re.compile(rb'model_reasoning_effort = "([a-z]+)"')


def builtin_effort(binary: Path) -> str:
    found = {item for item in _EFFORT.findall(binary.read_bytes()) if isinstance(item, bytes)}
    if len(found) != 1:
        raise ValueError("Codex binary does not name one default effort")
    return found.pop().decode()


def require_effort(pins: Pins, binary: Path) -> None:
    configured = builtin_effort(binary)
    if configured != pins.effort:
        raise ValueError(
            f"Codex default effort {configured!r} differs from pins.effort {pins.effort!r}"
        )
