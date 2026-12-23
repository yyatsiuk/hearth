"""Recover hidden subtree boundaries that deferred layout omits from DOMSnapshot."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from playwright.async_api import CDPSession

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node

# Bounded so a page with thousands of hidden nodes cannot queue an unbounded protocol burst.
_IN_FLIGHT = 32
_HIDDEN_STYLES = (
    ("display", "none"),
    ("visibility", "hidden"),
    ("visibility", "collapse"),
    ("content-visibility", "hidden"),
)


def _roots(root: Node) -> tuple[int, ...]:
    identifiers: list[int] = []
    pending = [root]
    while pending:
        node = pending.pop()
        if node.styles.get("content-visibility") == "auto" and node.backend_node_id is not None:
            identifiers.append(node.backend_node_id)
        else:
            pending.extend(node.children)
    return tuple(identifiers)


def _mark_hidden(root: Node, values: Mapping[int, Mapping[str, str]]) -> Node:
    if not values:
        return root
    styles = {**root.styles, **values.get(root.backend_node_id or -1, {})}
    return replace(
        root,
        styles=styles,
        children=tuple(_mark_hidden(child, values) for child in root.children),
    )


async def _send_all(
    session: CDPSession, method: str, params: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Pipeline independent read-only queries instead of paying one round trip each."""
    limit = asyncio.Semaphore(_IN_FLIGHT)

    async def send(value: dict[str, Any]) -> dict[str, Any]:
        async with limit:
            return await session.send(method, value)

    # gather keeps the original exception type, which callers match to retry a navigated page.
    return await asyncio.gather(*(send(value) for value in params))


async def restore_hidden_styles(
    session: CDPSession, root: Node, found: dict[int, dict[str, str]] | None = None
) -> Node:
    """`found` receives the styles by node, for a capture that keeps its steps (steps.py)."""
    roots = await asyncio.to_thread(_roots, root)
    if not roots:
        return root
    # DOMSnapshot only records styles for layout nodes; query only deferred subtrees.
    await session.send("DOM.getDocument", {"depth": 0})
    pushed = await session.send("DOM.pushNodesByBackendIdsToFrontend", {"backendNodeIds": roots})
    groups = (("display", "none", _HIDDEN_STYLES), ("opacity", "0", (("opacity", "0"),)))
    queries = [
        (identifier, property_name, property_value, filters)
        for identifier in pushed["nodeIds"]
        for property_name, property_value, filters in groups
    ]
    # Stripe has 13 deferred roots and ~120 hidden nodes: sequential calls took ~360 ms.
    answers = await _send_all(
        session,
        "DOM.getNodesForSubtreeByStyle",
        [
            {
                "nodeId": identifier,
                "computedStyles": [{"name": name, "value": value} for name, value in filters],
                "pierce": True,
            }
            for identifier, _, _, filters in queries
        ],
    )
    hidden: dict[int, dict[str, str]] = {}
    for (_, property_name, property_value, _), matches in zip(queries, answers, strict=True):
        for node_id in matches["nodeIds"]:
            hidden.setdefault(node_id, {})[property_name] = property_value
    described = await _send_all(
        session, "DOM.describeNode", [{"nodeId": node, "depth": 0} for node in hidden]
    )
    backend_values = {
        result["node"]["backendNodeId"]: styles
        for result, styles in zip(described, hidden.values(), strict=True)
    }
    if found is not None:
        found.update(backend_values)
    return await asyncio.to_thread(_mark_hidden, root, backend_values)
