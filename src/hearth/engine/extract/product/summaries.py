"""Match product previews back to the fuller sections that identify the same facts."""

import re
from dataclasses import replace

from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

_HEADINGS = {"h2", "h3", "h4", "h5", "h6"}
_SELLER = re.compile(r"\b(?:seller|supplier|vendor|manufacturer)\b", re.I)


def _text(node: Node) -> str:
    return " ".join(text_content(node).split())


def _fields(nodes: tuple[Node, ...]) -> list[str]:
    # Both copies label their field cells with title text equal to the displayed value.
    fields: list[str] = []
    for node in nodes:
        title = node.attrs.get("title")
        if title and " ".join(title.split()) == _text(node):
            fields.append(_text(node))
    return fields


def _field_preview(short: Node, full: Node) -> bool:
    earlier = tuple(walk(short))
    if any(n.tag not in {"div", "p", "span", "section", "#text", *_HEADINGS} for n in earlier):
        return False
    preview = _fields(earlier)
    if len(preview) < 4 or len(preview) % 2:
        return False
    # Require every printed character from the preview. A note or unmatched value stays.
    heading = next(n for n in earlier if n.tag in _HEADINGS)
    if "".join("".join((_text(heading), *preview)).split()) != "".join(_text(short).split()):
        return False
    fields = _fields(tuple(walk(full)))
    pairs = set(zip(fields[::2], fields[1::2], strict=False))
    return len(fields) > len(preview) and all(
        (k, v) in pairs for k, v in zip(preview[::2], preview[1::2], strict=True)
    )


def _seller_card(
    root: Node, section: Node, before_title: tuple[Node, ...], parents: dict[int, Node]
) -> Node | None:
    # A seller's named profile link occurs both before the product title and in its
    # supplier section. Move the compact profile intact, including any unique facts.
    links = {
        (n.attrs["href"], _text(n))
        for n in walk(section)
        if n.tag == "a" and n.attrs.get("href", "").strip("#") and _text(n)
    }
    for node in before_title:
        if node.tag != "a" or (node.attrs.get("href"), _text(node)) not in links:
            continue
        card = node
        while (parent := parents.get(id(card))) is not None and parent is not root:
            card = parent
            nodes = tuple(walk(card))
            if any(n.tag in {"h1", *_HEADINGS} for n in nodes):
                break
            if _text(card).startswith(_text(node)) and any(
                n.tag == "a" and _SELLER.search(_text(n)) for n in nodes
            ):
                return card
    return None


def place_product_summaries(root: Node) -> Node:
    nodes = tuple(walk(root))
    parents = {id(c): n for n in nodes for c in n.children}
    prior: dict[str, list[Node]] = {}
    removed: set[int] = set()
    append: dict[int, Node] = {}
    counts: dict[str, tuple[Node, str]] = {}
    title = next((i for i, n in enumerate(nodes) if n.tag == "h1"), 0)
    for index, heading in enumerate(nodes):
        # A compact purchase summary may keep just "Options (3)" after buttons are
        # pruned. Carry its count to the matching loaded heading instead.
        if (
            len(heading.children) == 2
            and heading.children[0].tag == "#text"
            and heading.children[1].tag == "span"
        ):
            count = _text(heading.children[1])
            if re.fullmatch(r"\(\d{1,3}\)", count) and all(
                n.tag in {"span", "#text"} for n in walk(heading.children[1])
            ):
                counts[heading.children[0].text.strip()] = heading, count
        if heading.tag not in _HEADINGS:
            continue
        name = _text(heading)
        section = parents.get(id(heading))
        if not section or not name:
            continue
        if name in counts:
            summary, count = counts[name]
            group = section if len(section.children) > 1 else parents.get(id(section))
            if group and any(
                len(c.children) == int(count[1:-1]) and all(_text(row) for row in c.children)
                for c in group.children
                if c is not heading and c is not section
            ):
                removed.add(id(summary))
                append[id(heading)] = Node("#text", text=" " + count, rect=heading.rect)
                del counts[name]
        if (
            _SELLER.search(name)
            and 0 < title < index
            and next((c for c in section.children if _text(c)), None) is heading
        ):
            card = _seller_card(root, section, nodes[:title], parents)
            if card is not None and id(card) not in removed:
                removed.add(id(card))
                append[id(section)] = card
        for candidate in prior.get(name, []):
            if _field_preview(candidate, section):
                removed.add(id(candidate))
        prior.setdefault(name, []).append(section)
    if not removed:
        return root

    def arrange(node: Node) -> Node:
        result = with_children(
            node, tuple(arrange(c) for c in node.children if id(c) not in removed)
        )
        if extra := append.get(id(node)):
            return replace(result, children=(*result.children, extra))
        return result

    return arrange(root)
