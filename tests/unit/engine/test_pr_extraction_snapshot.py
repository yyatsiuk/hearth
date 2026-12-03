"""Thread-boundary and complexity regressions for snapshot processing."""

from typing import Any

import pytest

from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot import page as snapshot
from hearth.engine.snapshot.deferred import restore_hidden_styles
from hearth.engine.snapshot.frames import _attach
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect


def raw_snapshot() -> dict[str, Any]:
    return {
        "strings": ["", "#document", "DIV", "#text", "Substantive visible content. " * 8, "0"],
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
                    "shadowRootType": {"index": [1], "value": [0]},
                    "inputChecked": {"index": [1]},
                },
                "layout": {
                    "nodeIndex": [1, 2],
                    "styles": [[0, 0, 5], []],
                    "bounds": [[200, 200, 600, 400], [200, 200, 600, 20]],
                },
            }
        ],
    }


class _NoMembershipScan(tuple[int, ...]):
    def __contains__(self, value: object) -> bool:
        raise AssertionError("rare-data membership must use a set, not a tuple scan")


def test_item6_rare_data_membership_is_indexed() -> None:
    raw = snapshot._RawSnapshot.model_validate(raw_snapshot())
    nodes = raw.documents[0].nodes
    nodes.inputChecked = nodes.inputChecked.model_copy(update={"index": _NoMembershipScan((1,))})
    nodes.shadowRootType = nodes.shadowRootType.model_copy(
        update={"index": _NoMembershipScan((1,))}
    )
    root = snapshot._decode_document(raw, 0, frozenset())
    assert root.children[0].shadow_root
    assert "checked" in root.children[0].attrs


@pytest.mark.asyncio
async def test_item20_observed_opacity_stays_visible_in_deferred_subtree() -> None:
    class DeferredSession:
        async def send(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
            if method == "DOM.getDocument":
                return {}
            if method == "DOM.pushNodesByBackendIdsToFrontend":
                return {"nodeIds": [1]}
            if method == "DOM.getNodesForSubtreeByStyle":
                return {
                    "nodeIds": [2]
                    if {"name": "opacity", "value": "0"} in params["computedStyles"]
                    else []
                }
            if method == "DOM.describeNode":
                return {"node": {"backendNodeId": 2}}
            raise AssertionError(method)

    observed = Node(
        "p",
        children=(Node("#text", text="Observed before returning to the top"),),
        backend_node_id=2,
        was_visible=True,
    )
    root = Node(
        "section",
        styles={"content-visibility": "auto"},
        rect=Rect(200, 200, 600, 100),
        backend_node_id=1,
        children=(observed,),
    )
    marked = await restore_hidden_styles(DeferredSession(), root)  # type: ignore[arg-type]
    doc = PageSnapshot("https://example.com", "https://example.com", marked)
    assert "Observed before returning to the top" in to_markdown(distill(doc).tree)


def test_item8_attached_iframe_depth_flattens_and_keeps_hidden_text_excluded() -> None:
    box = Rect(200, 200, 600, 100)
    child = Node(
        "div",
        rect=box,
        children=(
            Node("#text", text="Deep child frame content survives", rect=box),
            Node(
                "div",
                styles={"display": "none"},
                children=(Node("#text", text="Hidden frame trap", rect=box),),
            ),
        ),
    )
    for _ in range(40):
        child = Node("div", rect=box, children=(child,))
    parent = Node("iframe", rect=box, backend_node_id=7)
    for _ in range(100):
        parent = Node("div", rect=box, children=(parent,))
    PageSnapshot("https://example.com", "https://example.com", parent)
    PageSnapshot("https://frame.example.com", "https://frame.example.com", child)
    combined = _attach(parent, {7: child})
    result = PageSnapshot("https://example.com", "https://example.com", combined)
    output = to_markdown(distill(result).tree)
    assert "Deep child frame content survives" in output
    assert "Hidden frame trap" not in output
    assert PageSnapshot.from_json(result.to_json()) == result
