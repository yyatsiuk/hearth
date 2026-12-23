//! `engine.extract.time_dates`
use super::{is_text, kids_with, replace_kids, time_text};
use crate::data::time_dates::CODE;
use crate::joint::time_text::date_free;
use crate::names::t;
use crate::py::{rstrip, squash};
use crate::tree::{Change, Id, Tree};

/// The node with `suffix` after its last words, ahead of any whitespace that ends it.
fn after_text(tree: &mut Tree, n: Id, suffix: &str) -> Option<Id> {
    if is_text(tree, n) {
        let text = tree.text(n);
        let body = rstrip(text);
        if body.is_empty() {
            return None;
        }
        let made = format!("{body}{suffix}{}", &text[body.len()..]);
        return Some(tree.replace(n, Change { text: Some(made), ..Change::default() }));
    }
    for i in (0..tree.kids(n).len()).rev() {
        if let Some(changed) = after_text(tree, tree.kids(n)[i], suffix) {
            let kids = kids_with(tree, n, i, changed);
            return Some(replace_kids(tree, n, kids));
        }
    }
    None
}
fn annotated(tree: &mut Tree, n: Id) -> Id {
    let day = time_text::stated_day(tree.at(n, "datetime"));
    let shown = squash(&tree.text_content(n));
    if day.is_empty() || shown.is_empty() || time_text::has_year(&shown) || date_free(&shown) {
        return n;
    }
    after_text(tree, n, &format!(" ({day})")).unwrap_or(n)
}
/// The tree with each year-less `<time>` followed by the day its `datetime` states.
pub fn with_stated_days(tree: &mut Tree, n: Id, skip: bool) -> Id {
    let inner = skip || CODE.has(tree.tag(n)) || tree.tag(n) == t::TIME;
    let mut children = tree.kids(n).to_vec();
    for child in &mut children {
        *child = with_stated_days(tree, *child, inner);
    }
    let result = tree.with_kids(n, &children);
    if skip || tree.tag(n) != t::TIME { result } else { annotated(tree, result) }
}
