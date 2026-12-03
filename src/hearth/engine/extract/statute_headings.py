"""Statute publishers also write a heading as a labelled, emphasized paragraph."""

from dataclasses import replace

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk
from hearth.text.statute import caption_level, heading_id


def paragraph_level(node: Node) -> int | None:
    """A bold provision label on its own line followed by its short caption."""
    if node.tag != "p":
        return None
    children = node.children
    if len(children) == 1 and children[0].tag in {"strong", "b"}:
        children = children[0].children
    elif node.styles.get("font-weight", "") not in {"bold", "700", "800", "900"}:
        return None
    # Link lists point to provisions elsewhere. An empty destination anchor at the
    # start of a caption, on the other hand, marks the provision's actual location.
    if any(c.tag == "a" and c.attrs.get("href") for c in walk(node)):
        return None
    lines: list[list[str]] = [[]]
    for child in children:
        if child.tag == "br":
            lines.append([])
        else:
            lines[-1].append(text_content(child))
    if len(lines) != 2 or not 0 < len("".join(lines[1]).strip()) <= 240:
        return None
    return caption_level("".join(lines[0]))


def with_adjacent_heading(root: Node, selected: Node) -> Node:
    """A dense body can start immediately after the page's own provision heading."""
    if root is selected or any(n.tag == "h1" for n in walk(selected)):
        return selected
    heading = None
    last_text = None
    for node in walk(root):
        if node is selected:
            break
        if node.tag == "h1":
            heading = node
        if node.tag == "#text" and node.text.strip():
            last_text = node
    if heading is None or not any(n is last_text for n in walk(heading)):
        return selected
    title = " ".join(" ".join(n.text for n in walk(heading)).split())
    if not (ref := heading_id(title, top=True)) or not ref[0]:
        return selected
    return Node("div", children=(heading, selected))


def as_heading(node: Node) -> Node:
    level = paragraph_level(node)
    if level is None:
        return node
    # The semantic heading already supplies emphasis; retain inline text and links.
    children = node.children
    if len(children) == 1 and children[0].tag in {"strong", "b"}:
        children = children[0].children
    return replace(node, tag=f"h{level}", children=children)
