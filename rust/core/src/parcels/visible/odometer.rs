//! `engine.extract.odometer`
use crate::names::t;
use crate::py::{split, strip};
use crate::tree::{Change, Id, Kind, Tree};

fn has(tree: &Tree, n: Id, name: &str) -> bool {
    split(tree.at(n, "class")).any(|c| c == name)
}
fn glyph(tree: &Tree, digit: Id) -> Option<String> {
    let clip = tree.walk(digit).find(|n| has(tree, *n, "odometer-digit-inner")).and_then(|n| tree.rect(n))?;
    if clip.h <= 0.0 {
        return None;
    }
    // The glyph covering most of the window is the displayed digit.
    let mut visible = 0.0;
    let mut found = None;
    for item in tree.walk(digit) {
        if let Some(b) = tree.rect(item)
            && has(tree, item, "odometer-value")
        {
            let overlap = (b.y + b.h).min(clip.y + clip.h) - b.y.max(clip.y);
            if overlap > visible {
                (visible, found) = (overlap, Some(item));
            }
        }
    }
    found.map(|item| tree.text_content(item))
}
pub fn reel_value(tree: &mut Tree, n: Id) -> Option<Id> {
    if !split(tree.at(n, "class")).any(|c| c == "odometer" || c == "odometer-inside") {
        return None;
    }
    let mut parts: Vec<String> = vec![];
    for &child in tree.kids(n) {
        if has(tree, child, "odometer-digit") {
            parts.push(glyph(tree, child)?);
        } else if has(tree, child, "odometer-formatting-mark") {
            parts.push(tree.text_content(child));
        } else if !(tree.name(child).starts_with("::") || (tree.tag(child) == t::TEXT && strip(tree.text(child)).is_empty())) {
            return None;
        }
    }
    if parts.is_empty() {
        return None;
    }
    let rect = tree.rect(n);
    let text = tree.text_node(Kind::Dom, &parts.concat(), rect);
    Some(tree.replace(n, Change { kids: Some(vec![text]), ..Change::default() }))
}
