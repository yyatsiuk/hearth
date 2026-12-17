"""Looking for menus and small boxes must not read a page once per level of nesting."""

import pytest

from hearth.engine.extract import page_controls
from hearth.engine.snapshot.page import Node


def _nested(levels: int) -> Node:
    node = Node("p", children=(Node("#text", text="One line of an ordinary story. " * 5),))
    for level in range(levels):
        line = Node("p", children=(Node("#text", text=f"Line {level} of the story."),))
        node = Node("div", attrs={"class": "row"}, children=(line, node))
    return node


def test_boxes_without_a_site_name_are_not_read_at_every_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    visited = 0
    real = page_controls._kept

    def counted(node: Node, title: int | None) -> bool:
        nonlocal visited
        visited += 1
        return real(node, title)

    monkeypatch.setattr(page_controls, "_kept", counted)
    monkeypatch.setattr(page_controls, "_prose", lambda *_: pytest.fail("read an unnamed box"))
    root = _nested(60)
    assert page_controls.prune_page_controls(root) == (root, 0)
    assert visited == 0
