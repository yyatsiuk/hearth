"""Read labelled control state without opening a picker or inspecting private fields."""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace

from hearth.engine.snapshot.page import Node, walk
from hearth.engine.snapshot.selection_values import (
    input_kind,
    input_value,
    private_field,
    scoped_input,
    short_text,
)

_PICK = re.compile(r"^(?:select|choose)\s+", re.I)
_LABEL_BOUNDARY = re.compile(r"(?<=[a-z])(?=[A-Z])")
_CHROME_TAGS = {
    "nav",
    "footer",
    "header",
    "aside",
    "dialog",
    "pre",
    "code",
    "iframe",
    "head",
    "script",
    "style",
    "template",
    "noscript",
    "svg",
}
_CHROME_ROLES = {
    "navigation",
    "contentinfo",
    "banner",
    "complementary",
    "dialog",
    "alertdialog",
    "menu",
    "search",
}
_CHROME_NAME = re.compile(
    r"cookie|consent|newsletter|(?:^|[-_\s])(?:login|signup|demo)(?:$|[-_\s])", re.I
)
_ACCOUNT_ACTION = re.compile(
    r"\b(?:login|sign[ -]?(?:in|up)|register|newsletter|subscribe)\b", re.I
)
_LOCAL_TOGGLE = re.compile(r"\b(?:only|include|exclude|filter)\b", re.I)
_TEXT_SKIP = {"input", "select", "textarea", "script", "style", "svg", "option", "#comment"}
_ROLES = {"listbox", "combobox", "tablist", "radiogroup"}


@dataclass(frozen=True, slots=True)
class Position:
    node: Node
    parents: tuple[Node, ...]
    order: int


@dataclass(frozen=True, slots=True)
class Choice:
    label: str
    value: str
    target: str = ""
    remove: tuple[Node, ...] = ()
    needs_target: bool = False


def role(node: Node) -> str:
    return node.attrs.get("role", "")


def hidden(node: Node) -> bool:
    attrs, styles = node.attrs, node.styles
    return (
        "hidden" in attrs
        or "inert" in attrs
        or attrs.get("aria-hidden") == "true"
        or styles.get("display") == "none"
        or styles.get("opacity") == "0"
        or styles.get("visibility") in {"hidden", "collapse"}
    )


def visible(node: Node) -> bool:
    return bool(node.rect and node.rect.width > 0 and node.rect.height > 0 and not hidden(node))


def _account_form(node: Node) -> bool:
    return node.tag == "form" and (
        bool(_ACCOUNT_ACTION.search(node.attrs.get("action", "")))
        or any(
            n.tag == "input"
            and (
                n.attrs.get("type", "").lower() in {"password", "email"}
                or private_field(n.attrs.get("autocomplete", ""))
            )
            for n in walk(node)
        )
    )


def chrome(node: Node) -> bool:
    if (
        node.frame_url is not None
        or node.tag in _CHROME_TAGS
        or (node.styles and node.styles.get("position") == "fixed")
        or _account_form(node)
    ):
        return True
    if not (a := node.attrs):  # the rest reads attributes
        return False
    return (
        role(node) in _CHROME_ROLES
        or a.get("contenteditable", "false").lower() in {"", "true", "plaintext-only"}
        or bool(_CHROME_NAME.search(f"{a.get('id', '')} {a.get('class', '')}"))
    )


def positions(root: Node) -> Iterator[Position]:
    pending: list[tuple[Node, tuple[Node, ...]]] = [(root, ())]
    order = 0
    while pending:
        node, parents = pending.pop()
        if chrome(node):
            continue
        yield Position(node, parents, order)
        order += 1
        if node.children:
            below = (*parents, node)  # one tuple for all the children
            pending.extend((child, below) for child in node.children[::-1])


def control(node: Node) -> bool:
    return (
        node.tag in {"select", "fieldset"}
        or (node.tag == "input" and bool(input_kind(node.attrs)))
        or role(node) in _ROLES
        or node.attrs.get("aria-haspopup") == "listbox"
        or node.attrs.get("aria-pressed") == "true"
    )


def _text(node: Node, *, label_only: bool = False) -> str:
    # Text inherits visibility from a collapsed option. Its own hidden descendants
    # are not part of the display value; a referenced hidden label is still a name.
    inherited = node.styles.get("visibility")
    pending = [node]
    text: list[str] = []
    while pending:
        current = pending.pop()
        if current.tag == "#comment" or (
            current is not node
            and (
                current.tag in _TEXT_SKIP
                or "hidden" in current.attrs
                or current.attrs.get("aria-hidden") == "true"
                or current.styles.get("display") == "none"
                or current.styles.get("opacity") == "0"
                or (
                    current.styles.get("visibility") in {"hidden", "collapse"}
                    and current.styles.get("visibility") != inherited
                )
            )
        ):
            continue
        if label_only and current.tag in {"br", "p", "div", "li", "hr"} and current is not node:
            return ""
        if part := current.text:
            if label_only and text and text[-1][-1].isalnum() and part[0].isalnum():
                return ""
            text.append(part)
        pending.extend(reversed(current.children))
    return " ".join("".join(text).split())


def _one(nodes: tuple[Node, ...]) -> Node | None:
    return nodes[0] if len(nodes) == 1 else None


@dataclass(frozen=True, slots=True)
class Labels:
    ids: Mapping[str, Node | None]
    targets: Mapping[str, Node | None]

    def element(self, node: Node, parents: tuple[Node, ...] = ()) -> Node | None:
        return self.targets.get(node.attrs.get("id", "")) or next(
            (ancestor for ancestor in reversed(parents) if ancestor.tag == "label"), None
        )

    def name(self, node: Node, parents: tuple[Node, ...] = (), *, fallback: str = "") -> str:
        a = node.attrs
        references = a.get("aria-labelledby", "").split()
        if references:
            named = self.ids.get(references[0]) if len(references) == 1 else None
            return _text(named, label_only=True) if named is not None else ""
        if label := a.get("aria-label", "").strip():
            return label
        if linked := self.element(node, parents):
            return _text(linked, label_only=True)
        return a.get("title", "") or fallback


def _choice(label: str, value: str, *, target: str = "") -> Choice | None:
    name = short_text(_PICK.sub("", label.strip()).rstrip(":").strip())
    value = short_text(value)
    if not name or private_field(name) or not value:
        return None
    if re.search(rf"(?<!\w){re.escape(value)}(?!\w)", _LABEL_BOUNDARY.sub(" ", name), re.I):
        return None
    if re.fullmatch(
        r"(?:please )?(?:select|choose|pick)(?: an? (?:item|option))?|[-\u2013\u2014]+",
        value,
        re.I,
    ):
        return None
    return Choice(name[0].upper() + name[1:], value, target)


def _selected(
    node: Node, *, tag: str = "", member_role: str = "", attr: str = "aria-selected"
) -> Node | None:
    members = (
        child
        for child in walk(node)
        if child is not node and (child.tag == tag or role(child) == member_role != "")
    )
    return _one(
        tuple(
            child
            for child in members
            if (attr in child.attrs if tag == "option" else child.attrs.get(attr) == "true")
        )
    )


def _group(node: Node, labels: Labels, *, collapsed: bool = False) -> Choice | None:
    def members(parent: Node, parents: tuple[Node, ...]) -> Iterator[tuple[Node, tuple[Node, ...]]]:
        for child in parent.children:
            if child.tag == "fieldset" or role(child) == "radiogroup" or chrome(child):
                continue
            if collapsed and (
                "hidden" in child.attrs
                or "inert" in child.attrs
                or child.attrs.get("aria-hidden") == "true"
                or child.styles.get("display") == "none"
            ):
                continue
            if (child.tag == "input" and child.attrs.get("type", "").lower() == "radio") or role(
                child
            ) == "radio":
                yield child, parents
            elif collapsed or not hidden(child):
                yield from members(child, (*parents, child))

    radios = tuple(members(node, (node,)))
    if len({radio.attrs.get("name", "") for radio, _ in radios}) > 1:
        return None
    checked = [
        (radio, parents)
        for radio, parents in radios
        if "checked" in radio.attrs or radio.attrs.get("aria-checked") == "true"
    ]
    if len(checked) != 1:
        return None
    radio, parents = checked[0]
    member_label = labels.element(radio, parents)
    if not (collapsed or visible(radio) or (member_label and visible(member_label))):
        return None
    legend = next((child for child in node.children if child.tag == "legend"), None)
    name = labels.name(node, fallback=_text(legend, label_only=True) if legend else "")
    value = labels.name(radio, parents, fallback=_text(radio))
    picked = _choice(name, value)
    if not picked:
        return None
    # Leave rich labels (e.g. price or link content) to the existing reader.
    member_labels = (labels.element(member, ancestors) or member for member, ancestors in radios)
    remove = tuple(
        label
        for label in member_labels
        if not any(c.tag in {"a", "p", "div", "table"} for c in walk(label))
    )
    return replace(picked, remove=remove)


def _tabs(node: Node, labels: Labels) -> Choice | None:
    tab = _selected(node, member_role="tab")
    if not tab or not visible(tab) or not (target := tab.attrs.get("aria-controls")):
        return None
    picked = _choice(labels.name(node), labels.name(tab, fallback=_text(tab)))
    if not picked:
        return None
    return replace(picked, target=target, remove=(node,), needs_target=True)


def _listbox(position: Position, labels: Labels) -> tuple[Choice, Position] | None:
    node = position.node
    option = _selected(node, member_role="option")
    if option is None:
        return None
    name = labels.name(node)
    value = labels.name(option, fallback=_text(option))
    if visible(node):
        picked = _choice(name, value, target=node.attrs.get("aria-controls", ""))
        return (replace(picked, remove=(node,)), position) if picked and visible(option) else None
    # A collapsed popup establishes the value only if its nearby visible trigger
    # independently displays the same choice. A hidden responsive copy alone is not state.
    for distance, parent in enumerate(reversed(position.parents[-2:])):
        if not visible(parent):
            continue
        matches = tuple(
            child
            for child in parent.children
            if (child.tag == "button" or role(child) in {"button", "combobox"})
            and visible(child)
            and (_text(child) or child.attrs.get("aria-valuetext", "")).casefold()
            == value.casefold()
        )
        if trigger := _one(matches):
            parents = position.parents[: len(position.parents) - distance]
            popup_id = node.attrs.get("id", "")
            linked = (
                popup_id
                and labels.ids.get(popup_id) is node
                and trigger.attrs.get("aria-controls") == popup_id
            )
            picked = _choice(name or (labels.name(trigger, parents) if linked else ""), value)
            return (picked, Position(trigger, parents, position.order)) if picked else None
    return None


def read_choice(position: Position, labels: Labels) -> tuple[Choice, Position] | None:
    node, ancestors = position.node, position.parents
    if role(node) == "listbox":
        # The popup itself or its wrapper can be hidden while the trigger is shown.
        if not any(hidden(n) for n in ancestors[:-1]):
            return _listbox(position, labels)
        return None
    if not visible(node) or any(hidden(n) for n in ancestors):
        return None
    picked = _visible_choice(position, labels)
    return (picked, position) if picked else None


def _input(node: Node, label: str, target: str) -> Choice | None:
    kind = input_kind(node.attrs)
    if not scoped_input(label.strip().rstrip(":"), kind):
        return None
    value = node.input_value if node.input_value is not None else node.attrs.get("value", "")
    return _choice(label, input_value(value, kind), target=target)


def _custom(node: Node, label: str, target: str) -> Choice | None:
    a = node.attrs
    if a.get("aria-pressed") == "true":
        picked = _choice(label or _text(node, label_only=True), "On")
        if picked and (target or _LOCAL_TOGGLE.search(picked.label)):
            return replace(picked, target=target, remove=(node,), needs_target=bool(target))
        return None
    if role(node) == "combobox" and (value := a.get("aria-valuetext", "")):
        return _choice(label, value, target=target)
    if a.get("aria-haspopup") == "listbox":
        # Some triggers expose both the caption and displayed value as their name.
        caption, separator, value = label.partition(",")
        if separator and value.strip().casefold() == _text(node).casefold():
            return _choice(caption, value, target=target)
    return None


def _visible_choice(position: Position, labels: Labels) -> Choice | None:
    node, parents = position.node, position.parents
    label = labels.name(node, parents)
    target = node.attrs.get("aria-controls", "")
    if node.tag == "select":
        option = _selected(node, tag="option", attr="selected")
        return (
            _choice(label, option.attrs.get("label") or _text(option), target=target)
            if option and "disabled" not in option.attrs
            else None
        )
    if node.tag == "fieldset" or role(node) == "radiogroup":
        return _group(node, labels)
    if role(node) == "tablist":
        return _tabs(node, labels)
    if node.tag == "input":
        return _input(node, label, target)
    return _custom(node, label, target)
