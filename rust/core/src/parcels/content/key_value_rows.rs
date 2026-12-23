//! `engine.extract.key_value_rows`
use super::{filled, is_text, new_node};
use crate::data::key_value_rows::{CELLS, INLINE, SKIP};
use crate::data::result_cards::{CARD_ITEM, CARD_LIST};
use crate::names::t;
use crate::py::{alpha, chars, fold, lstrip, rstrip, strip};
use crate::tree::{Change, Id, Kind, Tree};

fn children(tree: &Tree, n: Id) -> Vec<Id> {
    tree.kids(n).iter().copied().filter(|k| filled(tree, *k)).collect()
}
fn inline(tree: &Tree, n: Id) -> bool {
    INLINE.has(tree.tag(n)) && tree.kids(n).iter().all(|c| inline(tree, *c))
}
fn cell(tree: &mut Tree, mut n: Id) -> Option<Id> {
    if !CELLS.has(tree.tag(n)) {
        return None;
    }
    let mut kids = children(tree, n);
    while kids.len() == 1 && tree.tag(kids[0]) == t::DIV {
        n = kids[0];
        kids = children(tree, n);
    }
    if kids.is_empty() || !kids.iter().all(|c| inline(tree, *c)) {
        return None;
    }
    let own = tree.kids(n);
    let first = own.iter().position(|k| *k == kids[0])?;
    let last = own.iter().rposition(|k| *k == kids[kids.len() - 1])?;
    let mut made = own[first..=last].to_vec();
    if is_text(tree, made[0]) {
        let text = lstrip(tree.text(made[0])).to_string();
        made[0] = tree.replace(made[0], Change { text: Some(text), ..Change::default() });
    }
    let end = made.len() - 1;
    if is_text(tree, made[end]) {
        let text = rstrip(tree.text(made[end])).to_string();
        made[end] = tree.replace(made[end], Change { text: Some(text), ..Change::default() });
    }
    Some(tree.replace(n, Change { tag: Some("span"), kids: Some(made), ..Change::default() }))
}
fn item(tree: &mut Tree, left: Id, right: Id) -> Option<Id> {
    let label = cell(tree, left);
    let value = cell(tree, right);
    let (label, value) = (label?, value?);
    let (first, second) = (tree.text_content(label), tree.text_content(value));
    let (key, val) = (strip(&first), strip(&second));
    if !(1..=64).contains(&chars(key)) || !(1..=120).contains(&chars(val)) {
        return None;
    }
    if key.ends_with(['.', '!', '?']) || key.trim_end_matches(':').contains(':') || val.ends_with(['.', '?', '!']) {
        return None;
    }
    if !key.chars().next().is_some_and(alpha) || fold(key) == fold(val) {
        return None;
    }
    let separator = if key.ends_with([':', '\u{ff1a}']) { " " } else { ": " };
    let rect = tree.rect(left);
    let between = tree.text_node(Kind::Dom, separator, rect);
    let made = new_node(tree, Kind::Dom, "li", &[label, between, value]);
    Some(tree.replace(made, Change { rect: Some(rect), ..Change::default() }))
}
fn pairs(tree: &mut Tree, cells: &[Id]) -> Vec<Id> {
    let mut items = vec![];
    for pair in cells.chunks_exact(2) {
        match item(tree, pair[0], pair[1]) {
            Some(made) => items.push(made),
            None => return vec![],
        }
    }
    items
}
fn aligned(tree: &Tree, cells: &[Id]) -> bool {
    let boxes: Vec<_> = cells.iter().filter_map(|n| tree.rect(*n)).collect();
    if boxes.len() != cells.len() {
        return false;
    }
    let mut previous: Option<f64> = None;
    for pair in boxes.chunks_exact(2) {
        let (left, right) = (pair[0], pair[1]);
        if left.w.min(right.w).min(left.h).min(right.h) <= 0.0
            || (left.y + left.h).min(right.y + right.h) <= left.y.max(right.y)
            || left.x + left.w > right.x + 2.0
            || (left.x - boxes[0].x).abs() > 8.0
            || (right.x - boxes[1].x).abs() > 8.0
            || previous.is_some_and(|y| left.y <= y)
        {
            return false;
        }
        previous = Some(left.y);
    }
    true
}
fn flat(tree: &mut Tree, n: Id, cells: &[Id]) -> Vec<Id> {
    if cells.len() < 4 || !cells.len().is_multiple_of(2) {
        return vec![];
    }
    if tree.tag(n) == t::DL {
        if cells.iter().enumerate().any(|(i, c)| tree.tag(*c) != if i % 2 == 0 { t::DT } else { t::DD }) {
            return vec![];
        }
    } else if tree.tag(n) != t::DIV || !aligned(tree, cells) {
        return vec![];
    }
    pairs(tree, cells)
}
fn carded(tree: &Tree, n: Id) -> bool {
    tree.has(n, CARD_ITEM) || tree.has(n, CARD_LIST)
}
fn row(tree: &Tree, mut n: Id) -> Vec<Id> {
    if !matches!(tree.tag(n), t::DIV | t::LI) || carded(tree, n) {
        return vec![];
    }
    let mut cells = children(tree, n);
    while cells.len() == 1 && tree.tag(cells[0]) == t::DIV {
        n = cells[0];
        cells = children(tree, n);
    }
    if !matches!(cells.len(), 2 | 4) || !cells.iter().any(|c| tree.tag(*c) == t::DIV) {
        return vec![];
    }
    if tree.style(n, "display") == Some("table-row") || cells.chunks_exact(2).all(|p| aligned(tree, p)) {
        return cells;
    }
    let signature = shape(tree, &cells);
    if signature.chunks_exact(2).all(|p| p[0] != p[1]) {
        return cells;
    }
    vec![]
}
fn shape<'t>(tree: &'t Tree, cells: &[Id]) -> Vec<(u16, &'t str)> {
    cells.iter().map(|c| (tree.tag(*c), tree.at(*c, "class"))).collect()
}
pub fn normalize_key_value_rows(tree: &mut Tree, n: Id, product: bool) -> Id {
    if tree.kids(n).is_empty() || SKIP.has(tree.tag(n)) || carded(tree, n) {
        return n;
    }
    if matches!(tree.tag(n), t::DL | t::DIV) {
        let cells = children(tree, n);
        let made = flat(tree, n, &cells);
        if !made.is_empty() {
            return tree.replace(n, Change { tag: Some("ul"), kids: Some(made), ..Change::default() });
        }
    }
    let kids = tree.kids(n).to_vec();
    let mut result = Vec::with_capacity(kids.len());
    let mut start = 0;
    while start < kids.len() {
        let child = kids[start];
        let cells = row(tree, child);
        let first = if cells.is_empty() { vec![] } else { pairs(tree, &cells) };
        if first.is_empty() {
            result.push(normalize_key_value_rows(tree, child, product));
            start += 1;
            continue;
        }
        let found = first.len();
        let mut end = start + 1;
        let mut items = first;
        let mut next_row = end;
        while next_row < kids.len() {
            let peer = kids[next_row];
            if !filled(tree, peer) {
                next_row += 1;
                continue;
            }
            let more = row(tree, peer);
            if tree.tag(peer) != tree.tag(child) || shape(tree, &more) != shape(tree, &cells) {
                break;
            }
            let made = pairs(tree, &more);
            if made.is_empty() {
                break;
            }
            items.extend(made);
            next_row += 1;
            end = next_row;
        }
        let named = product
            && cells.len() == 2
            && aligned(tree, &cells)
            && cells.iter().all(|c| strip(tree.at(*c, "title")) == strip(&tree.text_content(*c)));
        if items.len() == found && !named {
            result.push(normalize_key_value_rows(tree, child, product));
            start += 1;
        } else {
            if matches!(tree.tag(n), t::OL | t::UL) && tree.tag(child) == t::LI {
                result.extend(items);
            } else {
                let rect = tree.rect(child);
                let list = new_node(tree, Kind::Dom, "ul", &items);
                result.push(tree.replace(list, Change { rect: Some(rect), ..Change::default() }));
            }
            start = end;
        }
    }
    tree.with_kids(n, &result)
}
