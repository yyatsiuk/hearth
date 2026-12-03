"""Read a labelled choice exposed by a collapsed result control."""

from hearth.engine.extract.selection.controls import (
    Choice,
    Labels,
    Position,
    _group,
    _text,
    hidden,
    positions,
    role,
    visible,
)
from hearth.engine.extract.selection.items import disclosure_button


def disclosed_choice(at: Position, labels: Labels) -> Choice | None:
    node = at.node
    if not disclosure_button(node) or not visible(node) or any(hidden(n) for n in at.parents):
        return None
    panel = labels.ids.get(node.attrs["aria-controls"])
    if panel is None or visible(panel):
        return None
    if not any(panel is c for parent in at.parents[-2:] for c in parent.children):
        return None
    groups = [
        p.node for p in positions(panel) if p.node.tag == "fieldset" or role(p.node) == "radiogroup"
    ]
    if len(groups) != 1 or not (choice := _group(groups[0], labels, collapsed=True)):
        return None
    name = labels.name(node, at.parents, fallback=_text(node, label_only=True))
    return choice if name.casefold() == choice.label.casefold() else None
