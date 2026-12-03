"""Name a product region that has a heading and a demonstrably empty body slot."""

from hearth.engine.extract.collapsed_panels import has_following_body
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

_HEADINGS = {"h2", "h3", "h4", "h5", "h6"}
# An empty mount is positive evidence. A standalone heading may itself be content.
_SLOTS = {"div", "p", "section", "span", "dd", "output"}


def _children(node: Node) -> list[Node]:
    return [
        c for c in node.children if c.tag != "#comment" and (c.tag != "#text" or c.text.strip())
    ]


def _empty_heading(region: Node) -> Node | None:
    if region.tag != "section" and region.attrs.get("role") != "region":
        return None
    contents = _children(region)
    if len(contents) != 2 or contents[1].tag not in _SLOTS:
        return None
    header, slot = contents
    if header.tag in {"div", "header"}:
        hs = _children(header)
        if len(hs) == 1:
            header = hs[0]
    if (
        header.tag not in _HEADINGS
        or not text_content(header).strip()
        or any(n.tag in {"img", "a"} for n in walk(header))
    ):
        return None
    nodes = list(walk(slot))
    if any(n.tag not in _SLOTS | {"#text", "label", "#comment"} for n in nodes):
        return None
    value = text_content(slot).strip()
    # An explicitly empty output can sit beside its field label, e.g. "Selected:".
    if value and not (
        value.endswith((":", "\uff1a"))
        and any(n.tag == "output" and not text_content(n).strip() for n in nodes)
    ):
        return None
    return header


def prune_empty_product_sections(root: Node) -> tuple[Node, tuple[str, ...]]:
    candidates = [(n, h) for n in walk(root) if (h := _empty_heading(n)) is not None]
    if not candidates:
        return root, ()
    parents = {id(c): n for n in walk(root) for c in n.children}
    missing = {
        id(n): " ".join(text_content(h).split())[:80]
        for n, h in candidates
        if not has_following_body(n, h, parents, {})
    }

    def prune(node: Node) -> Node:
        return with_children(node, tuple(prune(c) for c in node.children if id(c) not in missing))

    if not missing:
        return root, ()
    return (Node("body") if id(root) in missing else prune(root)), tuple(missing.values())
