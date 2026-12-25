//! `engine.extract.content_buttons`
use super::button_dates::is_control;
use crate::data::content_buttons::{CHARS, HEADINGS, LINES, SKIPPED};
use crate::data::inline_text::BLOCK_TAGS;
use crate::joint::text_leaf::hidden_by_style;
use crate::names::t;
use crate::py::{chars, strip};
use crate::tree::{Change, Id, Tree};
use std::collections::HashSet;

/// The button's shown lines: those in a heading, those outside one, and their characters.
#[derive(Default)]
struct Shown {
    headings: HashSet<Id>,
    others: HashSet<Id>,
    chars: i64,
}
fn starts_line(tree: &Tree, n: Id) -> bool {
    match tree.style(n, "display") {
        Some(display) if !display.is_empty() => !display.starts_with("inline") && display != "contents",
        _ => BLOCK_TAGS.has(tree.tag(n)),
    }
}
fn collect(tree: &Tree, n: Id, line: Id, heading: bool, shown: &mut Shown) {
    for child in tree.kids(n) {
        let child = *child;
        if SKIPPED.has(tree.tag(child)) || hidden_by_style(tree, child) {
            continue;
        }
        if tree.tag(child) == t::TEXT {
            let text = strip(tree.text(child));
            if tree.boxed(child) && !text.is_empty() {
                if heading { &mut shown.headings } else { &mut shown.others }.insert(line);
                shown.chars += chars(text) as i64;
            }
            continue;
        }
        let below = if starts_line(tree, child) { child } else { line };
        collect(tree, child, below, heading || HEADINGS.has(tree.tag(child)), shown);
    }
}
/// The card as a plain block, or the button itself when it is only a control.
pub fn content_button(tree: &mut Tree, n: Id, blocked: bool) -> Id {
    if tree.tag(n) != t::BUTTON || blocked || tree.has(n, "aria-expanded") || tree.has(n, "aria-haspopup") {
        return n;
    }
    let mut shown = Shown::default();
    collect(tree, n, n, false, &mut shown);
    let titled = !shown.headings.is_empty() && !shown.others.is_empty() && !is_control(tree, n);
    let lines = (shown.headings.len() + shown.others.len()) as i64;
    if titled || (lines >= LINES && shown.chars >= CHARS) {
        return tree.replace(n, Change { tag: Some("div"), ..Change::default() });
    }
    n
}
