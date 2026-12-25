//! `engine.extract.button_dates`
use crate::data::button_dates::{CHOICE_ROLES, PICKER_ROLES, STATE_ATTRS};
use crate::joint::time_text::date_free;
use crate::names::t;
use crate::patterns::button_dates::{PICKER_NAME, WHOLE_DATE};
use crate::py::squash;
use crate::tree::{Change, Id, Kind, Tree};

pub fn is_picker(tree: &Tree, n: Id) -> bool {
    if tree.attrs(n).len() == 0 {
        return false;
    }
    if tree.attr(n, "role").is_some_and(|r| PICKER_ROLES.contains(&r)) {
        return true;
    }
    let names = ["class", "id", "aria-label"].map(|k| tree.at(n, k)).join(" ");
    PICKER_NAME.is(&names)
}
/// Whether the button shows a state or is one choice among several.
pub fn is_control(tree: &Tree, n: Id) -> bool {
    STATE_ATTRS.iter().any(|a| tree.has(n, a)) || tree.attr(n, "role").is_some_and(|r| CHOICE_ROLES.contains(&r))
}
/// The outermost `<time>` elements below a node, in reading order.
fn times(tree: &Tree, n: Id) -> Vec<Id> {
    let mut found = vec![];
    let mut pending: Vec<Id> = tree.kids(n).iter().rev().copied().collect();
    while let Some(child) = pending.pop() {
        if tree.tag(child) == t::TIME {
            found.push(child);
        } else {
            pending.extend(tree.kids(child).iter().rev());
        }
    }
    found
}
fn names_a_day(tree: &Tree, time: Id) -> bool {
    let text = squash(&tree.text_content(time));
    !text.is_empty() && !date_free(&text) && !tree.at(time, "datetime").starts_with('P')
}
pub fn dated_button(tree: &mut Tree, n: Id, blocked: bool) -> Id {
    if tree.tag(n) != t::BUTTON || blocked || is_control(tree, n) {
        return n;
    }
    let mut kept: Vec<Id> = vec![];
    for time in times(tree, n) {
        if !names_a_day(tree, time) {
            continue;
        }
        if !kept.is_empty() {
            let rect = tree.rect(n);
            kept.push(tree.text_node(Kind::Dom, " ", rect));
        }
        kept.push(time);
    }
    if kept.is_empty() {
        if WHOLE_DATE.whole(&squash(&tree.text_content(n))).is_some() {
            return tree.replace(n, Change { tag: Some("span"), ..Change::default() });
        }
        return n;
    }
    tree.replace(n, Change { tag: Some("span"), kids: Some(kept), ..Change::default() })
}
