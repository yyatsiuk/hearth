"""A place's microdata, with each department's hours and phone kept with that department.

costco.com's older warehouse page writes each department as a scope holding only its
name, inside an accordion's header, and puts that department's hours and phone in the
accordion's panel, outside the scope. Read as written, they all belonged to the store:
its hours became six stray day letters followed by the tire centre's and the pharmacy's
hours, and its phone a list of five (2026-11-26). Here a property that sits in a
department's own section (the largest container around it that holds no other
department) belongs to that department.

A `<time>` whose `datetime` holds no time ("Su ") gives its visible text instead.
"""

from dataclasses import replace

from hearth.engine.extract.product.data import Item, micro_item
from hearth.engine.snapshot.page import Node, walk

_MOVED = frozenset({"openingHours", "openingHoursSpecification", "telephone"})


def _props(node: Node) -> set[str]:
    return set(node.attrs.get("itemprop", "").split())


def _departments(scope: Node) -> list[Node]:
    return [
        n
        for n in walk(scope)
        if n is not scope and "itemscope" in n.attrs and "department" in _props(n)
    ]


def _own_props(scope: Node) -> list[Node]:
    """Property elements whose nearest enclosing scope is this one."""
    found: list[Node] = []
    pending = list(reversed(scope.children))
    while pending:
        node = pending.pop()
        if node.attrs.get("itemprop"):
            found.append(node)
        if "itemscope" not in node.attrs:
            pending.extend(reversed(node.children))
    return found


def _sections(scope: Node, departments: list[Node]) -> dict[int, Node]:
    """For each department, the largest container below the scope holding only it."""
    parents: dict[int, Node] = {}
    for node in walk(scope):
        for child in node.children:
            parents[id(child)] = node
    wanted = {id(d) for d in departments}
    holds: dict[int, int] = {}
    for node in reversed(list(walk(scope))):  # children before their parents
        holds[id(node)] = (id(node) in wanted) + sum(holds[id(c)] for c in node.children)
    sections: dict[int, Node] = {}
    for department in departments:
        section = department
        while (up := parents.get(id(section))) is not None and up is not scope:
            if holds[id(up)] != 1:
                break
            section = up
        sections[id(department)] = section
    return sections


def _readable_time(node: Node) -> Node:
    if node.tag == "time" and not any(c.isdigit() for c in node.attrs.get("datetime", "x0")):
        return replace(node, attrs={k: v for k, v in node.attrs.items() if k != "datetime"})
    return node


def _rebuild(node: Node, moved: dict[int, int], extra: dict[int, list[Node]]) -> Node:
    children = tuple(
        _rebuild(_readable_time(child), moved, extra)
        for child in node.children
        if id(child) not in moved
    )
    children += tuple(_readable_time(n) for n in extra.get(id(node), ()))
    return replace(node, children=children)


def place_item(scope: Node) -> Item:
    """The scope's item, its departments' stray properties moved into them."""
    departments = _departments(scope)
    if not departments:
        return micro_item(_rebuild(scope, {}, {}))
    sections = _sections(scope, departments)
    moved: dict[int, int] = {}
    extra: dict[int, list[Node]] = {}
    props = _own_props(scope)
    for department in departments:
        section = sections[id(department)]
        inside = {id(n) for n in walk(section)}
        for prop in props:
            if id(prop) in inside and _props(prop) & _MOVED and id(prop) not in moved:
                moved[id(prop)] = id(department)
                extra.setdefault(id(department), []).append(prop)
    return micro_item(_rebuild(scope, moved, extra))
