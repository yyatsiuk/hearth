import base64
import json
from dataclasses import replace

import pytest
from pydantic import ValidationError

from hearth.engine.adapters.github import parse_readme, target
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions


def test_readme_links_use_api_file_location_and_keep_requested_url() -> None:
    content = base64.b64encode(b"[Guide](docs/guide.md)").decode()
    doc = parse_readme(
        "https://github.com/owner/repo",
        {
            "name": "README.md",
            "content": content,
            "encoding": "base64",
            "html_url": "https://github.com/owner/repo/blob/main/README.md",
        },
        ScrapeOptions(),
    )
    assert doc.url == "https://github.com/owner/repo"
    assert "https://github.com/owner/repo/blob/main/docs/guide.md" in doc.links


def test_repository_page_is_not_replaced_by_only_its_readme() -> None:
    assert target("https://github.com/owner/repo") is None
    assert target("https://github.com/owner/repo#readme") == (
        "readme",
        "https://api.github.com/repos/owner/repo/readme",
    )


def test_quoted_code_keeps_trailing_whitespace() -> None:
    text = Node("#text", text="a  \n b \n", rect=Rect(1, 1, 100, 100))
    pre = Node("pre", children=(text,), rect=Rect(1, 1, 100, 100))
    root = Node("blockquote", children=(pre,), rect=Rect(1, 1, 100, 100))
    snapshot = PageSnapshot("https://example.com", "https://example.com", root)
    output = to_markdown(distill(snapshot).tree)
    assert "> a  \n>  b \n" in output


def test_snapshot_replays_deep_supported_dom_and_rejects_excessive_nesting() -> None:
    root = Node("#text", text="Deep content", rect=Rect(0, 0, 10, 10))
    for _ in range(100):
        root = Node("div", children=(root,))
    snapshot = PageSnapshot("https://example.com", "https://example.com", root)
    replayed = PageSnapshot.from_json(snapshot.to_json())
    assert replayed == snapshot
    assert "Deep content" in to_markdown(distill(replayed).tree)
    for _ in range(1000):
        root = Node("div", children=(root,))
    with pytest.raises(ValueError, match="nesting limit"):
        replace(snapshot, root=root)


def test_a_stored_tree_is_refused_at_the_snapshots_own_depth_limit() -> None:
    # Pydantic has a limit on nested models too, 98 on Windows and 254 elsewhere. Past both,
    # the refusal must still be the snapshot's.
    root = Node("p", children=(Node("b", text="first"), Node("i", text="second")))
    data = json.loads(PageSnapshot("page", "page", root).to_json())
    for depth in range(1, 301):
        data["root"] = data["root"] | {"tag": "div", "children": [data["root"]]}
        if depth == 127:
            replayed = PageSnapshot.from_json(json.dumps(data)).root
    for _ in range(127):
        (replayed,) = replayed.children
    assert replayed == root
    with pytest.raises(ValueError, match=r"nesting limit exceeded \(128\)"):
        PageSnapshot.from_json(json.dumps(data))


def test_stored_child_fields_remain_validated_with_old_capture_defaults() -> None:
    snapshot = PageSnapshot("page", "page", Node("p", children=(Node("input"),)))
    data = json.loads(snapshot.to_json())
    child = data["root"]["children"][0]
    del child["backend_node_id"], child["was_visible"]
    child["rect"] = ["1", "2", "3", "4"]
    restored = PageSnapshot.from_json(json.dumps(data)).root.children[0]
    assert restored.rect == Rect(1, 2, 3, 4)
    assert not restored.was_visible and restored.backend_node_id is None
    for invalid in ({"extra": True}, {"tag": 7}, {"attrs": {"broken": []}}, {"rect": [1, 2]}):
        data["root"]["children"] = [child | invalid]
        with pytest.raises(ValidationError):
            PageSnapshot.from_json(json.dumps(data))
    data["root"]["children"] = [1]
    with pytest.raises(ValidationError) as error:
        PageSnapshot.from_json(json.dumps(data))
    assert error.value.errors()[0]["type"] == "model_type"
