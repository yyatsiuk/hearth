//! `engine.extract.outside_main`
use super::split_address;
use crate::data::outside_main::{CODE, CONTROLS, FURNITURE, GRID_SHARE, INERT, GROUPS, HEADINGS, LINKED, PROSE_MIN, TITLES};
use crate::fail::R;
use crate::joint::story_lists::prose_chars;
use crate::patterns::outside_main::{NOT_WORD, PAGE_FILE, QUALIFIED};
use crate::names::t;
use crate::py::{chars, fold, strip};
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
fn words(text: &str) -> Vec<String> {
    NOT_WORD.split(&fold(text)).into_iter().flatten().filter(|word| !word.is_empty()).map(str::to_string).collect()
}
fn address(url: &str) -> R<String> {
    let path = split_address(url)?.path;
    let last = path.trim_end_matches('/').rsplit('/').next().unwrap_or("");
    Ok(words(&PAGE_FILE.put(last, "")).concat())
}
fn names(tree: &Tree, node: Id, address: &str) -> bool {
    let text = tree.text_content(node);
    let text = strip(&text);
    let Some(found) = QUALIFIED.starts(text) else { return false };
    if found.end() < text.len() && !found.all().contains("::") {
        return false;
    }
    let (stats, words) = (tree.stats(node), words(found.all()));
    stats.anchor_chars < stats.stripped()
        && words.iter().all(|word| address.contains(word.as_str()))
        && words.iter().map(|word| chars(word)).sum::<usize>() * 2 >= chars(address)
}
fn named(tree: &Tree, node: Id, address: &str) -> Option<Id> {
    if matches!(tree.tag(node), t::TEXT | t::A) {
        return None;
    }
    if names(tree, node, address) {
        return Some(node);
    }
    tree.kids(node).iter().find_map(|&child| named(tree, child, address))
}
fn linked(tree: &Tree, node: Id) -> bool {
    let stats = tree.stats(node);
    let share = f64::from(stats.stripped()) * LINKED;
    GROUPS.has(tree.tag(node)) && 0.0 < share && share <= f64::from(stats.anchor_chars)
}
fn without_links(tree: &mut Tree, node: Id) -> Id {
    if tree.stats(node).anchors == 0 {
        return node;
    }
    let mut kept = vec![];
    for child in tree.kids(node).to_vec() {
        if !linked(tree, child) {
            kept.push(without_links(tree, child));
        }
    }
    tree.with_kids(node, &kept)
}
fn described(tree: &Tree, blocks: &[Id]) -> Vec<Id> {
    let mut found = vec![];
    for &block in blocks {
        let holds = |wanted: &dyn Fn(u16) -> bool| tree.walk(block).any(|node| wanted(tree.tag(node)));
        if holds(&|tag| HEADINGS.has(tag)) {
            break;
        }
        if !holds(&|tag| CONTROLS.has(tag)) && (!holds(&|tag| tag == t::A) || holds(&|tag| CODE.has(tag))) {
            found.push(block);
        }
    }
    found
}
fn from_name(tree: &mut Tree, node: Id, named: Id) -> Id {
    if node == named {
        return node;
    }
    let children = tree.kids(node).to_vec();
    let Some(at) = children.iter().position(|c| tree.walk(*c).any(|item| item == named)) else { return node };
    let mut kept: Vec<Id> = children[..at].iter().copied().filter(|child| tree.stats(*child).anchors == 0).collect();
    kept.push(from_name(tree, children[at], named));
    kept.extend(described(tree, &children[at + 1..]));
    tree.with_kids(node, &kept)
}
fn beside(tree: &Tree, node: Id, main: Id, holders: &HashSet<Id>, found: &mut Vec<Id>) {
    for &child in tree.kids(node) {
        if child == main {
            break;
        }
        if holders.contains(&child) {
            return beside(tree, child, main, holders, found);
        }
        found.push(child);
    }
}
pub fn with_page_head(tree: &mut Tree, root: Id, main: Id, url: &str) -> R<Id> {
    let address = address(url)?;
    let titles: Vec<Id> = tree.walk(main).filter(|n| TITLES.has(tree.tag(*n))).collect();
    if titles.iter().filter(|n| tree.tag(**n) == t::H1).count() == 1 || titles.iter().any(|n| names(tree, *n, &address)) {
        return Ok(main);
    }
    let (mut above, mut blocks) = (HashSet::new(), vec![]);
    holders(tree, root, main, &mut above);
    beside(tree, root, main, &above, &mut blocks);
    let found = (0..blocks.len()).rev().find_map(|at| named(tree, blocks[at], &address).map(|n| (at, n)));
    let Some((at, name)) = found else { return Ok(main) };
    let head = from_name(tree, blocks[at], name);
    let mut kids = vec![without_links(tree, head)];
    kids.extend(described(tree, &blocks[at + 1..]));
    kids.push(main);
    let made = tree.element(Kind::Dom, "div", &kids);
    Ok(match tree.rect(main) {
        Some(r) => tree.replace(made, Change { rect: Some(Some(r)), ..Change::default() }),
        None => made,
    })
}
