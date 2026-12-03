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

from hearth.engine.browser.cdp_reply import send_unwrapped
from hearth.engine.browser.numeric_settle import NumberReading
from hearth.engine.snapshot.articles import ArticleHistory, restore_articles
from hearth.engine.snapshot.deferred import restore_hidden_styles
from hearth.engine.snapshot.frames import attach_frames
from hearth.engine.snapshot.selection_values import input_kind, input_value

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
        stack.extend(reversed(item.children))


def text_content(node: Node) -> str:
    if not node.children:
        return node.text
    parts: list[str] = []
    stack = [node]
    while stack:
        item = stack.pop()
        if item.text:
            parts.append(item.text)
        if item.children:
            stack.extend(reversed(item.children))
    return "".join(parts)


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


def _with_children(node: Node, children: tuple[Node, ...]) -> Node:
    if len(children) == len(node.children) and all(
        child is original for child, original in zip(children, node.children, strict=True)
    ):
        return node
    return replace(node, children=children)


def _flat_text(root: Node) -> tuple[Node, ...]:
    """Retain deep prose in document order without bringing hidden/script text into view."""
    result: list[Node] = []
    pending = [(root, False)]
    while pending:
        node, reveal = pending.pop()
        reveal = reveal or node.tag == "details" or node.attrs.get("role") == "tabpanel"
        if node.tag in {"script", "style", "template", "noscript", "head"}:
            continue
        hidden = (
            node.styles.get("display") == "none"
            or node.styles.get("visibility") in {"hidden", "collapse"}
            or (node.styles.get("opacity") == "0" and not node.was_visible)
        )
        if hidden and not reveal:
            continue
        if node.text:
            result.append(replace(node, tag="#text", children=()))
        pending.extend((child, reveal) for child in reversed(node.children))
    return tuple(result)


def flatten_dom(root: Node) -> Node:
    """Bound recursive consumers while keeping text beyond the supported DOM depth."""
    built: dict[int, Node] = {}
    pending = [(root, 0, False)]
    while pending:
        node, depth, visited = pending.pop()
        if depth >= 127 and node.children:
            built[id(node)] = replace(
                node, children=tuple(text for child in node.children for text in _flat_text(child))
            )
        elif visited:
            built[id(node)] = _with_children(node, tuple(built[id(c)] for c in node.children))
        else:
            pending.append((node, depth, True))
            pending.extend((child, depth + 1, False) for child in reversed(node.children))
    return built[id(root)]


class _NodeData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag: str
    attrs: dict[str, str]
    text: str
    rect: tuple[float, float, float, float] | None
    styles: dict[str, str]
    children: tuple[_NodeData, ...]
    shadow_root: bool
    frame_url: str | None
    backend_node_id: int | None = None
    was_visible: bool = False
    input_value: str | None = None

    def node(self) -> Node:
        return Node(
            self.tag,
            self.attrs,
            self.text,
            Rect(*self.rect) if self.rect else None,
            self.styles,
            tuple(c.node() for c in self.children) if self.children else (),
            self.shadow_root,
            self.frame_url,
            self.backend_node_id,
            self.was_visible,
            self.input_value,
        )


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
            MappingProxyType(
                {
                    k.lower(): v
                    for k, v in self.headers.items()
                    if k.lower() not in {"set-cookie", "cookie", "authorization"}
                }
            ),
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
        # Pydantic's JSON parser hits its own limit before a supported 100-level DOM.
        try:
            data = _SnapshotData.model_validate(json.loads(value))
        except RecursionError as exc:
            raise ValueError("Snapshot DOM nesting limit exceeded") from exc
        return cls(**data.model_dump(exclude={"root"}), root=data.root.node())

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
    root: _NodeData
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
    if tag == "input" and has_box and (kind := input_kind(attributes)):
        return input_value(raw.string(values.get(index, -1)), kind)
    if tag == "textarea" and index in text_values:
        # Documentation playgrounds populate <textarea>.value via script without DOM children.
        raw_text = raw.string(text_values[index])
        return raw_text if len(raw_text) <= 200_000 else None
    return None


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
    frames = nodes.contentDocumentIndex.values()
    checked = frozenset(nodes.inputChecked.index)
    values = nodes.inputValue.values() if read_controls else {}
    text_values = nodes.textValue.values() if read_controls else {}
    selected = frozenset(nodes.optionSelected.index) if read_controls else frozenset()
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
        elif read_controls and tag == "input" and attributes.get("type", "").lower() == "radio":
            attributes.pop("checked", None)
        if read_controls and tag == "option":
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
            styles=dict(zip(STYLES, (raw.string(s) for s in styles.get(i, ())), strict=False)),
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
        return _with_children(root, children)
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
    session = await page.context.new_cdp_session(page)

    # bounds are always captured; includeDOMRects adds unused offset, client and scroll rects.
    async def read_frame(child_session: CDPSession, frame: Frame) -> Node:
        raw = await send_unwrapped(
            child_session, "DOMSnapshot.captureSnapshot", {"computedStyles": list(STYLES)}
        )
        root = (await asyncio.to_thread(decode_snapshot, raw, url=frame.url)).root
        return await restore_hidden_styles(child_session, root)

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
        root = await restore_hidden_styles(session, snapshot.root)
        if observed_articles:
            root = await asyncio.to_thread(restore_articles, root, observed_articles)
        root = await asyncio.to_thread(
            _mark_visible, root, seen_visible, {r.node_id: r for r in numbers}
        )
        if observed_articles and observed_articles.articles:
            root = await asyncio.to_thread(flatten_dom, root)
        attached = await attach_frames(page, session, root, read_frame)
        warnings = tuple(r.warning for r in numbers if r.warning)
        if len(warnings) > 8:
            warnings = (f"{len(warnings)} counters had unconfirmed values.", *warnings[:8])
        return await asyncio.to_thread(
            replace,
            snapshot,
            root=attached,
            diagrams=dict(diagrams or {}),
            number_warnings=warnings,
        )
    finally:
        await session.detach()
