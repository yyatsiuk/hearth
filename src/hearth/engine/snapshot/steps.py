"""What a Chrome capture was made of, kept only while the Rust page read is on (engine/core.py).

`page.capture` turns Chrome's reply into a tree and changes that tree with what it asks Chrome for
in between. Rust does the same work from the same material. `root` is the tree these steps lead to:
a reader that changed the tree since then no longer matches them, and its page stays with Python.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from hearth.engine.snapshot.numbers import NumberReading
    from hearth.engine.snapshot.page import Node

Reply = Mapping[str, Any]
Hidden = Mapping[int, Mapping[str, str]]
_kept = False


def keep(on: bool) -> None:
    """Whether captures from now on keep their steps: a reply of several megabytes for as long as
    its page lives.
    """
    global _kept  # noqa: PLW0603 - one switch for the process, set by engine/core.py
    _kept = on


def kept() -> bool:
    return _kept


@dataclass(frozen=True, slots=True)
class FrameSteps:
    """A frame with a target of its own. `parent` counts the capture's documents: 0 is the page, 1
    the first frame.
    """

    reply: Reply
    url: str
    hidden: Hidden
    parent: int
    owner: int


@dataclass(frozen=True, slots=True)
class Steps:
    reply: Reply
    root: Node
    hidden: Hidden = field(default_factory=dict)
    seen: frozenset[int] = frozenset()
    numbers: tuple[NumberReading, ...] = ()
    frames: tuple[FrameSteps, ...] = ()

    def head(self) -> dict[str, Any]:
        """The steps as JSON values; the replies themselves go beside them (`parts`)."""
        return {
            "hidden": self.hidden,
            "seen": sorted(self.seen),
            "numbers": [
                {"node_id": n.node_id, "text": n.text, "warning": n.warning} for n in self.numbers
            ],
            "frames": [
                {"url": f.url, "hidden": f.hidden, "parent": f.parent, "owner": f.owner}
                for f in self.frames
            ],
        }

    def parts(self) -> tuple[bytes, ...]:
        # Playwright has already parsed Chrome's reply; writing it again costs less than Python's
        # tree.
        return tuple(json.dumps(r).encode() for r in (self.reply, *(f.reply for f in self.frames)))
