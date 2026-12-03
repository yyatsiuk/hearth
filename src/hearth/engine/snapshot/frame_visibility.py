"""Exclude only iframe branches that the distiller cannot read."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from playwright.async_api import CDPSession, Error

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FrameOwners:
    readable: frozenset[int]
    revealable: frozenset[int]


def _owner_paths(
    root: Node, inherited_reveal: bool
) -> tuple[dict[int, tuple[Node, ...]], frozenset[int], frozenset[int]]:
    # Snapshot imports frame capture; resolve its distiller dependency only at capture time.
    from hearth.engine.extract.distiller import _revealable  # noqa: PLC0415

    owners: dict[int, tuple[Node, ...]] = {}
    protected: set[int] = set()
    layoutless: set[int] = set()
    pending: list[tuple[Node, tuple[Node, ...], bool]] = [(root, (), inherited_reveal)]
    while pending:
        node, ancestors, reveal = pending.pop()
        # These semantic nodes pass their reveal protection to children in _visible_tree.
        reveal = (
            reveal or _revealable(node) or node.tag in {"math", "semantics", "annotation", "input"}
        )
        path = ancestors if reveal else (*ancestors, node)
        if node.tag in {"frame", "iframe"} and node.backend_node_id is not None:
            owners[node.backend_node_id] = path
            if reveal:
                protected.add(node.backend_node_id)
            if node.rect is None:
                layoutless.add(node.backend_node_id)
        pending.extend((child, path, reveal) for child in node.children)
    return owners, frozenset(protected), frozenset(layoutless)


def _known_hidden(node: Node) -> bool:
    return (
        node.styles.get("display") == "none"
        or node.styles.get("visibility") in {"hidden", "collapse"}
        or (node.styles.get("opacity") == "0" and not node.was_visible)
    )


async def _computed_hidden(session: CDPSession, nodes: dict[int, Node]) -> frozenset[int]:
    document = await session.send("DOM.getDocument", {"depth": 0})
    identifiers = list(nodes)
    pushed = await session.send(
        "DOM.pushNodesByBackendIdsToFrontend", {"backendNodeIds": identifiers}
    )
    # One query per kind avoids per-frame remote calls on Blind's hundreds of hidden children.
    hidden = await session.send(
        "DOM.getNodesForSubtreeByStyle",
        {
            "nodeId": document["root"]["nodeId"],
            "computedStyles": [
                {"name": "display", "value": "none"},
                {"name": "visibility", "value": "hidden"},
                {"name": "visibility", "value": "collapse"},
            ],
            "pierce": True,
        },
    )
    transparent = await session.send(
        "DOM.getNodesForSubtreeByStyle",
        {
            "nodeId": document["root"]["nodeId"],
            "computedStyles": [{"name": "opacity", "value": "0"}],
            "pierce": True,
        },
    )
    hidden_ids, transparent_ids = set(hidden["nodeIds"]), set(transparent["nodeIds"])
    return frozenset(
        backend
        for backend, frontend in zip(identifiers, pushed["nodeIds"], strict=True)
        if frontend
        and (
            frontend in hidden_ids
            or (frontend in transparent_ids and not nodes[backend].was_visible)
        )
    )


async def readable_frame_owners(
    session: CDPSession, root: Node, *, inherited_reveal: bool = False
) -> FrameOwners:
    owner_paths, protected, layoutless = _owner_paths(root, inherited_reveal)
    paths = {
        owner: path
        for owner, path in owner_paths.items()
        if not any(_known_hidden(node) for node in path)
    }
    candidates = {
        node.backend_node_id: node
        for owner, path in paths.items()
        if owner in layoutless
        for node in path
        if node.rect is None and node.backend_node_id is not None and not node.tag.startswith("#")
    }
    if not candidates:
        return FrameOwners(frozenset(paths), protected)
    try:
        hidden = await _computed_hidden(session, candidates)
    except Error as exc:
        # Detached/dynamically replaced nodes are unknown, not evidence for dropping content.
        log.debug("Frame owner visibility unavailable (%s)", type(exc).__name__)
        return FrameOwners(frozenset(paths), protected)
    readable = frozenset(
        owner
        for owner, path in paths.items()
        # A later style change cannot erase an iframe with layout in the captured snapshot.
        if owner not in layoutless or not any(node.backend_node_id in hidden for node in path)
    )
    return FrameOwners(readable, protected)
