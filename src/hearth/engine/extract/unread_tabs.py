"""Report choices in a single-select reading tablist whose panel was not captured."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from urllib.parse import unquote, urldefrag

from hearth.engine.extract.page_completeness import INCOMPLETE, promises_text
from hearth.engine.extract.selection.controls import chrome, hidden, role, visible
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk
from hearth.engine.snapshot.selection_values import short_text
from hearth.text.links import clean_url


def _members(group: Node) -> list[Node]:
    # Ignore measurement copies and nested widgets. An overflow menu can itself be a
    # selected tab while the real selected member is laid out behind that menu.
    tabs = []
    overflow = False
    pending = list(reversed(group.children))
    while pending:
        node = pending.pop()
        popup = node.attrs.get("aria-haspopup", "false")
        if popup != "false":
            overflow |= popup in {"menu", "true"} and visible(node)
        elif role(node) == "tab":
            tabs.append(node)
        elif role(node) != "tablist" and not chrome(node) and not hidden(node):
            pending.extend(reversed(node.children))
    return [
        tab
        for tab in tabs
        if (
            visible(tab)
            and tab.attrs.get("aria-disabled") != "true"
            and "disabled" not in tab.attrs
        )
        or (
            overflow
            and tab.rect
            and tab.attrs.get("aria-hidden") == "true"
            and tab.attrs.get("aria-disabled") == "true"
        )
    ]


def _nearby(group: Node, parents: Mapping[int, Node]) -> Iterator[list[Node]]:
    # A tablist may be several layout wrappers away from its text. Stop at the
    # article/section boundary so an unrelated paragraph cannot stand in for a body.
    branch = group
    while (parent := parents.get(id(branch))) is not None:
        i = next(i for i, child in enumerate(parent.children) if child is branch)
        pending = list(reversed(parent.children[i + 1 :]))
        nodes: list[Node] = []
        while pending:
            node = pending.pop()
            if role(node) == "tablist":
                yield nodes
                return
            if node.tag != "pre" and chrome(node):
                continue
            nodes.append(node)
            pending.extend(reversed(node.children))
        if nodes:
            yield nodes
        if parent.tag in {"main", "body", "article", "section"} or role(parent) == "main":
            break
        branch = parent


@dataclass(frozen=True)
class _Body:
    headings: frozenset[str]
    ambiguous_panels: bool


def _body(group: Node, parents: Mapping[int, Node], tabs: list[Node]) -> _Body | None:
    bound_ids = {ident for tab in tabs for ident in tab.attrs.get("aria-controls", "").split()}
    for nodes in _nearby(group, parents):
        panels = [n for n in nodes if role(n) == "tabpanel"]
        if not any(
            visible(n)
            and (n.tag in {"p", "li", "pre", "td", "dd"} or role(n) == "tabpanel")
            and text_content(n).strip()
            for n in nodes
        ):
            continue
        unbound = [
            n
            for n in panels
            if not n.attrs.get("aria-labelledby") and n.attrs.get("id") not in bound_ids
        ]
        return _Body(
            frozenset(
                short_text(text_content(n)).casefold()
                for n in nodes
                if n.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}
            ),
            # A lone visible unnamed pane can be the selected one. More panes without
            # bindings leave no way to tell which of the other choices they contain.
            len(unbound) > 1 or any(not visible(n) for n in unbound),
        )
    return None


def _destination(tab: Node, base: str) -> str:
    raw = tab.attrs.get("href") or tab.attrs.get("data-href") or tab.attrs.get("data-url", "")
    if not raw:
        links = [n for n in walk(tab) if n.tag == "a" and visible(n) and n.attrs.get("href")]
        if len(links) == 1:
            raw = links[0].attrs["href"]
    url = clean_url(raw, base)
    if not url or not url.startswith(("https://", "http://")) or not url.isprintable():
        return ""
    return url


_LAYOUTS = {"grid", "list", "table", "map", "cards"}
_UNIT_SYSTEMS = {"metric", "imperial", "us customary"}
_PERIOD = re.compile(r"[1-9]\d*\s*(?:h|d|w|m|mo|y)")


def _view_switch(choices: list[tuple[Node, str]], base: str) -> bool:
    # Layouts, unit systems and chart periods can each describe one view of the same
    # result. A mixed group or separate panel/address still identifies different content.
    labels = {label.casefold() for _, label in choices}
    if not (
        labels <= _LAYOUTS or labels <= _UNIT_SYSTEMS or all(_PERIOD.fullmatch(s) for s in labels)
    ):
        return False
    return len({(n.attrs.get("aria-controls"), _destination(n, base)) for n, _ in choices}) == 1


def tab_promises_text(tab: Node, label: str) -> bool:
    if not promises_text(label):
        return False
    # A separately marked count can be adjacent to the name without any whitespace.
    badges = [n.text.strip() for n in walk(tab) if n.tag == "#text" and n.text.strip().isdecimal()]
    return not badges or any(count.strip("0") for count in badges) or label.isdecimal()


def _choices(group: Node, parents: Mapping[int, Node]) -> list[tuple[Node, str]]:
    if group.attrs.get("aria-multiselectable") == "true":
        return []
    parent = parents.get(id(group))
    while parent:
        if hidden(parent):
            return []
        parent = parents.get(id(parent))
    tabs = _members(group)
    states = [tab.attrs.get("aria-selected") for tab in tabs]
    if states.count("true") != 1 or "false" not in states or set(states) != {"true", "false"}:
        return []
    labels = [short_text(tab.attrs.get("aria-label") or text_content(tab)) for tab in tabs]
    if (
        not all(labels)
        or len(set(labels)) != len(labels)
        or any("hreflang" in t.attrs for t in tabs)
    ):
        return []
    return list(zip(tabs, labels, strict=True))


def _warning(entries: list[tuple[str, str]]) -> str:
    # The document header bounds its warnings line. Reserve space for labels first
    # so a long URL cannot turn into a broken link or displace the next tab.
    shown = entries[:8]
    names = [f"“{label}”" for label, _ in shown]
    remaining = 1000 - sum(map(len, names))
    omitted = False
    for i, (_, address) in enumerate(shown):
        if address:
            if len(address) + 3 > remaining:
                omitted = True
                continue
            names[i] += f" ({address})"
            remaining -= len(address) + 3
    if len(entries) > len(shown):
        names.append(f"and {len(entries) - len(shown)} more")
    note = INCOMPLETE + "tab content was not read for " + ", ".join(names) + "."
    return note + " Some addresses were omitted for length." if omitted else note


def _notice(
    group: Node,
    parents: Mapping[int, Node],
    targets: Mapping[str, tuple[Node, int] | None],
    missing: Mapping[int | str, str],
    base: str,
    page: str,
    labelled_by: set[str],
) -> tuple[str, set[int | str]] | None:
    choices = _choices(group, parents)
    if not choices or _view_switch(choices, base):
        return None
    tabs = [tab for tab, _ in choices]
    body = _body(group, parents, tabs)
    if body is None:
        return None
    selected = next(tab for tab in tabs if tab.attrs["aria-selected"] == "true")
    selected_id = selected.attrs.get("id")
    entries = []
    covered: set[int | str] = set()
    new = False
    for tab, label in choices:
        if (
            tab is selected
            or tab.attrs.get("id") in labelled_by
            or not tab_promises_text(tab, label)
        ):
            continue
        ident = tab.attrs.get("aria-controls", "")
        address = _destination(tab, base)
        path, fragment = urldefrag(address)
        if path == page:
            if unquote(fragment) in targets:
                continue
            address = ""
        if not ident and (body.ambiguous_panels or label.casefold() in body.headings):
            continue
        target = targets.get(ident)
        key = id(target[0]) if target else ident
        shared = bool(
            target
            and ident == selected.attrs.get("aria-controls")
            and target[0].attrs.get("aria-labelledby", "").split() == [selected_id]
        )
        if ident and key not in missing and not shared:
            continue  # Already read, recovered from served data, or outside the reading region.
        entries.append((label, address))
        if key in missing:
            covered.add(key)
        new |= not ident or bool(address) or shared
    if not entries or not new:
        return None  # Bound empty panels already have a named warning.
    return _warning(entries), covered


def tab_warnings(
    groups: list[Node],
    parents: Mapping[int, Node],
    targets: Mapping[str, tuple[Node, int] | None],
    missing: Mapping[int | str, str],
    base: str,
    page: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Keep the existing warning for bound panels unless the tab notice covers them."""
    if not groups:
        return tuple(missing.values()), ()
    # A reverse binding is valid even when its panel precedes the selector.
    labelled_by = {
        ident
        for panel in {id(n): n for n in parents.values() if role(n) == "tabpanel"}.values()
        if text_content(panel).strip()
        for ident in panel.attrs.get("aria-labelledby", "").split()
    }
    page = urldefrag(clean_url(page) or page).url
    warnings = []
    covered: set[int | str] = set()
    for group in groups:
        if notice := _notice(group, parents, targets, missing, base, page, labelled_by):
            warning, keys = notice
            warnings.append(warning)
            covered.update(keys)
    return tuple(name for key, name in missing.items() if key not in covered), tuple(warnings)
