"""Find the items of a reference page that keep their text behind a click on their name.

A reference generator prints one row per function and hides the text below each row until the row
is clicked, often without any markup that says so (no ARIA, no `<details>`): on one such page only
a tenth of the words were on the screen.

The shape looked for: several items built alike, each with a visible name of its own and a hidden
block of its own text right after it. Layout variants, hover cards and text no visitor ever sees
come in the same shape, so this module only finds and names such items; whether their text is read
is decided by the page itself (`open_items.py`).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from hearth.engine.extract.collapsed_panels import is_furniture, reading_panels
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.extract.selection.controls import chrome
from hearth.engine.extract.text_leaf import hidden_by_style
from hearth.engine.snapshot.dom import revealable
from hearth.engine.snapshot.page import Node

# Two alike are a menu and its twin, or two layouts of one block; three begin a list.
_ITEMS = 3
# A label or a price ("Check price") is no text of an item.
_WORDS = 6
_DISTINCT = 0.8
# A control with more words than this holds text, such as a row that is one large button.
_LABEL = 3
_SKIPPED = frozenset(
    {"script", "style", "template", "noscript", "head", "svg", "button", "select", "form", "a"}
)
_FIELDS = frozenset({"form", "input", "select", "textarea", "iframe"})
_UNREAD = frozenset({"script", "style", "template", "noscript", "svg", "#comment"})

# A button that says no more than "+ Show" or "Expand all": reference pages repeat it per section.
_OPENS = re.compile(r"\W*(?:show|expand)(?:\W+(?:all|details))?\W*", re.I)

_WORD = re.compile(r"\w+")

Kind = tuple[str, str]  # tag and first class
Shape = tuple[Kind, Kind, Kind]  # what holds the item, its name, its hidden text


@dataclass(slots=True)
class ClosedItems:
    """Items built alike: their visible names and the text hidden after each."""

    names: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    hidden: list[int] = field(default_factory=list)
    pairs: list[tuple[Node, Node]] = field(default_factory=list)
    linked: int = 0

    def is_reading(self) -> bool:
        count = len(self.names)
        words = sum(len(text.split()) for text in self.texts)
        pairs = zip(self.names, self.texts, strict=True)
        return (
            count >= _ITEMS
            and len(set(self.names)) >= _DISTINCT * count
            and len(set(self.texts)) >= _DISTINCT * count
            and words >= _WORDS * count
            and self.linked * 2 <= words
            # The same words again in another layout.
            and sum(text in name for name, text in pairs) * 2 < count
        )


def _kind(node: Node) -> Kind:
    return node.tag, next(iter(node.attrs.get("class", "").split()), "")


def _shown(node: Node) -> bool:
    return node.rect is not None and not hidden_by_style(node)


def _words(root: Node, *, shown: bool) -> str:
    parts: list[str] = []
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag in _UNREAD or (shown and not _shown(node)):
            continue
        if node.text:
            parts.append(node.text)
        pending.extend(reversed(node.children))
    return " ".join(" ".join(parts).split())


def _control(node: Node) -> bool:
    return (
        node.tag in {"button", "summary"}
        or node.attrs.get("role") == "button"
        or "aria-expanded" in node.attrs
    )


def _short_label(control: Node) -> bool:
    """Whether a control says no more than "Show" or "Expand all"."""
    count = 0
    pending = [control]
    while pending and count <= _LABEL:
        node = pending.pop()
        if node.tag not in _UNREAD and _shown(node):
            count += len(_WORD.findall(node.text))
            pending.extend(node.children)
    return count <= _LABEL


def shown_words(root: Node) -> Counter[str]:
    """The words on the screen, without the short labels of controls: "Show" turns into "Hide"."""
    found: Counter[str] = Counter()
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag in _UNREAD or not _shown(node) or (_control(node) and _short_label(node)):
            continue
        found.update(_WORD.findall(node.text))
        pending.extend(node.children)
    return found


def _body(node: Node) -> tuple[str, int] | None:
    """The hidden text and how many of its words are links; nothing for a form or a menu."""
    linked = 0
    pending = [node]
    while pending:
        child = pending.pop()
        if child.tag in _FIELDS or (child.tag != "#text" and is_furniture(child)):
            return None
        if child.tag == "a":
            linked += len(_words(child, shown=False).split())
        else:
            pending.extend(child.children)
    text = _words(node, shown=False)
    return (text, linked) if text else None


def _pairs(holder: Node) -> Iterator[tuple[Node, str, Node]]:
    """Each hidden child with the nearest visible named child before it."""
    named: tuple[Node, str] | None = None
    unread: list[Node] = []  # visible siblings since the last name; each is asked for words once
    for child in holder.children:
        if child.tag == "#text" or child.tag in _UNREAD:
            continue
        if _shown(child):
            unread.append(child)
        elif child.children:
            while unread:
                last = unread.pop()
                if text := _words(last, shown=True):
                    named = last, text
                    unread.clear()
            if named:
                yield *named, child


def _apart(node: Node) -> bool:
    """Menus, dialogs and consent panels, whatever words their name joins to "cookie"."""
    return is_furniture(node) or chrome(node)


def closed_items(root: Node) -> dict[Shape, ClosedItems]:
    """The groups of like items whose text is hidden after a visible name, by their shape."""
    groups: dict[Shape, ClosedItems] = {}
    pending = [root]
    while pending:
        node = pending.pop()
        hides = False
        for child in reversed(node.children):
            if not child.children or child.frame_url:
                continue
            if not _shown(child):
                hides = True
            elif child.tag not in _SKIPPED and not _apart(child) and not revealable(child):
                pending.append(child)  # what hides in a revealable node is read as it is
        if not hides or node.rect is None:
            continue
        for head, name, hidden in _pairs(node):
            if hidden.tag in _SKIPPED or _apart(hidden) or revealable(hidden):
                continue
            if (body := _body(hidden)) is None:
                continue
            group = groups.setdefault((_kind(node), _kind(head), _kind(hidden)), ClosedItems())
            group.names.append(name)
            group.texts.append(body[0])
            group.linked += body[1]
            group.hidden.append(id(hidden))
            group.pairs.append((head, hidden))
    found = {shape: group for shape, group in groups.items() if group.is_reading()}
    if not found:
        return found
    read = reading_panels(root).bodies.keys()  # panels their markup ties to a control
    return {shape: group for shape, group in found.items() if read.isdisjoint(group.hidden)}


@dataclass(frozen=True, slots=True)
class Place:
    """Where an item is in the page: its holder by position, the name and the block among the
    holder's elements, and the name's text for the page to be checked against."""

    holder: tuple[int, ...]
    name: int
    block: int
    text: str


def _elements(node: Node) -> list[Node]:
    """What the page calls `children`: no text, no pseudo-elements, no shadow root."""
    found = [c for c in node.children if c.tag[:1] not in {"#", ":"} and not c.shadow_root]
    # A capture lists the doctype before the page's one element, under the same name.
    return found[-1:] if node.tag == "#document" else found


def _letters(node: Node) -> str:
    parts: list[str] = []
    pending = [node]
    while pending:
        item = pending.pop()
        if item.tag[:1] == ":" or item.tag == "#comment" or item.shadow_root:
            continue
        parts.append(item.text)
        pending.extend(reversed(item.children))
    return "".join("".join(parts).split())


def places(root: Node, groups: Iterable[ClosedItems]) -> list[tuple[list[Place], list[str]]]:
    """The items of each group by their place, and the names of those inside a shadow root, which
    have none."""
    groups = list(groups)
    holders = {id(name) for group in groups for name, _ in group.pairs}
    found: dict[int, tuple[tuple[int, ...], int, dict[int, int]]] = {}
    pending: list[tuple[Node, tuple[int, ...]]] = [(root, ())]
    while pending:
        node, path = pending.pop()
        inside = _elements(node)
        index = {id(child): at for at, child in enumerate(inside)}
        for ident in holders & index.keys():
            found[ident] = path, index[ident], index
        pending.extend((child, (*path, at)) for at, child in enumerate(inside) if child.children)
    result = []
    for group in groups:
        placed: list[Place] = []
        apart: list[str] = []
        for text, (name, block) in zip(group.names, group.pairs, strict=True):
            if id(name) in found:
                path, at, index = found[id(name)]
                placed.append(Place(path, at, index[id(block)], _letters(name)))
            else:
                apart.append(text)
        result.append((placed, apart))
    return result


def closed_buttons(root: Node) -> tuple[str, int] | None:
    """The label that most buttons which only say "show" carry, and how many carry it."""
    labels: Counter[str] = Counter()
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag == "button" or node.attrs.get("role") == "button":
            if node.attrs.get("aria-haspopup", "false") == "false":
                label = _words(node, shown=True)
                labels[label] += _OPENS.fullmatch(label) is not None
            continue
        pending.extend(
            child
            for child in node.children
            if child.children and _shown(child) and not is_furniture(child)
        )
    label, count = next(iter(labels.most_common(1)), ("", 0))
    return (label, count) if count >= _ITEMS else None


def _printable(text: str) -> str:
    return "".join(ch for ch in text if ch.isprintable())[:60]


def unread_note(groups: Iterable[ClosedItems], *, again: bool = False) -> str:
    """One line that names the closed items whose text the reply does not hold.

    `again` marks the reading unfinished: with more time a later one can open them.
    """
    names = [name for group in groups for name in group.names]
    if not names:
        return ""
    shown = ", ".join(f"“{_printable(name)}”" for name in names[:3])
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return (
        f"{INCOMPLETE if again else 'closed_items_unread: '}{len(names)} items of this page are "
        f"closed and their text was not read: {shown}{more}. A click on an item's name shows it "
        "in a browser."
    )


def buttons_note(root: Node) -> str:
    """One line for sections that a page fills only when their button is pressed."""
    if (found := closed_buttons(root)) is None:
        return ""
    label, count = found
    return (
        f"closed_items_unread: {count} buttons “{_printable(label)}” on this page open text that "
        "was not read. A click on them shows it in a browser."
    )


def closed_note(root: Node) -> str:
    """What a reading of this page leaves closed when nothing on it may be clicked."""
    return unread_note(closed_items(root).values()) or buttons_note(root)
