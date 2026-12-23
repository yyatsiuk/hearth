//! `engine.extract.outside_main`
use crate::data::outside_main::{CONTROLS, FURNITURE, GRID_SHARE, INERT, PROSE_MIN};
use crate::joint::story_lists::prose_chars;
use crate::tree::{Change, Id, Kind, Tree};
use std::collections::HashSet;

fn holders(tree: &Tree, node: Id, main: Id, found: &mut HashSet<Id>) -> bool {
    let mut holds = node == main;
    for &child in tree.kids(node) {
        holds = holders(tree, child, main, found) || holds;
    }
    if holds && node != main {
        found.insert(node);
    }
    holds
}
/// The outermost prose blocks around `main` in page order; `None` marks where `main` is.
fn blocks(tree: &Tree, node: Id, main: Id, holders: &HashSet<Id>, out: &mut Vec<Option<Id>>) {
    if node == main {
        out.push(None);
    } else if INERT.has(tree.tag(node)) || FURNITURE.has(tree.tag(node)) {
    } else if !holders.contains(&node) && prose_chars(tree, node) as i64 >= PROSE_MIN {
        if !tree.walk(node).any(|item| CONTROLS.has(tree.tag(item))) {
            out.push(Some(node));
        }
    } else {
        for &child in tree.kids(node) {
            blocks(tree, child, main, holders, out);
        }
    }
}
fn found(tree: &Tree, root: Id, main: Id) -> (Vec<Id>, Vec<Id>) {
    let mut above = HashSet::new();
    holders(tree, root, main, &mut above);
    let mut all = vec![];
    blocks(tree, root, main, &above, &mut all);
    let (mut before, mut after, mut seen) = (vec![], vec![], false);
    for block in all {
        match block {
            None => seen = true,
            Some(b) if seen => after.push(b),
            Some(b) => before.push(b),
        }
    }
    (before, after)
}
pub fn with_outside_prose(tree: &mut Tree, root: Id, main: Id, selected: Id) -> Id {
    if prose_chars(tree, main) as f64 >= GRID_SHARE * f64::from(tree.stats(main).stripped()) {
        return selected;
    }
    let (mut kids, after) = found(tree, root, main);
    if kids.is_empty() && after.is_empty() {
        return selected;
    }
    kids.push(selected);
    kids.extend(after);
    let made = tree.element(Kind::Dom, "div", &kids);
    match tree.rect(selected) {
        Some(r) => tree.replace(made, Change { rect: Some(Some(r)), ..Change::default() }),
        None => made,
    }
}
