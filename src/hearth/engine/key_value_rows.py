"""Repeated two-part label/value rows emitted as `- Label: value` list items.

Specification and product pages often lay out attribute grids as repeated two-child `div`
rows, four-child two-pair rows, or flat two-column `<dl>` / CSS grids. Without grouping,
block-level label and value cells emit as alternating paragraphs separated by blank lines.
"""

from __future__ import annotations

import re
from dataclasses import replace

from hearth.engine.result_cards import CARD_ITEM, CARD_LIST
from hearth.engine.snapshot import Node, Rect, text_content, walk

_SKIP_TAGS = frozenset(
    {
        "table",
        "pre",
        "code",
        "blockquote",
        "nav",
        "header",
        "footer",
        "form",
        "a",
        CARD_LIST,
        CARD_ITEM,
    }
)
_ROW_TAGS = frozenset({"div", "li", "p", "section", "article"})
_BLOCK_TAGS = frozenset(
    {"div", "p", "dt", "dd", "section", "article", "header", "footer", "aside", "li", "main"}
)
_COMPLEX_TAGS = frozenset(
    {
        "table",
        "pre",
        "code",
        "ul",
        "ol",
        "dl",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "details",
        "img",
        "svg",
        "figure",
        "form",
        "input",
        "textarea",
        "select",
    }
)
_IGNORED_CHILDREN = frozenset(
    {"#comment", "script", "style", "template", "noscript", "link", "meta"}
)
_MAX_LABEL_CHARS = 80
_MAX_LABEL_WORDS = 10
_MAX_VALUE_CHARS = 300
_FULLWIDTH_COLON = "\uff1a"
_ALPHA_WORD = re.compile(r"[A-Za-z\u00C0-\u024F\u0400-\u04FF\u4E00-\u9FFF]{2,}")
_CURRENCY_OR_METRIC = re.compile(
    r"(?:[$€£¥₹]|(?:^|\s)(?:USD|EUR|GBP|CAD|AUD)\b|[%‰]|"
    r"^[<>≤≥±~≈]\s*\d|^\d+(?:\.\d+)?\s*/\s*\d+|"
    r"\b\d{1,2}:\d{2}\s*(?:am|pm)?\b)",
    re.I,
)
_DATE_LABEL = re.compile(
    r"^(?:(?:mon|tue|wed|thu|fri|sat|sun|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2})\b",
    re.I,
)


def _significant(children: tuple[Node, ...]) -> list[tuple[int, Node]]:
    return [
        (i, c)
        for i, c in enumerate(children)
        if c.tag not in _IGNORED_CHILDREN and (c.tag != "#text" or c.text.strip())
    ]


def _has_complex(node: Node) -> bool:
    return any(c.tag in _COMPLEX_TAGS for c in walk(node))


def _has_block(node: Node) -> bool:
    return node.tag in _BLOCK_TAGS or any(c.tag in _BLOCK_TAGS for c in walk(node))


def _collapsed(node: Node) -> str:
    return " ".join(text_content(node).split())


def _link_chars(node: Node) -> int:
    return sum(len(_collapsed(c)) for c in walk(node) if c.tag == "a")


def _valid_pair(label_node: Node, value_node: Node) -> tuple[str, Node] | None:
    """Validate one `(label, value)` pair that would otherwise break across paragraphs."""
    if _has_complex(label_node) or _has_complex(value_node):
        return None
    if not (_has_block(label_node) or _has_block(value_node)):
        return None
    label = _collapsed(label_node)
    value = _collapsed(value_node)
    if (
        not label
        or not value
        or len(label) > _MAX_LABEL_CHARS
        or len(label.split()) > _MAX_LABEL_WORDS
        or len(value) > _MAX_VALUE_CHARS
        or label.endswith((".", "?", "!"))
        or not _ALPHA_WORD.search(label)
        or _CURRENCY_OR_METRIC.search(label)
        or _DATE_LABEL.match(label)
        or _link_chars(label_node) * 2 >= len(label)
    ):
        return None
    clean_label = label.rstrip(f": {_FULLWIDTH_COLON}").strip()
    if (
        not clean_label
        or ":" in clean_label
        or _FULLWIDTH_COLON in clean_label
        or clean_label.casefold() == value.casefold()
    ):
        return None
    return clean_label, value_node


def _unwrap_single(node: Node) -> list[Node]:
    """Return direct significant children of `node`, unwrapping one anonymous wrapper if needed."""
    cur = node
    for _ in range(2):
        kids = [c for _, c in _significant(cur.children)]
        if len(kids) == 1 and kids[0].tag in {"div", "span"}:
            cur = kids[0]
            continue
        return kids
    return [c for _, c in _significant(cur.children)]


def _row_pairs(row: Node) -> list[tuple[str, Node, Rect | None]] | None:
    """Extract 1 pair `(L, V)` or 2 pairs `(L1, V1, L2, V2)` from one row container."""
    if row.tag not in _ROW_TAGS or _has_complex(row):
        return None
    kids = _unwrap_single(row)
    if len(kids) == 2:
        pair = _valid_pair(kids[0], kids[1])
        return [(pair[0], pair[1], row.rect)] if pair else None
    if len(kids) == 4:
        first = _valid_pair(kids[0], kids[1])
        second = _valid_pair(kids[2], kids[3])
        if first and second:
            return [(first[0], first[1], row.rect), (second[0], second[1], row.rect)]
    return None


def _inline_children(node: Node) -> tuple[Node, ...]:
    """Flatten block wrappers inside a value cell into inline nodes, preserving links/emphasis."""
    if node.tag == "#text":
        return (node,)
    if node.tag == "br":
        return (Node("#text", text=" ", rect=node.rect),)
    if node.tag in {"a", "strong", "b", "em", "i", "del", "s", "sub", "sup"}:
        kids = _join_inline(node.children)
        return (replace(node, children=kids),)
    return _join_inline(node.children)


def _join_inline(children: tuple[Node, ...]) -> tuple[Node, ...]:
    out: list[Node] = []
    for child in children:
        if child.tag in _IGNORED_CHILDREN:
            continue
        parts = _inline_children(child)
        if not parts:
            continue
        if out and child.tag in _BLOCK_TAGS:
            prev_text = _collapsed(out[-1])
            next_text = "".join(_collapsed(p) for p in parts)
            if prev_text and next_text:
                out.append(Node("#text", text=" ", rect=child.rect))
        out.extend(parts)
    return tuple(out)


def _trim_inline(nodes: tuple[Node, ...]) -> tuple[Node, ...]:
    items = list(nodes)
    while items and items[0].tag == "#text":
        stripped = items[0].text.lstrip()
        if stripped:
            items[0] = replace(items[0], text=stripped)
            break
        items.pop(0)
    while items and items[-1].tag == "#text":
        stripped = items[-1].text.rstrip()
        if stripped:
            items[-1] = replace(items[-1], text=stripped)
            break
        items.pop()
    return tuple(items)


def _pair_item(label: str, value_node: Node, rect: Rect | None) -> Node:
    prefix = Node("#text", text=f"{label}: ", rect=rect)
    val_parts = _trim_inline(_inline_children(value_node))
    return Node("li", rect=rect, children=(prefix, *val_parts))


def _aligned_pairs(kids: list[Node]) -> bool:
    """True when even-length children lie on side-by-side rows stacking vertically."""
    if not all(c.rect is not None for c in kids):
        return False
    for i in range(0, len(kids), 2):
        left, right = kids[i].rect, kids[i + 1].rect
        assert left is not None and right is not None
        if (
            abs(left.y - right.y) > max(left.height, right.height, 24.0)
            or left.x + left.width > right.x + 8.0
        ):
            return False
        if i >= 2:
            prev_left = kids[i - 2].rect
            assert prev_left is not None
            if left.y < prev_left.y + 4.0:
                return False
    return True


def _flat_grid_pairs(node: Node) -> list[tuple[str, Node, Rect | None]] | None:
    """Match `<dl>` alternating `<dt>/<dd>` pairs or geometry-aligned 2-column CSS grids."""
    if node.tag not in {"dl", "div", "section"}:
        return None
    kids = [c for _, c in _significant(node.children)]
    if len(kids) < 4 or len(kids) % 2 != 0:
        return None
    is_dl = node.tag == "dl" and all(
        kids[i].tag == "dt" and kids[i + 1].tag == "dd" for i in range(0, len(kids), 2)
    )
    if not is_dl and not _aligned_pairs(kids):
        return None
    pairs: list[tuple[str, Node, Rect | None]] = []
    for i in range(0, len(kids), 2):
        pair = _valid_pair(kids[i], kids[i + 1])
        if pair is None:
            return None
        pairs.append((pair[0], pair[1], kids[i].rect or kids[i + 1].rect))
    return pairs if len({lbl.casefold() for lbl, _, _ in pairs}) >= 2 else None


def _convert_runs(node: Node) -> Node:
    """Convert contiguous runs of >=2 same-tag label/value rows inside `node`."""
    sig = _significant(node.children)
    if len(sig) < 2:
        return node
    out: list[Node] = []
    replaced = False
    i = 0
    while i < len(sig):
        _, child = sig[i]
        first_pairs = _row_pairs(child)
        if first_pairs is None:
            out.append(child)
            i += 1
            continue
        run_tag = child.tag
        run_pairs = list(first_pairs)
        j = i + 1
        while j < len(sig) and sig[j][1].tag == run_tag:
            more = _row_pairs(sig[j][1])
            if more is None:
                break
            run_pairs.extend(more)
            j += 1
        distinct = len({lbl.casefold() for lbl, _, _ in run_pairs})
        if j - i >= 2 and distinct >= 2:
            items = tuple(_pair_item(lbl, val, rect) for lbl, val, rect in run_pairs)
            if node.tag in {"ul", "ol"} and run_tag == "li":
                out.extend(items)
            else:
                out.append(Node("ul", rect=child.rect, children=items))
            replaced = True
            i = j
            continue
        for k in range(i, j):
            out.append(sig[k][1])
        i = j
    return replace(node, children=tuple(out)) if replaced else node


def normalize_key_value_rows(root: Node) -> Node:
    """Rewrite groups of repeated two-part label/value rows into `- Label: value` lists."""
    if root.tag in _SKIP_TAGS or not root.children:
        return root
    if (flat := _flat_grid_pairs(root)) is not None:
        items = tuple(_pair_item(lbl, val, rect) for lbl, val, rect in flat)
        return Node("ul", rect=root.rect, children=items)
    children = tuple(normalize_key_value_rows(c) for c in root.children)
    node = (
        root
        if all(a is b for a, b in zip(children, root.children, strict=True))
        else replace(root, children=children)
    )
    return _convert_runs(node)
