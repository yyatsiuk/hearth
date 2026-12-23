"""What happens to a page between Chrome's reply and the page read, run again on a stored capture.

The stored captures keep the finished tree, not Chrome's reply. `as_reply` writes the reply that
gives this tree back; the steps that wait for Chrome in between (hidden styles, seen nodes,
counters, frames) get values taken from the tree itself.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from hearth.engine.snapshot import articles, deferred, frames, page
from hearth.engine.snapshot.numbers import NumberReading
from hearth.engine.snapshot.page import STYLES, Node, PageSnapshot
from hearth.engine.snapshot.steps import FrameSteps, Steps


def _no_nodes() -> dict[str, Any]:
    every = "parentIndex nodeType nodeName nodeValue attributes backendNodeId"
    some = "shadowRootType contentDocumentIndex inputValue textValue"
    return {
        **{k: [] for k in every.split()},
        **{k: {"index": [], "value": []} for k in some.split()},
        "inputChecked": {"index": []},
        "optionSelected": {"index": []},
    }


class _Reply:
    def __init__(self) -> None:
        self.strings: dict[str, int] = {}
        self.documents: list[dict[str, Any]] = []

    def string(self, text: str) -> int:
        return self.strings.setdefault(text, len(self.strings))

    def document(self, root: Node, snapshot: PageSnapshot) -> int:
        at = len(self.documents)
        nodes = _no_nodes()
        layout: dict[str, Any] = {"nodeIndex": [], "styles": [], "bounds": []}
        self.documents.append(
            {
                "documentURL": self.string(root.frame_url or snapshot.final_url),
                "title": self.string(snapshot.title),
                "nodes": nodes,
                "layout": layout,
                "contentWidth": snapshot.scroll_size[0],
                "contentHeight": snapshot.scroll_size[1] + 0.5,
            }
        )
        pending = [(root, -1)]
        while pending:
            node, parent = pending.pop()
            i = len(nodes["nodeName"])
            nodes["parentIndex"].append(parent)
            nodes["nodeType"].append(3 if node.tag == "#text" else 1)
            nodes["nodeName"].append(
                self.string(node.tag if node.tag.startswith("#") else node.tag.upper())
            )
            nodes["nodeValue"].append(self.string(node.text) if node.text else -1)
            nodes["attributes"].append(
                [self.string(x) for pair in node.attrs.items() for x in pair]
            )
            nodes["backendNodeId"].append(
                node.backend_node_id if node.backend_node_id is not None else 10**7 + i + 10**5 * at
            )
            self.live(nodes, node, i)
            if node.rect is not None:
                r = node.rect
                layout["nodeIndex"].append(i)
                layout["bounds"].append([r.x, r.y, r.width, r.height])
                layout["styles"].append([self.string(node.styles.get(name, "")) for name in STYLES])
            inner = [c for c in node.children if c.frame_url is not None]
            if inner:
                nodes["contentDocumentIndex"]["index"].append(i)
                nodes["contentDocumentIndex"]["value"].append(self.document(inner[0], snapshot))
            pending.extend((c, i) for c in reversed(node.children) if c.frame_url is None)
        return at

    def live(self, nodes: dict[str, Any], node: Node, i: int) -> None:
        if node.shadow_root:
            nodes["shadowRootType"]["index"].append(i)
            nodes["shadowRootType"]["value"].append(self.string("open"))
        if "checked" in node.attrs:
            nodes["inputChecked"]["index"].append(i)
        if "selected" in node.attrs:
            nodes["optionSelected"]["index"].append(i)
        if node.tag in {"input", "textarea"}:
            kind = "inputValue" if node.tag == "input" else "textValue"
            nodes[kind]["index"].append(i)
            nodes[kind]["value"].append(
                self.string(node.input_value) if node.input_value is not None else -1
            )


def as_reply(snapshot: PageSnapshot) -> Mapping[str, Any]:
    reply = _Reply()
    reply.document(snapshot.root, snapshot)
    return {"documents": reply.documents, "strings": list(reply.strings)}


def run(snapshot: PageSnapshot, seed: int) -> PageSnapshot:
    """The Chrome route's own steps, in their order (engine/snapshot/page.py `capture`). Each is
    recorded once."""
    reply = json.loads(json.dumps(as_reply(snapshot)))
    made = page.decode_snapshot(
        reply,
        url=snapshot.url,
        final_url=snapshot.final_url,
        http_status=snapshot.http_status,
        headers=snapshot.headers,
        viewport=snapshot.viewport,
        read_controls=seed % 2 == 0,
    )
    root = made.root
    nodes = [n for n in page.walk(root) if n.backend_node_id is not None]
    waits = deferred._roots(root)
    hidden = {
        n.backend_node_id: {"display": "none"} if i % 2 else {"visibility": "hidden"}
        for i, n in enumerate(nodes)
        if n.backend_node_id in waits or (i * 7 + seed) % 97 == 0
    }
    root = deferred._mark_hidden(root, hidden)
    history = articles.remember_articles(
        made.root, articles.ArticleHistory(document_id=made.root.backend_node_id)
    )
    root = articles.restore_articles(root, history)
    seen = frozenset(n.backend_node_id for i, n in enumerate(nodes) if (i + seed) % 5 == 0)
    numbers = {
        n.backend_node_id: NumberReading(n.backend_node_id, f"{i:,}", "")
        for i, n in enumerate(nodes)
        if n.tag == "span" and (i + seed) % 11 == 0
    }
    root = page._mark_visible(root, seen, numbers if seed % 3 else None)
    places = [
        n.backend_node_id
        for n in page.walk(root)
        if n.tag in {"iframe", "frame"} and n.backend_node_id is not None
    ][:3]
    body = next((n for n in page.walk(root) if n.tag == "p"), root)
    frames._attach(
        root,
        {i: Node("html", children=(body,), frame_url="https://frame.example/") for i in places},
    )
    return made


def _framed(root: Node, owner: Node) -> tuple[Node, FrameSteps]:
    """The page with a frame of its own target under `owner`, and the step that put it there."""
    url = "https://frame.example/"
    told = Node("p", children=(Node("#text", text="Alder basin cobalt drift."),))
    words = Node("html", children=(Node("body", children=(told,)),))
    asked = as_reply(PageSnapshot(url=url, final_url=url, root=words))
    child = replace(page.decode_snapshot(asked, url=url).root, frame_url=url)
    step = FrameSteps(asked, url, {}, 0, owner.backend_node_id)
    return frames._attach(root, {owner.backend_node_id: child}), step


def captured(snapshot: PageSnapshot, seed: int) -> PageSnapshot:
    """The stored page captured again, with the steps that Rust needs (engine/snapshot/steps.py):
    every third page has hidden nodes, seen nodes and counters that Chrome was asked for, every
    fifth a frame with a target of its own."""
    reply = as_reply(snapshot)
    made = page.decode_snapshot(
        reply,
        url=snapshot.url,
        final_url=snapshot.final_url,
        http_status=snapshot.http_status,
        headers=snapshot.headers,
        viewport=snapshot.viewport,
        read_controls=True,
    )
    nodes = [n for n in page.walk(made.root) if n.backend_node_id is not None]
    some = nodes if seed % 3 == 0 else []
    hidden = {n.backend_node_id: {"display": "none"} for i, n in enumerate(some) if i % 97 == 5}
    seen = frozenset(n.backend_node_id for i, n in enumerate(some) if i % 5 == 0)
    numbers = tuple(
        NumberReading(n.backend_node_id, f"{i:,}", "")
        for i, n in enumerate(some)
        if n.tag == "span" and i % 11 == 0
    )
    root = deferred._mark_hidden(made.root, hidden) if hidden else made.root
    root = page._mark_visible(root, seen, {r.node_id: r for r in numbers})
    owner = next(
        (
            n
            for n in page.walk(root)
            if n.tag in {"iframe", "frame"} and n.backend_node_id is not None
        ),
        None,
    )
    inner: tuple[FrameSteps, ...] = ()
    if owner is not None and seed % 5 == 0:
        root, step = _framed(root, owner)
        inner = (step,)
    return replace(
        made,
        root=root,
        title=snapshot.title,
        captured_at=snapshot.captured_at,
        diagrams=snapshot.diagrams,
        number_warnings=snapshot.number_warnings,
        steps=Steps(reply, root, hidden, seen, numbers, inner),
    )
