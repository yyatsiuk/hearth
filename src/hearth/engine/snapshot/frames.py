"""Attach out-of-process iframe snapshots to their actual DOM owner elements."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from itertools import groupby
from typing import TYPE_CHECKING

from playwright.async_api import CDPSession, Error, Frame, Page

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.snapshot.dom import flatten_dom, with_children
from hearth.engine.snapshot.frame_visibility import readable_frame_owners

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node

log = logging.getLogger(__name__)


def _shift(root: Node, x: float, y: float) -> Node:
    rect = replace(root.rect, x=root.rect.x + x, y=root.rect.y + y) if root.rect else None
    return replace(root, rect=rect, children=tuple(_shift(n, x, y) for n in root.children))


def _attach_nodes(root: Node, frames: Mapping[int, Node]) -> Node:

    def attach(node: Node) -> Node:
        children = tuple(attach(child) for child in node.children)
        if (
            node.backend_node_id is not None
            and node.backend_node_id in frames
            and node.tag in {"frame", "iframe"}
        ):
            child = frames[node.backend_node_id]
            if node.rect:
                child = _shift(child, node.rect.x, node.rect.y)
            children += (child,)
        return with_children(node, children)

    return attach(root)


def _attach(root: Node, frames: Mapping[int, Node]) -> Node:

    return flatten_dom(_attach_nodes(root, frames))


def _depth(frame: Frame) -> int:
    depth = 0
    while frame.parent_frame:
        frame = frame.parent_frame
        depth += 1
    return depth


async def _detach(session: CDPSession) -> None:
    try:
        await session.detach()
    except Error as exc:
        label = browser_error_label(exc)
        log.debug("Frame snapshot session closed (%s)", label)


async def attach_frames(
    page: Page,
    session: CDPSession,
    root: Node,
    read: Callable[[CDPSession, Frame], Awaitable[Node]],
    owners: dict[Frame, tuple[Frame, int]] | None = None,
) -> Node:
    """`owners` receives each attached frame's parent and place in it, parents first (steps.py)."""
    targets: dict[Frame, tuple[CDPSession, Node]] = {page.main_frame: (session, root)}
    eligible = {page.main_frame: await readable_frame_owners(session, root)}
    excluded: set[Frame] = set()
    owners = {} if owners is None else owners
    opened: list[CDPSession] = []
    capacity = asyncio.Semaphore(2)

    async def capture_one(frame: Frame) -> None:
        async with capacity:
            parent = frame.parent_frame
            while parent and parent not in targets and parent not in excluded:
                parent = parent.parent_frame
            if parent is None or parent in excluded:
                excluded.add(frame)
                return
            try:
                child_session = await page.context.new_cdp_session(frame)
                opened.append(child_session)
                tree = await child_session.send("Page.getFrameTree")
                owner = await targets[parent][0].send(
                    "DOM.getFrameOwner", {"frameId": tree["frameTree"]["frame"]["id"]}
                )
                # Late iframe owners absent from the captured parent can never receive this read.
                if owner["backendNodeId"] not in eligible[parent].readable:
                    excluded.add(frame)
                    return
                child = replace(await read(child_session, frame), frame_url=frame.url)
                targets[frame] = (child_session, child)
                eligible[frame] = await readable_frame_owners(
                    child_session,
                    child,
                    inherited_reveal=owner["backendNodeId"] in eligible[parent].revealable,
                )
                owners[frame] = (parent, owner["backendNodeId"])
            except Error as exc:
                # Same-process frames are already included by the parent's DOMSnapshot.
                label = browser_error_label(exc)
                log.debug("Frame has no separate snapshot target (%s)", label)

    try:
        # Slow sibling targets need not serialize capture (forum-blind-sd-tips trace).
        # Finish each depth first so nested frames attach to their already captured parent.
        for _, frames in groupby(sorted(page.frames, key=_depth), key=_depth):
            async with asyncio.TaskGroup() as group:
                for frame in frames:
                    if frame != page.main_frame:
                        group.create_task(capture_one(frame))
        attached: dict[Frame, Node] = {}
        for frame in reversed(list(targets)):
            children = {
                identifier: attached[child]
                for child, (parent, identifier) in owners.items()
                if parent == frame
            }
            root = targets[frame][1]
            attached[frame] = await asyncio.to_thread(_attach, root, children) if children else root
        return attached[page.main_frame]
    finally:
        # Cleanup talks to the same busy targets; bound parallelism here as well.
        for index in range(0, len(opened), 2):
            await asyncio.gather(*(_detach(child) for child in opened[index : index + 2]))
