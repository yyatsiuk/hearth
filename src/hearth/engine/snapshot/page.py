"""Immutable rendered trees, decoded from CDP's columnar snapshot format."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple

import zstandard
from playwright.async_api import CDPSession, Frame, Page, Response
from pydantic import BaseModel, ConfigDict, Field

from hearth.engine.snapshot.articles import ArticleHistory, restore_articles
from hearth.engine.snapshot.cdp_reply import send_unwrapped
from hearth.engine.snapshot.deferred import restore_hidden_styles
from hearth.engine.snapshot.direct_line import open_session
from hearth.engine.snapshot.dom import flatten_dom, with_children
from hearth.engine.snapshot.frames import attach_frames
from hearth.engine.snapshot.numbers import NumberReading
from hearth.engine.snapshot.selection_values import input_kind, input_value
from hearth.engine.snapshot.steps import FrameSteps, Steps, kept

STYLES = (
    "display",
    "visibility",
    "opacity",
    "position",
    "font-size",
    "font-weight",
    "white-space",
    "content-visibility",
)


@dataclass(frozen=True, slots=True)
class Rect:
    x: float
    y: float
    width: float
    height: float


class SubtreeStats(NamedTuple):
    chars: int
    leading: int
    trailing: int
    anchors: int
    anchor_chars: int
    nodes: int

    @property
    def stripped(self) -> int:
        return max(0, self.chars - self.leading - self.trailing)


_EMPTY_MAP: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Node:
    tag: str
    attrs: Mapping[str, str] = field(default_factory=dict)
    text: str = ""
    rect: Rect | None = None
    styles: Mapping[str, str] = field(default_factory=dict)
    children: tuple[Node, ...] = ()
    shadow_root: bool = False
    frame_url: str | None = None
    backend_node_id: int | None = None
    was_visible: bool = False
    input_value: str | None = None
    _stats: SubtreeStats | None = field(default=None, init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "attrs", MappingProxyType(dict(self.attrs)) if self.attrs else _EMPTY_MAP
        )
        object.__setattr__(
            self, "styles", MappingProxyType(dict(self.styles)) if self.styles else _EMPTY_MAP
        )


def walk(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        item = stack.pop()
        yield item
        if item.children:  # most nodes are leaves
            stack.extend(item.children[::-1])


def subtree_stats(node: Node) -> SubtreeStats:
    """Share descendant counts between containers in a depth-bounded snapshot.

    A replaced node starts with an empty cache. Its unchanged children can still
    supply their counts, without keeping either old trees or page text alive.
    """
    if node._stats is not None:
        return node._stats
    chars = len(node.text)
    leading = chars - len(node.text.lstrip())
    trailing = chars - len(node.text.rstrip())
    anchors = anchor_chars = 0
    nodes = 1
    for child in node.children:
        child_stats = subtree_stats(child)
        if leading == chars:
            leading += child_stats.leading
        if child_stats.trailing == child_stats.chars:
            trailing += child_stats.chars
        else:
            trailing = child_stats.trailing
        chars += child_stats.chars
        anchors += child_stats.anchors
        anchor_chars += child_stats.anchor_chars
        nodes += child_stats.nodes
    if node.tag == "a":
        anchors += 1
        anchor_chars += chars
    stats = SubtreeStats(chars, leading, trailing, anchors, anchor_chars, nodes)
    object.__setattr__(node, "_stats", stats)
    return stats


class _NodeData(BaseModel):
    """One stored node. Its children are checked one by one in `_stored_tree`."""

    model_config = ConfigDict(extra="forbid")
    tag: str
    attrs: dict[str, str]
    text: str
    rect: tuple[float, float, float, float] | None
    styles: dict[str, str]
    children: tuple[object, ...]
    shadow_root: bool
    frame_url: str | None
    backend_node_id: int | None = None
    was_visible: bool = False
    input_value: str | None = None

    def node(self, children: tuple[Node, ...]) -> Node:
        return Node(
            self.tag,
            self.attrs,
            self.text,
            Rect(*self.rect) if self.rect else None,
            self.styles,
            children,
            self.shadow_root,
            self.frame_url,
            self.backend_node_id,
            self.was_visible,
            self.input_value,
        )


def _stored_tree(root: object) -> Node:
    """Check and build a stored tree without nesting the checks.

    Pydantic stops at 254 nested models, and at 98 on Windows, below the depth a snapshot
    may have. `PageSnapshot` itself refuses a tree that is too deep.
    """
    stored = [_NodeData.model_validate(root)]
    parents = [0]
    for index, data in enumerate(stored):  # grows while it is read: level by level
        stored.extend(_NodeData.model_validate(child) for child in data.children)
        parents.extend([index] * len(data.children))
    built: list[list[Node]] = [[] for _ in stored]
    for index in reversed(range(1, len(stored))):
        built[parents[index]].append(stored[index].node(tuple(reversed(built[index]))))
    return stored[0].node(tuple(reversed(built[0])))


def _node_data(node: Node) -> dict[str, Any]:
    r = node.rect
    return {
        "tag": node.tag,
        "attrs": dict(node.attrs),
        "text": node.text,
        "rect": (r.x, r.y, r.width, r.height) if r else None,
        "styles": dict(node.styles),
        "children": [_node_data(c) for c in node.children],
        "shadow_root": node.shadow_root,
        "frame_url": node.frame_url,
        "backend_node_id": node.backend_node_id,
        "was_visible": node.was_visible,
        **({"input_value": node.input_value} if node.input_value is not None else {}),
    }


def served_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """A response's headers by lower-case name, without the ones that carry a login."""
    return {
        name.lower(): value
        for name, value in headers.items()
        if name.lower() not in {"set-cookie", "cookie", "authorization"}
    }


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    url: str
    final_url: str
    root: Node
    http_status: int | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    title: str = ""
    viewport: tuple[int, int] = (1280, 900)
    scroll_size: tuple[int, int] = (1280, 900)
    captured_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # Text labels of SVG diagrams loaded as images, keyed by absolute image URL.
    diagrams: Mapping[str, str] = field(default_factory=dict)
    number_warnings: tuple[str, ...] = ()
    # What the tree was made of, while the Rust page read is on (steps.py).
    steps: Steps | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        pending = [(self.root, 0)]
        while pending:
            node, depth = pending.pop()
            if depth > 128:
                raise ValueError("Snapshot DOM nesting limit exceeded (128)")
            if node.children:
                pending.extend((child, depth + 1) for child in node.children)
        object.__setattr__(
            self,
            "headers",
            MappingProxyType(served_headers(self.headers)),
        )

    def to_json(self) -> str:
        return json.dumps(
            {
                "url": self.url,
                "final_url": self.final_url,
                "root": _node_data(self.root),
                "http_status": self.http_status,
                "headers": dict(self.headers),
                "title": self.title,
                "viewport": self.viewport,
                "scroll_size": self.scroll_size,
                "captured_at": self.captured_at.isoformat(),
                "diagrams": dict(self.diagrams),
                **({"number_warnings": self.number_warnings} if self.number_warnings else {}),
            },
            ensure_ascii=False,
        )

    @classmethod
    def from_json(cls, value: str | bytes) -> PageSnapshot:
        try:
            data = _SnapshotData.model_validate(json.loads(value))
        except RecursionError as exc:
            raise ValueError("Snapshot DOM nesting limit exceeded") from exc
        return cls(**data.model_dump(exclude={"root"}), root=_stored_tree(data.root))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(zstandard.ZstdCompressor().compress(self.to_json().encode()))

    @classmethod
    def load(cls, path: Path) -> PageSnapshot:
        return cls.from_json(zstandard.ZstdDecompressor().decompress(path.read_bytes()))


class _SnapshotData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    final_url: str
    root: object
    http_status: int | None
    headers: dict[str, str]
    title: str
    viewport: tuple[int, int]
    scroll_size: tuple[int, int]
    captured_at: datetime
    diagrams: dict[str, str] = {}
    number_warnings: tuple[str, ...] = ()


class _Rare(BaseModel):
    index: tuple[int, ...] = ()
    value: tuple[int, ...] = ()

    def values(self) -> dict[int, int]:
        return dict(zip(self.index, self.value, strict=True))


class _Nodes(BaseModel):
    parentIndex: tuple[int, ...]
    nodeType: tuple[int, ...]
    nodeName: tuple[int, ...]
    nodeValue: tuple[int, ...]
    attributes: tuple[tuple[int, ...], ...]
    backendNodeId: tuple[int, ...] = ()
    shadowRootType: _Rare = _Rare()
    contentDocumentIndex: _Rare = _Rare()
    inputChecked: _Rare = _Rare()
    inputValue: _Rare = _Rare()
    optionSelected: _Rare = _Rare()
    textValue: _Rare = _Rare()


class _Layout(BaseModel):
    nodeIndex: tuple[int, ...]
    styles: tuple[tuple[int, ...], ...]
    bounds: tuple[tuple[float, float, float, float], ...]


class _DocumentData(BaseModel):
    documentURL: int
    title: int
    nodes: _Nodes
    layout: _Layout
    contentWidth: float = 0
    contentHeight: float = 0


class _RawSnapshot(BaseModel):
    strings: tuple[str, ...]
    documents: tuple[_DocumentData, ...] = Field(min_length=1)

    def string(self, index: int) -> str:
        # CDP uses -1 for an absent string, including element nodeValue fields.
        if index == -1:
            return ""
        if not 0 <= index < len(self.strings):
            raise ValueError("Invalid snapshot string index")
        return self.strings[index]


_CHECKABLE = frozenset({"checkbox", "radio"})


def _control_value(
    raw: _RawSnapshot,
    index: int,
    tag: str,
    attributes: Mapping[str, str],
    *,
    has_box: bool,
    values: Mapping[int, int],
    text_values: Mapping[int, int],
) -> str | None:
    # Chrome lists every input, an empty one with -1. An input it does not list has no reading.
    if tag == "input" and has_box and index in values and (kind := input_kind(attributes)):
        return input_value(raw.string(values[index]), kind)
    if tag == "textarea" and index in text_values:
        # Documentation playgrounds populate <textarea>.value via script without DOM children.
        raw_text = raw.string(text_values[index])
        return raw_text if len(raw_text) <= 200_000 else None
    return None


def _style_row(
    raw: _RawSnapshot, row: tuple[int, ...], cache: dict[tuple[int, ...], tuple[str, ...]]
) -> tuple[str, ...]:
    resolved = cache.get(row)
    if resolved is None:
        resolved = cache[row] = tuple(raw.string(s) for s in row)
    return resolved


def _decode_nodes(
    raw: _RawSnapshot, index: int, decoded_frames: Mapping[int, Node], *, read_controls: bool
) -> Node:
    doc = raw.documents[index]
    nodes = doc.nodes
    count = len(nodes.nodeName)
    if not all(
        len(v) == count
        for v in (nodes.parentIndex, nodes.nodeType, nodes.nodeValue, nodes.attributes)
    ):
        raise ValueError("Snapshot node arrays have different lengths")
    boxes = dict(zip(doc.layout.nodeIndex, doc.layout.bounds, strict=True))
    styles = dict(zip(doc.layout.nodeIndex, doc.layout.styles, strict=True))
    # A long static page repeats a few computed-style rows across thousands of nodes; look
    # each distinct row up once. Each node still gets its own dict, as Node copies it.
    style_rows: dict[tuple[int, ...], tuple[str, ...]] = {}
    frames = nodes.contentDocumentIndex.values()
    checked = frozenset(nodes.inputChecked.index)
    # Chrome always sends these columns, empty when nothing is checked or selected. Where they
    # are there, they are what the page holds now: a script may have cleared a box the markup
    # checked or picked another option. Where a snapshot has no live state, the markup stays.
    live_checks = "inputChecked" in nodes.model_fields_set
    live_options = "optionSelected" in nodes.model_fields_set
    values = nodes.inputValue.values() if read_controls else {}
    text_values = nodes.textValue.values() if read_controls else {}
    selected = frozenset(nodes.optionSelected.index)
    shadows = frozenset(nodes.shadowRootType.index)
    child_indices: list[list[int]] = [[] for _ in range(count)]
    for child, parent in enumerate(nodes.parentIndex):
        if child and not 0 <= parent < child:
            raise ValueError("Invalid snapshot parent index")
        if child:
            child_indices[parent].append(child)
    built: dict[int, Node] = {}
    for i in reversed(range(count)):
        attrs = nodes.attributes[i]
        if len(attrs) % 2:
            raise ValueError("Unpaired snapshot attribute")
        attributes = {
            raw.string(attrs[j]): raw.string(attrs[j + 1]) for j in range(0, len(attrs), 2)
        }
        tag = raw.string(nodes.nodeName[i]).lower()
        if i in checked:
            attributes["checked"] = ""
        elif live_checks and tag == "input" and attributes.get("type", "").lower() in _CHECKABLE:
            attributes.pop("checked", None)
        if live_options and tag == "option":
            if i in selected:
                attributes["selected"] = ""
            else:
                attributes.pop("selected", None)
        value = (
            _control_value(
                raw,
                i,
                tag,
                attributes,
                has_box=i in boxes,
                values=values,
                text_values=text_values,
            )
            if read_controls
            else None
        )
        children = tuple(built[c] for c in child_indices[i])
        if i in frames:
            children += (decoded_frames[frames[i]],)
        built[i] = Node(
            tag=tag,
            attrs=attributes,
            text=raw.string(nodes.nodeValue[i]),
            rect=Rect(*boxes[i]) if i in boxes else None,
            styles=dict(zip(STYLES, _style_row(raw, styles.get(i, ()), style_rows), strict=False)),
            children=children,
            shadow_root=i in shadows,
            frame_url=raw.string(doc.documentURL) if index and i == 0 else None,
            backend_node_id=nodes.backendNodeId[i] if nodes.backendNodeId else None,
            input_value=value,
        )
    return built[0]


def _decode_document(
    raw: _RawSnapshot, index: int, ancestors: frozenset[int], *, read_controls: bool = False
) -> Node:
    built: dict[int, Node] = {}
    active = set(ancestors)
    pending = [(index, False)]
    while pending:
        current, visited = pending.pop()
        if visited:
            built[current] = flatten_dom(
                _decode_nodes(raw, current, built, read_controls=read_controls and current == 0)
            )
            active.remove(current)
            continue
        if current in active:
            raise ValueError("Cyclic snapshot frame reference")
        if not 0 <= current < len(raw.documents):
            raise ValueError("Invalid snapshot frame reference")
        if current in built:
            continue
        active.add(current)
        pending.append((current, True))
        pending.extend(
            (child, False) for child in raw.documents[current].nodes.contentDocumentIndex.value
        )
    return built[index]


def decode_snapshot(
    raw: Mapping[str, Any],
    *,
    url: str,
    final_url: str | None = None,
    http_status: int | None = None,
    headers: Mapping[str, str] | None = None,
    viewport: tuple[int, int] = (1280, 900),
    read_controls: bool = False,
) -> PageSnapshot:
    data = _RawSnapshot.model_validate(raw)
    doc = data.documents[0]
    return PageSnapshot(
        url=url,
        final_url=final_url or url,
        root=_decode_document(data, 0, frozenset(), read_controls=read_controls),
        http_status=http_status,
        headers=headers or {},
        title=data.string(doc.title),
        viewport=viewport,
        scroll_size=(int(doc.contentWidth), int(doc.contentHeight)),
    )


def _mark_visible(
    root: Node,
    identifiers: frozenset[int],
    readings: Mapping[int, NumberReading] | None = None,
    *,
    observed_parent: bool = False,
) -> Node:
    # CDP gives a direct text node its parent's opacity; observing that element observes its text.
    # Do not carry this through descendant elements, which can be independently hidden.
    observed = root.backend_node_id in identifiers or (root.tag == "#text" and observed_parent)
    if (
        readings
        and root.backend_node_id is not None
        and (number := readings.get(root.backend_node_id))
    ):
        return replace(
            root, was_visible=observed, children=(Node("#text", text=number.text, rect=root.rect),)
        )
    children = tuple(
        _mark_visible(child, identifiers, readings, observed_parent=observed)
        for child in root.children
    )
    if observed == root.was_visible:
        return with_children(root, children)
    return replace(root, was_visible=observed, children=children)


async def capture(
    page: Page,
    url: str,
    response: Response | None = None,
    *,
    seen_visible: frozenset[int] = frozenset(),
    observed_articles: ArticleHistory | None = None,
    diagrams: Mapping[str, str] | None = None,
    numbers: tuple[NumberReading, ...] = (),
) -> PageSnapshot:
    session = await open_session(page)
    replies: dict[Frame, tuple[Mapping[str, Any], dict[int, dict[str, str]]]] = {}
    owners: dict[Frame, tuple[Frame, int]] = {}

    # bounds are always captured; includeDOMRects adds unused offset, client and scroll rects.
    async def read_frame(child_session: CDPSession, frame: Frame) -> Node:
        raw = await send_unwrapped(
            child_session, "DOMSnapshot.captureSnapshot", {"computedStyles": list(STYLES)}
        )
        root = (await asyncio.to_thread(decode_snapshot, raw, url=frame.url)).root
        styles: dict[int, dict[str, str]] = {}
        if kept():
            replies[frame] = (raw, styles)
        return await restore_hidden_styles(child_session, root, styles)

    try:
        raw = await send_unwrapped(
            session, "DOMSnapshot.captureSnapshot", {"computedStyles": list(STYLES)}
        )
        metrics = await session.send("Page.getLayoutMetrics")
        # CDP bounds and its legacy layout viewport both use device pixels on Retina Chrome.
        viewport = metrics["layoutViewport"]
        snapshot = await asyncio.to_thread(
            decode_snapshot,
            raw,
            url=url,
            final_url=page.url,
            http_status=response.status if response else None,
            headers=await response.all_headers() if response else {},
            viewport=(int(viewport["clientWidth"]), int(viewport["clientHeight"])),
            read_controls=True,
        )
        hidden: dict[int, dict[str, str]] = {}
        root = await restore_hidden_styles(session, snapshot.root, hidden)
        if observed_articles:
            root = await asyncio.to_thread(restore_articles, root, observed_articles)
        root = await asyncio.to_thread(
            _mark_visible, root, seen_visible, {r.node_id: r for r in numbers}
        )
        if observed_articles and observed_articles.articles:
            root = await asyncio.to_thread(flatten_dom, root)
        attached = await attach_frames(page, session, root, read_frame, owners)
        steps = None
        # Articles seen while scrolling are trees of earlier replies: such a page stays with Python.
        if kept() and not (observed_articles and observed_articles.articles):
            order = {page.main_frame: 0} | {frame: i for i, frame in enumerate(owners, 1)}
            steps = Steps(
                raw,
                attached,
                hidden,
                seen_visible,
                numbers,
                tuple(
                    FrameSteps(replies[frame][0], frame.url, replies[frame][1], order[parent], at)
                    for frame, (parent, at) in owners.items()
                ),
            )
        warnings = tuple(r.warning for r in numbers if r.warning)
        if len(warnings) > 8:
            warnings = (f"{len(warnings)} counters had unconfirmed values.", *warnings[:8])
        return await asyncio.to_thread(
            replace,
            snapshot,
            root=attached,
            diagrams=dict(diagrams or {}),
            number_warnings=warnings,
            steps=steps,
        )
    finally:
        await session.detach()
