//! `engine.extract.appended_pages`
use crate::data::appended_pages::LEAST_SHARE;
use crate::names::t;
use crate::py::{chars, strip};
use crate::tree::{Id, Tree};

fn is_main(tree: &Tree, n: Id) -> bool {
    tree.tag(n) == t::MAIN || tree.attr(n, "role") == Some("main")
}
fn size(tree: &Tree, n: Id) -> usize {
    chars(strip(&tree.text_content(n)))
}
/// A path is kept as each node's parent in one list, and spelled out only for a main region.
fn paths(tree: &Tree, root: Id) -> Vec<Vec<Id>> {
    let least = size(tree, root) as f64 * LEAST_SHARE;
    let mut found = vec![];
    let mut held: Vec<(Id, usize)> = vec![(root, 0)];
    let mut pending = vec![0];
    while let Some(at) = pending.pop() {
        let node = held[at].0;
        if is_main(tree, node) {
            if least > 0.0 && size(tree, node) as f64 >= least {
                let mut path = vec![node];
                let mut up = at;
                while up != 0 {
                    up = held[up].1;
                    path.push(held[up].0);
                }
                path.reverse();
                found.push(path);
            }
            continue;
        }
        for c in tree.kids(node).iter().rev() {
            if tree.frame_url(*c).is_none_or(str::is_empty) {
                pending.push(held.len());
                held.push((*c, at));
            }
        }
    }
    found
}
fn wrapper(first: &[Id], later: &[Id]) -> Option<Id> {
    let shared = first.iter().zip(later).take_while(|(a, b)| a == b).count();
    if shared == 0 || shared >= later.len() { None } else { Some(later[shared]) }
}
fn without(tree: &mut Tree, n: Id, dropped: &[Id]) -> Id {
    let mut kids = tree.kids(n).to_vec();
    kids.retain(|c| !dropped.contains(c));
    for c in &mut kids {
        *c = without(tree, *c, dropped);
    }
    tree.with_kids(n, &kids)
}
pub fn prune_appended_pages(tree: &mut Tree, root: Id) -> (Id, usize) {
    let paths = paths(tree, root);
    if paths.len() < 2 {
        return (root, 0);
    }
    let mut dropped: Vec<Id> = vec![];
    for later in &paths[1..] {
        if let Some(w) = wrapper(&paths[0], later)
            && !dropped.contains(&w)
            && tree.walk(w).any(|n| tree.tag(n) == t::H1)
        {
            dropped.push(w);
        }
    }
    if dropped.is_empty() {
        return (root, 0);
    }
    (without(tree, root, &dropped), dropped.len())
}
