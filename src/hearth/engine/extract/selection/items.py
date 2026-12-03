"""Recognize item boundaries in the source DOM before assigning a choice to results."""

from collections import defaultdict
from collections.abc import Container, Mapping
from dataclasses import dataclass, field

from hearth.engine.extract.drawn_tables import is_row
from hearth.engine.extract.selection.controls import Position, role, visible
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk

_LINKS = ("aria-controls", "aria-owns")
_REFERENCES = (*_LINKS, "aria-labelledby", "aria-describedby", "form")
_CONTAINERS = {"article", "div", "section"}


def _elements(node: Node) -> tuple[Node, ...]:
    return tuple(child for child in node.children if not child.tag.startswith(("#", "::")))


def disclosure_button(node: Node) -> bool:
    return (
        (node.tag == "button" or role(node) == "button")
        and node.attrs.get("aria-expanded") == "false"
        and bool(node.attrs.get("aria-controls"))
    )


def _disclosure_item(node: Node) -> bool:
    # Accordion rows are widgets. A record card with surrounding content has a different shape.
    parts = _elements(node)
    if len(parts) != 2 or not (panel := parts[1].attrs.get("id")):
        return False
    heading = parts[0]
    if not (heading.tag in {"h2", "h3", "h4", "h5", "h6"} or role(heading) == "heading"):
        return False
    elements = _elements(heading)
    if len(elements) != 1 or any(c.tag == "#text" and c.text.strip() for c in heading.children):
        return False
    opener = elements[0]
    return disclosure_button(opener) and opener.attrs["aria-controls"] == panel


def _record_link(node: Node) -> str:
    for link in walk(node):
        href = link.attrs.get("href", "")
        if (
            link.tag == "a"
            and href
            and not href.startswith("#")
            and visible(link)
            and (
                link.attrs.get("aria-label")
                or text_content(link).strip()
                or any(c.tag == "img" and c.attrs.get("alt") for c in walk(link))
            )
        ):
            return href
    return ""


def _repeated(parent: Node) -> set[int]:
    groups: dict[tuple[str, ...], list[Node]] = defaultdict(list)
    for child in parent.children:
        if child.tag in _CONTAINERS and visible(child):
            leading = _elements(child)[:2]
            if len(leading) == 2:
                groups[(child.tag, *(n.tag for n in leading))].append(child)
    items: set[int] = set()
    for peers in groups.values():
        if len(peers) < 2:
            continue
        linked = [(peer, href) for peer in peers if (href := _record_link(peer))]
        if len({href for _, href in linked}) >= 2:
            items.update(id(peer) for peer, _ in linked)
    return items


@dataclass(slots=True)
class ItemScopes:
    addresses: dict[int, Position] = field(default_factory=dict)
    owners: dict[str, list[Position]] = field(default_factory=lambda: defaultdict(list))
    repeated: dict[int, set[int]] = field(default_factory=dict)
    rendered_items: set[int] = field(default_factory=set)

    def record(self, position: Position) -> None:
        node = position.node
        if node.attrs.get("id") or node.tag == "label":
            self.addresses[id(node)] = position
        for attr in _LINKS:
            for target in node.attrs.get(attr, "").split():
                self.owners[target].append(position)

    def within(self, position: Position, *, disclosure: bool = False) -> bool:
        path = (*position.parents, position.node)
        for parent, child in zip(reversed(path[:-1]), reversed(path[1:]), strict=True):
            if id(child) in self.rendered_items or is_row(child):
                return True
            if (child.tag == "li" or role(child) == "listitem") and (
                not disclosure or not _disclosure_item(child)
            ):
                return True
            if child.tag not in _CONTAINERS:
                continue
            if id(parent) not in self.repeated:
                self.repeated[id(parent)] = _repeated(parent)
            if id(child) in self.repeated[id(parent)]:
                return True
        return False

    def refers_to_item(
        self,
        position: Position,
        ids: Mapping[str, Node | None],
        label: Node | None,
        target: str,
        result_ids: Container[str],
        *,
        disclosure: bool,
    ) -> bool:
        # A popup can be outside its card in the DOM but still name or be owned by the card.
        node = position.node
        refs = {key for attr in _REFERENCES for key in node.attrs.get(attr, "").split()}
        refs.add(target)
        linked = [self.addresses.get(id(ids.get(ref))) for ref in refs if ref]
        if label is not None:
            linked.append(self.addresses.get(id(label)))
        for widget in (*position.parents, node):
            if (identifier := widget.attrs.get("id")) and identifier not in result_ids:
                linked.extend(self.owners.get(identifier, ()))
        return any(p is not None and self.within(p, disclosure=disclosure) for p in linked)
