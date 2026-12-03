"""Snapshot tree helpers, loaded on use.

The travel client (`hearth.offers.availability`) imports the modules that also read a rendered
page's tree in the daemon. Importing the snapshot reader with them would load the browser
library into every CLI call and MCP server (tests/unit/test_client_start.py).
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    from hearth.engine.snapshot.model import Node


def walk(node: Node) -> Iterator[Node]:
    from hearth.engine.snapshot.model import walk as _walk  # noqa: PLC0415

    return _walk(node)


def text_content(node: Node) -> str:
    from hearth.engine.snapshot.model import text_content as _text_content  # noqa: PLC0415

    return _text_content(node)


def _hidden(node: Node) -> bool:
    return (
        "hidden" in node.attrs
        or node.attrs.get("aria-hidden") == "true"
        or node.styles.get("display") == "none"
        or node.styles.get("opacity") == "0"
        or node.styles.get("visibility") in {"hidden", "collapse"}
        or bool(node.frame_url)
    )


def shown_branches(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        item = stack.pop()
        if not _hidden(item):
            yield item
            stack.extend(reversed(item.children))


def painted_card(node: Node) -> Node | None:
    """For pending pages, compare the final poll only to text painted on this card."""
    if _hidden(node) or (
        node.tag == "#text" and not (node.rect and node.rect.width > 0 and node.rect.height > 0)
    ):
        return None
    return replace(
        node, children=tuple(n for child in node.children if (n := painted_card(child)) is not None)
    )
