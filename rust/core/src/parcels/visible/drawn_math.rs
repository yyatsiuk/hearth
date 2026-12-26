//! `engine.extract.drawn_math`: formulas drawn with no text beside their hidden MathML.
use crate::joint::text_leaf::hidden_by_style;
use crate::names::t;
use crate::patterns::content::HIDDEN_STYLE;
use crate::py::{split, strip};
use crate::tree::{Id, Tree};
use std::collections::HashSet;

fn hidden(tree: &Tree, n: Id) -> bool {
    hidden_by_style(tree, n) || HIDDEN_STYLE.is(tree.at(n, "style"))
}
fn holds_math(tree: &Tree, n: Id) -> bool {
    tree.walk(n).any(|c| tree.tag(c) == t::MATH)
}
fn blank(tree: &Tree, n: Id) -> bool {
    tree.tag(n) == t::TEXT && strip(tree.text(n)).is_empty()
}
fn drawing(tree: &Tree, n: Id) -> bool {
    let drawn = tree.name(n) == "mjx-container" || split(tree.at(n, "class")).any(|c| c == "katex");
    drawn && !tree.has(n, "data-tex") && !hidden_by_style(tree, n) && !holds_math(tree, n) && strip(&tree.text_content(n)).is_empty()
}
fn source(tree: &Tree, n: Id) -> Option<Id> {
    if tree.tag(n) == t::MATH {
        return hidden(tree, n).then_some(n);
    }
    let held: Vec<Id> = tree.kids(n).iter().copied().filter(|c| !blank(tree, *c)).collect();
    if !strip(tree.text(n)).is_empty() || held.len() != 1 || tree.tag(held[0]) != t::MATH {
        return None;
    }
    (hidden(tree, n) || hidden(tree, held[0])).then_some(held[0])
}
pub fn drawn_formulas(tree: &mut Tree, n: Id) -> (Id, i64) {
    if !tree.kids(n).iter().any(|c| drawing(tree, *c)) {
        return (n, 0);
    }
    let mut children = tree.kids(n).to_vec();
    let near: Vec<usize> = (0..children.len()).filter(|i| !blank(tree, children[*i])).collect();
    let drawings: Vec<usize> = (0..children.len()).filter(|i| drawing(tree, children[*i])).collect();
    let mut moved = HashSet::new();
    for at_drawing in drawings {
        let Some(at) = near.iter().position(|i| *i == at_drawing) else { continue };
        let before = &near[at.saturating_sub(1)..at];
        let after = &near[at + 1..(at + 2).min(near.len())];
        // The one before first; each source serves one drawing.
        for &index in before.iter().chain(after) {
            if !moved.contains(&index)
                && let Some(found) = source(tree, children[index])
            {
                children[at_drawing] = found;
                moved.insert(index);
                break;
            }
        }
    }
    let kept: Vec<Id> = children.iter().enumerate().filter(|(i, _)| !moved.contains(i)).map(|(_, c)| *c).collect();
    (tree.with_kids(n, &kept), moved.len() as i64)
}
