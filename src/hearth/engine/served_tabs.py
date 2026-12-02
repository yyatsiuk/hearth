"""Fill an empty ARIA tab panel from the matching tab group in the served component tree."""

import re
from collections.abc import Mapping
from dataclasses import replace

from hearth.engine.react_stream import LiteralText, records
from hearth.engine.snapshot import Node, text_content, walk

type Rows = dict[str, object]
type Group = dict[str, Node]
type Signature = tuple[frozenset[str], str, str]
_REF = re.compile(r"\$L?([0-9a-f]{1,8})((?::[\w-]+)*)")
_PASSIVE = {"div", "section", "span", "p", "pre", "code", "b", "strong", "i", "em", "br"}


class _Unresolved(ValueError):
    """The payload does not describe a complete, passive panel body."""


def _props(value: object) -> dict[str, object]:
    if (
        isinstance(value, list)
        and len(value) == 4
        and value[0] == "$"
        and isinstance(value[3], dict)
    ):
        return value[3]
    return {}


def _resolve(value: object, rows: Rows) -> object:
    if not isinstance(value, str) or not (match := _REF.fullmatch(value)):
        return value
    result = rows.get(match[1])
    for part in match[2].split(":")[1:]:
        if part == "props" and isinstance(result, list):
            result = _props(result)
        elif isinstance(result, dict):
            result = result.get(part)
        elif isinstance(result, list) and len(part) <= 6 and part.isascii() and part.isdecimal():
            index = int(part)
            result = result[index] if index < len(result) else None
        else:
            return None
    return result


def _hidden(props: dict[str, object]) -> bool:
    style = props.get("style")
    return bool(
        props.get("hidden")
        or props.get("inert")
        or props.get("aria-hidden") in (True, "true")
        or (
            isinstance(style, dict)
            and (
                style.get("display") == "none"
                or style.get("visibility") in ("hidden", "collapse")
                or style.get("opacity") in (0, "0")
            )
        )
    )


class _Reader:
    def __init__(self, rows: Rows) -> None:
        self.rows = rows
        self.remaining = 100_000
        self.characters = 2_000_000

    def children(self, value: object, depth: int = 0) -> tuple[Node, ...]:
        # Shared limits also cover cycles and repeated references in untrusted data.
        self.remaining -= 1
        if self.remaining < 0 or depth > 45:
            raise _Unresolved
        if isinstance(value, str):
            if not isinstance(value, LiteralText) and value.startswith("$"):
                if not value.startswith("$$"):
                    resolved = _resolve(value, self.rows)
                    if resolved is None or resolved is value:
                        raise _Unresolved
                    return self.children(resolved, depth + 1)
                value = value[1:]
            self.characters -= len(value)
            if self.characters < 0:
                raise _Unresolved
            return (Node("#text", text=value),)
        if value is None:
            return ()
        if not isinstance(value, list):
            raise _Unresolved
        if not value or value[0] != "$":
            return tuple(child for item in value for child in self.children(item, depth + 1))
        props = _props(value)
        tag = value[1] if len(value) > 1 else None
        if not isinstance(tag, str) or (tag not in _PASSIVE and "children" not in props):
            raise _Unresolved
        if _hidden(props):
            raise _Unresolved
        if tag not in _PASSIVE and not _REF.fullmatch(tag):
            raise _Unresolved
        children = self.children(props.get("children"), depth + 1)
        return (Node(tag, children=children),) if tag in _PASSIVE else children


def _selectors(children: object, reader: _Reader) -> dict[str, str]:
    if not isinstance(children, list):
        return {}
    labels: dict[str, str] = {}
    for child in children:
        props = _props(_resolve(child, reader.rows))
        key = props.get("value")
        if not isinstance(key, str) or key in labels or _hidden(props):
            return {}
        try:
            caption = reader.children(props.get("children"))
        except _Unresolved:
            return {}
        label = "".join(text_content(node) for node in caption).strip()
        if not label:
            return {}
        labels[key] = label
    return labels if len(set(labels.values())) == len(labels) else {}


def _served_group(value: object, reader: _Reader) -> Group:
    props = _props(value)
    children = props.get("children")
    if not isinstance(children, list) or not isinstance(props.get("defaultValue"), str):
        return {}
    result: Group = {}
    selectors = []
    for child in children:
        panel = _props(_resolve(child, reader.rows))
        key = panel.get("value")
        if not isinstance(key, str):
            if labels := _selectors(panel.get("children"), reader):
                selectors.append(labels)
            continue
        if key in result:
            return {}
        try:
            body = reader.children(panel.get("children"))
        except _Unresolved:
            body = ()
        result[key] = Node("div", children=body)
    if len(selectors) != 1 or selectors[0].keys() != result.keys():
        return {}
    return {selectors[0][key]: body for key, body in result.items()}


def _example(panel: Node) -> str:
    # A visible code block can be accompanied by a language selector or filename.
    example = next((node for node in walk(panel) if node.tag == "pre"), panel)
    return text_content(example).strip()


def _caption(panel: Node, name: str, children: tuple[Node, ...]) -> Node:
    return replace(panel, children=(Node("h3", children=(Node("#text", text=name),)), *children))


def _dom_group(tablist: Node, wrapper: Node) -> tuple[Signature, Group] | None:
    by_id = {n.attrs.get("id"): n for n in wrapper.children if n.attrs.get("role") == "tabpanel"}
    panels: Group = {}
    selected = []
    for tab in walk(tablist):
        if tab.attrs.get("role") != "tab":
            continue
        name = text_content(tab).strip() or tab.attrs.get("aria-label", "")
        panel = by_id.get(tab.attrs.get("aria-controls", ""))
        if not name or name in panels or panel is None:
            return None
        panels[name] = panel
        if tab.attrs.get("aria-selected") == "true" and panel.rect:
            selected.append(name)
    if len(selected) != 1 or not (example := _example(panels[selected[0]])):
        return None
    return (frozenset(panels), selected[0], example), panels


def served_tabs(root: Node, parents: Mapping[int, Node], missing: set[int]) -> dict[int, Node]:
    """Match both ways: shared labels and an identical selected example must be unique."""
    if not missing:
        return {}
    rendered: dict[Signature, Group | None] = {}
    tablists = {id(n): n for n in parents.values() if n.attrs.get("role") == "tablist"}
    for tablist in tablists.values():
        if (wrapper := parents.get(id(tablist))) and (found := _dom_group(tablist, wrapper)):
            signature, panels = found
            rendered[signature] = None if signature in rendered else panels
    wanted = {
        key: group
        for key, group in rendered.items()
        if group and any(id(p) in missing for p in group.values())
    }
    if not wanted:
        return {}
    rows = dict(records(root, limit=4 * 1024 * 1024, include_text=True))
    reader = _Reader(rows)
    matches: dict[Signature, Group | None] = {}
    for value in rows.values():
        group = _served_group(value, reader)
        labels = frozenset(group)
        for name, panel in group.items():
            signature = (labels, name, _example(panel))
            if signature in wanted:
                matches[signature] = None if signature in matches else group
    result = {}
    for key, source in matches.items():
        if source is None:
            continue
        panels = wanted[key]
        for name, panel in panels.items():
            if id(panel) in missing and _example(source[name]):
                result[id(panel)] = _caption(panel, name, source[name].children)
                selected = panels[key[1]]
                result[id(selected)] = _caption(selected, key[1], selected.children)
    return result
