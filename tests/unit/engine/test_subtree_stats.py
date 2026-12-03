"""Compare the counts used by the distiller with a direct walk of a synthetic tree."""

from dataclasses import replace
from itertools import product

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, subtree_stats, walk


def test_subtree_counts_match_concatenated_text_and_nested_anchors() -> None:
    for first, middle, last in product(("", " \t", "\u2003x", "y\n", " z "), repeat=3):
        inner = Node("a", text=middle, children=(Node("span", text=last),))
        root = Node("a", text=first, children=(inner, Node("i"), inner))
        for node in (root, replace(root, text="new", children=(inner,)), inner):
            visited = list(walk(node))
            plain = "".join(n.text for n in visited)
            anchors = [n for n in visited if n.tag == "a"]
            stats = subtree_stats(node)
            assert text_content(node) == plain
            assert (stats.chars, stats.stripped, stats.nodes) == (
                len(plain),
                len(plain.strip()),
                len(visited),
            )
            assert stats.anchors == len(anchors)
            assert stats.anchor_chars == sum(len(text_content(a)) for a in anchors)
