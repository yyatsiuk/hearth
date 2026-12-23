//! `engine.extract.selection.disclosure`
use super::selection_controls::{group, positions, text, Choice, Labels, Position};
use super::selection_items::disclosure_button;
use crate::joint::selection_controls::{hidden, role, visible};
use crate::names::t;
use crate::py::fold;
use crate::tree::{Id, Tree};

pub fn disclosed_choice(tree: &Tree, at: &Position, labels: &Labels) -> Option<Choice> {
    let node = at.node;
    if !disclosure_button(tree, node) || !visible(tree, node) || at.parents.iter().any(|n| hidden(tree, *n)) {
        return None;
    }
    let panel = labels.get(tree.at(node, "aria-controls"))?;
    if visible(tree, panel) {
        return None;
    }
    let above = &at.parents[at.parents.len().saturating_sub(2)..];
    if !above.iter().any(|p| tree.kids(*p).contains(&panel)) {
        return None;
    }
    let groups: Vec<Id> = positions(tree, panel)
        .into_iter()
        .map(|p| p.node)
        .filter(|&n| tree.tag(n) == t::FIELDSET || role(tree, n) == "radiogroup")
        .collect();
    let [only] = groups[..] else { return None };
    let choice = group(tree, only, labels, true)?;
    let name = labels.name(tree, node, &at.parents, &text(tree, node, true));
    (fold(&name) == fold(&choice.label)).then_some(choice)
}
