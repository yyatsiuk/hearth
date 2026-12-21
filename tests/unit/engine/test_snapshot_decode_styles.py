"""A long page's repeated style rows are resolved once, not once per node.

A static document of thousands of paragraphs shares a handful of computed-style rows. The
decoder looked up every style string for every node, which was most of its per-node cost.
"""

from collections.abc import Iterator
from typing import Any

import pytest

from hearth.engine.snapshot import page
from hearth.engine.snapshot.page import STYLES, decode_snapshot, walk

_ROW_A = ("block", "visible", "1", "static", "16px", "400", "normal", "visible")
_ROW_B = ("none", "hidden", "0", "absolute", "12px", "700", "pre", "hidden")


def _raw(
    paragraphs: int, rows: tuple[tuple[str, ...], ...], *, bad_style: int | None = None
) -> dict[str, Any]:
    """A DOMSnapshot reply: a body of paragraphs, paragraph k using style row k % len(rows)."""
    strings: dict[str, int] = {}

    def intern(text: str) -> int:
        return strings.setdefault(text, len(strings))

    parents: list[int] = [-1, 0, 1]
    names = [intern("#document"), intern("HTML"), intern("BODY")]
    types = [9, 1, 1]
    values = [-1, -1, -1]
    layout_nodes = [0, 1, 2]
    layout_styles = [tuple(intern(v) for v in rows[0])] * 3
    for k in range(paragraphs):
        paragraph = len(parents)
        parents.extend([2, paragraph])
        names.extend([intern("P"), intern("#text")])
        types.extend([1, 3])
        values.extend([-1, intern(f"Paragraph {k} of a long static page.")])
        layout_nodes.extend([paragraph, paragraph + 1])
        row = tuple(intern(v) for v in rows[k % len(rows)])
        layout_styles.extend([row, row])
    if bad_style is not None:
        layout_styles[-1] = (*layout_styles[-1][:-1], bad_style)
    document_url = intern("https://example.com/")
    title = intern("Long")
    return {
        "strings": list(strings),
        "documents": [
            {
                "documentURL": document_url,
                "title": title,
                "nodes": {
                    "parentIndex": parents,
                    "nodeType": types,
                    "nodeName": names,
                    "nodeValue": values,
                    "attributes": [[] for _ in parents],
                },
                "layout": {
                    "nodeIndex": layout_nodes,
                    "styles": layout_styles,
                    "bounds": [(0.0, 0.0, 600.0, 20.0)] * len(layout_nodes),
                },
                "contentWidth": 600,
                "contentHeight": 20 * paragraphs,
            }
        ],
    }


def _count_string_lookups(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls = [0]
    original = page._RawSnapshot.string

    def counting(self: page._RawSnapshot, index: int) -> str:
        calls[0] += 1
        return original(self, index)

    monkeypatch.setattr(page._RawSnapshot, "string", counting)
    return calls


def _paragraphs(root: page.Node) -> Iterator[page.Node]:
    return (node for node in walk(root) if node.tag == "p")


def test_repeated_style_rows_are_looked_up_once_per_distinct_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _count_string_lookups(monkeypatch)
    decode_snapshot(_raw(400, (_ROW_A,)), url="https://example.com/")
    # Per paragraph: its tag, its text node's name and value, the empty attribute list reads
    # nothing. Style rows add a fixed number of lookups, not eight per styled node.
    assert calls[0] < 400 * 4 + 100


def test_each_node_keeps_the_styles_of_its_own_row() -> None:
    snapshot = decode_snapshot(_raw(6, (_ROW_A, _ROW_B)), url="https://example.com/")
    paragraphs = list(_paragraphs(snapshot.root))
    assert len(paragraphs) == 6
    for k, node in enumerate(paragraphs):
        assert dict(node.styles) == dict(zip(STYLES, (_ROW_A, _ROW_B)[k % 2], strict=True))


def test_style_dicts_are_not_shared_between_nodes() -> None:
    snapshot = decode_snapshot(_raw(2, (_ROW_A,)), url="https://example.com/")
    first, second = _paragraphs(snapshot.root)
    assert first.styles is not second.styles
    assert first.styles == second.styles


def test_a_style_index_outside_the_string_table_is_still_refused() -> None:
    with pytest.raises(ValueError, match="Invalid snapshot string index"):
        decode_snapshot(_raw(3, (_ROW_A,), bad_style=10_000), url="https://example.com/")
