"""Attach public control choices to the retained data they scope."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass

from hearth.engine.extract.drawn_tables import header_row, is_cell, is_table, table_rows
from hearth.engine.extract.result_cards import CARD_ITEM, CARD_LIST
from hearth.engine.extract.selection.controls import (
    Choice,
    Labels,
    Position,
    control,
    hidden,
    positions,
    read_choice,
    role,
    visible,
)
from hearth.engine.extract.selection.disclosure import disclosed_choice
from hearth.engine.extract.selection.items import ItemScopes, disclosure_button
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk

_PREFIX = "Current selections: "
_MAX_CHOICES = 5
_MAX_WORDS = 32
_MAX_CHARS = 180
_DOCUMENT = {"#document", "html", "body"}
_CONTAINERS = {"main", "div", "section", "article", "p", "dd", "li"}
_REGIONS = {"main", "section", "article"}
_WIDGET_TAGS = {"button", "label", "select", "fieldset"}
_WIDGET_ROLES = {"listbox", "option", "tablist", "tab", "radiogroup", "radio", "combobox"}
_LOCAL_DEPTH = 6

type _Key = int | tuple[str, int | str]


def _key(node: Node) -> _Key:
    if node.backend_node_id:
        return node.backend_node_id
    if identifier := node.attrs.get("id"):
        return "id", identifier
    # The layout-free reader has no backend IDs. Pruning can rebuild an element
    # and retain the same text leaf, including a label whose input was dropped.
    leaf = next((n for n in walk(node) if n.tag == "#text" and n.text.strip()), node)
    return node.tag, id(leaf)


@dataclass(frozen=True, slots=True)
class _Anchor:
    source: _Key
    insert_before: Node
    list_start: bool = False


def _anchors(root: Node) -> Iterator[_Anchor]:
    for p in positions(root):
        n = p.node
        if not visible(n) and not n.attrs.get(CARD_LIST):
            continue
        anchor = _data_anchor(p)
        if anchor and not any(a.tag in _WIDGET_TAGS or role(a) in _WIDGET_ROLES for a in p.parents):
            yield anchor


def _data_anchor(position: Position) -> _Anchor | None:
    n = position.node
    if n.attrs.get(CARD_LIST) and n.children:
        return _Anchor(_key(n.children[0]), n, list_start=True)
    if n.tag in {"ul", "ol"} and sum(c.attrs.get(CARD_ITEM) == "true" for c in n.children) >= 2:
        return _Anchor(_key(n), n)
    if is_table(n):
        rows = table_rows(n)
        first = next(rows, None)
        if first and header_row(first) and next(rows, None):
            return _Anchor(_key(n), n)
    if (n.tag == "output" or n.attrs.get("itemprop") == "price") and text_content(n).strip():
        block = next((a for a in reversed(position.parents) if a.tag in _CONTAINERS), n)
        return _Anchor(_key(n), block if n.tag != "output" else n)
    return None


def _record(index: dict[str, Node | None], key: str, node: Node) -> None:
    if key:
        index[key] = None if key in index else node


def _local_containers(position: Position) -> Iterator[Node]:
    # Do not bind a different section's controls or reach out to document chrome.
    for ancestor in reversed(position.parents[-_LOCAL_DEPTH:]):
        if ancestor.tag in _DOCUMENT:
            return
        yield ancestor
        if ancestor.tag in _REGIONS or role(ancestor) in {"main", "region"}:
            return


type _Result = tuple[_Anchor, Position]


@dataclass(frozen=True, slots=True)
class _ResultIndex:
    by_id: dict[str, _Result]
    by_container: dict[int, list[_Result]]

    @classmethod
    def build(cls, anchors: list[_Result], labels: Labels) -> "_ResultIndex":
        by_id: dict[str, _Result] = {}
        by_container: dict[int, list[_Result]] = defaultdict(list)
        for anchor, at in anchors:
            for node in (*at.parents, at.node):
                identifier = node.attrs.get("id", "")
                if identifier and labels.ids.get(identifier) is node and visible(node):
                    by_id.setdefault(identifier, (anchor, at))
            for node in _local_containers(at):
                by_container[id(node)].append((anchor, at))
        return cls(by_id, by_container)

    def find(
        self, picked: Choice, place: Position, labels: Labels, viewport_height: int
    ) -> _Anchor | None:
        if match := self.by_id.get(picked.target):
            anchor, at = match
            if any(removed is node for removed in picked.remove for node in (*at.parents, at.node)):
                return None
            target = labels.ids[picked.target]
            if target and role(target) == "tabpanel":
                # A named panel that already displays the choice needs no second label.
                caption = next((n.text.strip() for n in walk(target) if n.text.strip()), "")
                if caption.casefold() == picked.value.casefold():
                    return None
            return anchor
        if picked.needs_target or any(is_table(n) or is_cell(n) for n in place.parents):
            return None
        for container in _local_containers(place):
            results = self.by_container.get(id(container), [])
            index = bisect_right(results, place.order, key=lambda result: result[1].order)
            if index == len(results):
                continue
            anchor, at = results[index]
            if _near(place, at, viewport_height):
                return anchor
        return None

    def for_disclosure(self, place: Position, viewport_height: int) -> _Anchor | None:
        # A link in the filter column can explicitly name the neighbouring results
        # region, even when the local content boundary prevents an implicit match.
        parents = {
            id(node): parent for parent, node in zip(place.parents, place.parents[1:], strict=False)
        }
        for branch in _local_containers(place):
            parent = parents.get(id(branch))
            if parent is None:
                continue
            links = {
                href[1:]
                for child in branch.children
                if child.tag == "a"
                and visible(child)
                and (href := child.attrs.get("href", "")).startswith("#")
            }
            matches = []
            for identifier in links:
                result = self.by_id.get(identifier)
                if result is None:
                    continue
                anchor, at = result
                if (
                    any(n is parent for n in at.parents)
                    and all(n is not branch for n in at.parents)
                    and _near(place, at, viewport_height)
                ):
                    matches.append(anchor)
            if matches:
                return matches[0] if len(matches) == 1 else None
        return None


def _near(source: Position, target: Position, viewport_height: int) -> bool:
    a, b = source.node.rect, target.node.rect
    return bool(a and b and -a.height <= b.y - a.y <= max(400, viewport_height * 0.65))


def _apply(root: Node, before: dict[int, list[str]], omit: dict[str, set[_Key]]) -> Node:
    children: list[Node] = []
    for child in root.children:
        if child.tag in omit and _key(child) in omit[child.tag]:
            continue
        if facts := before.get(id(child)):
            children.append(Node("p", children=(Node("#text", text=_PREFIX + " · ".join(facts)),)))
        children.append(_apply(child, before, omit))
    return with_children(root, tuple(children))


def _resolved_choices(
    candidates: list[Position],
    labels: Labels,
    anchors: list[_Result],
    items: ItemScopes,
    viewport_height: int,
) -> dict[tuple[int, str], Choice | None]:
    results = _ResultIndex.build(anchors, labels)
    choices: dict[tuple[int, str], Choice | None] = {}
    for candidate in candidates:
        is_disclosure = disclosure_button(candidate.node)
        if items.within(candidate, disclosure=is_disclosure):
            continue
        reading = read_choice(candidate, labels)
        from_panel = False
        if reading is None and is_disclosure and (value := disclosed_choice(candidate, labels)):
            reading = value, candidate
            from_panel = True
        if reading is None:
            continue
        picked, place = reading
        if items.within(place, disclosure=from_panel) or items.refers_to_item(
            place,
            labels.ids,
            labels.element(place.node, place.parents),
            picked.target,
            results.by_id,
            disclosure=from_panel,
        ):
            continue
        anchor = (
            results.for_disclosure(place, viewport_height)
            if from_panel
            else results.find(picked, place, labels, viewport_height)
        )
        if anchor is None:
            continue
        key = id(anchor.insert_before), picked.label.casefold()
        if key not in choices:
            choices[key] = picked
        elif (old := choices[key]) is not None and old.value != picked.value:
            choices[key] = None
    return choices


def _annotate(root: Node, choices: dict[tuple[int, str], Choice | None]) -> Node:
    before: dict[int, list[str]] = defaultdict(list)
    omit: dict[str, set[_Key]] = defaultdict(set)
    count = words = chars = 0
    for (key, _), picked in choices.items():
        if picked is None:
            continue
        fact = f"{picked.label}: {picked.value}"
        line = (" · " if key in before else _PREFIX) + fact
        new_words, new_chars = words + len(line.split()), chars + len(line)
        if new_words > _MAX_WORDS or new_chars > _MAX_CHARS:
            continue
        before[key].append(fact)
        for node in picked.remove:
            omit[node.tag].add(_key(node))
        words, chars = new_words, new_chars
        count += 1
        if count == _MAX_CHOICES:
            break
    if not before:
        return root
    # A densest-block reading can choose the data's block as its root.
    container = Node("div", children=(root,)) if id(root) in before else root
    return _apply(container, before, omit)


def _has_control(root: Node) -> bool:
    """Whether any element could name a choice.

    Every candidate below is one of these, and without candidates nothing is added to the
    text, so most pages are spared the walk that records each node's ancestors.
    """
    return any(
        control(node) or disclosure_button(node) for node in walk(root) if node.tag != "#text"
    )


def with_selected_state(snapshot: PageSnapshot, retained: Node) -> Node:
    if not _has_control(snapshot.root):
        return retained
    destinations = {anchor.source: anchor for anchor in _anchors(retained)}
    if not destinations:
        return retained
    candidates = []
    anchors = []
    ids: dict[str, Node | None] = {}
    targets: dict[str, Node | None] = {}
    items = ItemScopes()
    # Nodes with backend IDs match in constant time. For the static reader,
    # look for stable text leaves only on elements that could be an anchor.
    static_tags = {key[0] for key in destinations if isinstance(key, tuple)}
    rendered_items = {_key(n) for n in walk(retained) if n.attrs.get(CARD_ITEM) == "true"}
    for p in positions(snapshot.root):
        node = p.node
        if node.tag == "#text":
            continue
        _record(ids, node.attrs.get("id", ""), node)
        if node.tag == "label":
            _record(targets, node.attrs.get("for", ""), node)
        items.record(p)
        if control(node) or disclosure_button(node):
            candidates.append(p)
        if node.backend_node_id or node.attrs.get("id") or node.tag in static_tags:
            key = _key(node)
            if key in rendered_items and (
                node.backend_node_id or ids.get(node.attrs.get("id", "")) is node
            ):
                items.rendered_items.add(id(node))
            anchor = destinations.get(key)
            if anchor and visible(node) and not any(hidden(n) for n in p.parents):
                anchors.append((anchor, p))
    anchors = [
        (anchor, p)
        for anchor, p in anchors
        if (not p.node.attrs.get("id") or ids[p.node.attrs["id"]] is p.node)
        and (anchor.list_start or not items.within(p))
    ]
    choices = _resolved_choices(
        candidates, Labels(ids, targets), anchors, items, snapshot.viewport[1]
    )
    return _annotate(retained, choices)
