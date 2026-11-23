"""Snapshot tree helpers, loaded on use.

The travel client (`hearth.availability`) imports the modules that also read a rendered
page's tree in the daemon. Importing the snapshot reader with them would load the browser
library into every CLI call and MCP server (tests/unit/test_client_start.py).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hearth.engine.snapshot import Node


def walk(node: Node) -> Iterator[Node]:
    from hearth.engine.snapshot import walk as _walk  # noqa: PLC0415

    return _walk(node)


def text_content(node: Node) -> str:
    from hearth.engine.snapshot import text_content as _text_content  # noqa: PLC0415

    return _text_content(node)
