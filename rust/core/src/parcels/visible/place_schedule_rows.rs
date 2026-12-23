//! `engine.extract.place.schedule_rows`
use crate::data::place_schedule_rows::MIN_DAYS;
use crate::names::t;
use crate::patterns::place_schedule_rows::DAY;
use crate::py::{fold, head};
use crate::tree::{Id, Tree};
use std::collections::HashSet;

fn rows(tree: &Tree, n: Id) -> Vec<Id> {
    tree.kids(n).iter().copied().filter(|c| tree.tag(*c) == t::TR).collect()
}
/// Class names of the parts a shown row hides.
fn hidden_classes(tree: &Tree, row: Id, found: &mut HashSet<String>) {
    let mut pending = tree.kids(row).to_vec();
    while let Some(part) = pending.pop() {
        if tree.tag(part) == t::TEXT {
            continue;
        }
        if !tree.boxed(part) && !tree.at(part, "class").is_empty() {
            found.insert(tree.at(part, "class").to_string());
            continue;
        }
        pending.extend_from_slice(tree.kids(part));
    }
}
fn without(tree: &mut Tree, n: Id, classes: &HashSet<String>) -> Id {
    let kept: Vec<Id> = tree
        .kids(n)
        .iter()
        .copied()
        .filter(|c| tree.tag(*c) == t::TEXT || !tree.attr(*c, "class").is_some_and(|v| classes.contains(v)))
        .collect();
    let children: Vec<Id> = kept.into_iter().map(|c| without(tree, c, classes)).collect();
    tree.with_kids(n, &children)
}
/// The table body with its hidden weekday rows ready to read, or None.
pub fn weekday_rows(tree: &mut Tree, n: Id) -> Option<Id> {
    if !matches!(tree.tag(n), t::TABLE | t::TBODY) {
        return None;
    }
    let rows = rows(tree, n);
    let shown: Vec<Id> = rows.iter().copied().filter(|r| tree.boxed(*r)).collect();
    if shown.is_empty() || shown.len() == rows.len() {
        return None;
    }
    // Word by word: the text of separate nodes runs together.
    let mut days = HashSet::new();
    for &row in &rows {
        for i in tree.walk(row).filter(|i| tree.tag(*i) == t::TEXT) {
            days.extend(DAY.each(tree.text(i)).iter().map(|m| fold(head(m.all(), 3))));
        }
    }
    if (days.len() as i64) < MIN_DAYS {
        return None;
    }
    let mut classes = HashSet::new();
    shown.iter().for_each(|r| hidden_classes(tree, *r, &mut classes));
    let children: Vec<Id> = tree.kids(n).to_vec().into_iter().map(|r| without(tree, r, &classes)).collect();
    Some(tree.with_kids(n, &children))
}
