from typing import Any

import pytest

from hearth.engine.browser.visibility import _candidate_ids
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, _mark_visible
from hearth.models import ScrapeOptions


@pytest.mark.parametrize(
    ("tag", "node_type", "expected"),
    [("DIV", 3, (2,)), ("DIV", 8, ()), ("BUTTON", 3, ()), ("NAV", 3, ())],
)
def test_only_readable_content_is_a_reveal_candidate(
    tag: str, node_type: int, expected: tuple[int, ...]
) -> None:
    # SVG license comments and navigation text caused false waits on Rust/Vue docs.
    raw: dict[str, Any] = {
        "strings": ["", "#document", tag, "#text", "Readable content " * 30, "0"],
        "documents": [
            {
                "documentURL": 0,
                "title": 0,
                "nodes": {
                    "parentIndex": [-1, 0, 1],
                    "nodeType": [9, 1, node_type],
                    "nodeName": [1, 2, 3],
                    "nodeValue": [0, 0, 4],
                    "attributes": [[], [], []],
                    "backendNodeId": [1, 2, 3],
                },
                "layout": {
                    "nodeIndex": [1],
                    "styles": [[0, 0, 5]],
                    "bounds": [[0, 0, 600, 400]],
                },
            }
        ],
    }
    assert _candidate_ids(raw) == expected


@pytest.mark.parametrize("text", ["", " \n\t ", "~"])
def test_empty_pre_is_not_a_lazy_code_placeholder(text: str) -> None:
    raw = {
        "strings": ["", "#document", "PRE", "#text", text],
        "documents": [
            {
                "documentURL": 0,
                "title": 0,
                "nodes": {
                    "parentIndex": [-1, 0, 1],
                    "nodeType": [9, 1, 3],
                    "nodeName": [1, 2, 3],
                    "nodeValue": [0, 0, 4],
                    "attributes": [[], [], []],
                    "backendNodeId": [1, 2, 3],
                },
                "layout": {
                    "nodeIndex": [1],
                    "styles": [[]],
                    "bounds": [[0, 0, 600, 400]],
                },
            }
        ],
    }
    assert _candidate_ids(raw) == ((2,) if text == "~" else ())


def test_observed_element_restores_direct_text_but_not_hidden_descendant() -> None:
    box = Rect(0, 0, 600, 50)
    direct = Node("#text", text="Observed direct text survives.", rect=box, styles={"opacity": "0"})
    hidden = Node(
        "span",
        styles={"opacity": "0"},
        rect=box,
        children=(Node("#text", text="Unobserved secret stays hidden.", rect=box),),
    )
    root = Node(
        "div", styles={"opacity": "0"}, rect=box, backend_node_id=1, children=(direct, hidden)
    )
    observed = _mark_visible(root, frozenset({1}))
    snapshot = PageSnapshot("https://example-forum.com/", "https://example-forum.com/", observed)
    doc = from_snapshot(snapshot, ScrapeOptions(mode="full"))
    assert "Observed direct text survives." in doc.markdown
    assert "Unobserved secret" not in doc.markdown
    assert not direct.was_visible
