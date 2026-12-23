//! `engine.extract.side_lists`
use super::split_address;
use crate::data::side_lists::{COLUMN_SHARE, CONTAINERS, DENSITY, HEADLINE_WORDS, MIN_LINKS};
use crate::fail::R;
use crate::names::t;
use crate::page::Page;
use crate::py::{lower, split};
use crate::tree::{Id, Rect, Tree};
use crate::url::clean_url;
use std::collections::HashSet;

fn text(tree: &Tree, n: Id) -> u32 {
    tree.stats(n).stripped()
}
fn column(tree: &Tree, root: Id) -> Vec<Id> {
    let total = text(tree, root);
    let mut path = vec![root];
    let mut last = root;
    while total != 0 {
        let inner = tree.kids(last).iter().find(|c| f64::from(text(tree, **c)) >= f64::from(total) * COLUMN_SHARE);
        match inner {
            Some(&c) if tree.tag(c) != t::TEXT => {
                path.push(c);
                last = c;
            }
            _ => break,
        }
    }
    path
}
fn beside(b: Rect, column: Rect) -> bool {
    b.x >= column.x + column.w - 1.0 || b.x + b.w <= column.x + 1.0
}
fn host(url: &str) -> R<String> {
    let name = split_address(url)?.hostname().unwrap_or_default();
    let name = lower(&name);
    Ok(name.strip_prefix("www.").unwrap_or(&name).to_string())
}
fn side_list(tree: &Tree, node: Id, column: Rect, page: &str, base: &str) -> R<bool> {
    if !CONTAINERS.has(tree.tag(node)) || !tree.rect(node).is_some_and(|b| b.w > 0.0 && b.h > 0.0 && beside(b, column)) {
        return Ok(false);
    }
    let shown = text(tree, node);
    let anchors: Vec<Id> = tree.walk(node).filter(|n| tree.tag(*n) == t::A && !tree.at(*n, "href").is_empty()).collect();
    let linked: u64 = anchors.iter().map(|a| u64::from(text(tree, *a))).sum();
    let mut targets = HashSet::new();
    for a in &anchors {
        if let Some(url) = clean_url(tree.at(*a, "href"), base)?.filter(|u| !u.is_empty())
            && host(&url)? == page
            && url != base
        {
            targets.insert(url);
        }
    }
    let words: usize = anchors.iter().map(|a| split(&tree.text_content(*a)).count()).sum();
    Ok(shown != 0
        && linked as f64 > f64::from(shown) * DENSITY
        && targets.len() as i64 >= MIN_LINKS
        && words as i64 >= HEADLINE_WORDS * anchors.len() as i64)
}
fn prune(tree: &mut Tree, node: Id, path: &[Id], column: Rect, page: &str, base: &str) -> R<(Id, usize)> {
    let mut children = Vec::with_capacity(tree.kids(node).len());
    let mut removed = 0;
    let on_path = if path.len() > 1 && path[0] == node { Some(path[1]) } else { None };
    for i in 0..tree.kids(node).len() {
        let child = tree.kids(node)[i];
        if on_path == Some(child) {
            if path.len() > 2 {
                let (kept, count) = prune(tree, child, &path[1..], column, page, base)?;
                children.push(kept);
                removed += count;
            } else {
                children.push(child);
            }
        } else if side_list(tree, child, column, page, base)? {
            removed += 1;
        } else {
            let (kept, count) = prune(tree, child, &[], column, page, base)?;
            children.push(kept);
            removed += count;
        }
    }
    Ok((if removed != 0 { tree.with_kids(node, &children) } else { node }, removed))
}
pub fn prune_side_lists(tree: &mut Tree, root: Id, snapshot: &Page, base: &str) -> R<(Id, usize)> {
    let path = column(tree, root);
    match tree.rect(path[path.len() - 1]) {
        Some(column) if path.len() >= 2 && column.w > 0.0 => {
            let page = host(&snapshot.final_url)?;
            prune(tree, root, &path, column, &page, base)
        }
        _ => Ok((root, 0)),
    }
}
