//! `engine.extract.duplicate_blocks`
//!
//! The parts of all blocks lie in one list in document order, so a block is a range of it and nothing is copied.
use crate::data::duplicate_blocks::{BLOCKS, HEADINGS, MIN_CHARS, SKIP};
use crate::joint::product_price::money;
use crate::names::t;
use crate::py::{chars, fold, printable, squash, strip};
use crate::tree::{Id, Tree};
use std::collections::{HashMap, HashSet};
use std::fmt::Write;
use std::ops::Range;

struct Block {
    path: Vec<Id>,
    parts: Range<usize>,
    size: usize,
    headed: bool,
}

/// `repr` of a text.
fn repr(s: &str, out: &mut String) {
    let quote = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    out.push(quote);
    for c in s.chars() {
        match c {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(c);
            }
            c if printable(c) => out.push(c),
            c => {
                let n = c as u32;
                let _ = match n {
                    0..=0xff => write!(out, "\\x{n:02x}"),
                    0x100..=0xffff => write!(out, "\\u{n:04x}"),
                    _ => write!(out, "\\U{n:08x}"),
                };
            }
        }
    }
    out.push(quote);
}

/// `repr((node.tag, href, src, alt, title, aria-label))`
fn labelled(tree: &Tree, n: Id) -> String {
    let mut out = String::from("(");
    repr(tree.name(n), &mut out);
    for k in ["href", "src", "alt", "title", "aria-label"] {
        out.push_str(", ");
        repr(tree.at(n, k), &mut out);
    }
    out.push(')');
    out
}

struct Collect<'a> {
    tree: &'a Tree,
    parts: Vec<String>,
    path: Vec<Id>,
    found: Vec<Block>,
}

impl Collect<'_> {
    /// The size and headedness of the node's parts; None where the node cannot be compared.
    fn collect(&mut self, n: Id) -> Option<(usize, bool)> {
        let tree = self.tree;
        let tag = tree.tag(n);
        if SKIP.has(tag) || tag == t::H1 || tree.frame_url(n).is_some_and(|u| !u.is_empty()) {
            if tag == t::ARTICLE {
                for &child in tree.kids(n) {
                    self.visit(child);
                }
            }
            return None;
        }
        let start = self.parts.len();
        let mut size = 0;
        let mut headed = HEADINGS.has(tag);
        if tag == t::IMG || tag == t::A {
            let key = labelled(tree, n);
            size += chars(&key);
            self.parts.push(key);
        }
        let mut comparable = true;
        for &child in tree.kids(n) {
            match self.visit(child) {
                Some((s, h)) => {
                    size += s;
                    headed |= h;
                }
                None => comparable = false,
            }
        }
        if !comparable {
            return None;
        }
        let text = squash(tree.text(n));
        if !text.is_empty() {
            size += chars(&text);
            self.parts.push(text);
        }
        if BLOCKS.has(tag) && self.parts.len() - start >= 3 && size as i64 >= MIN_CHARS {
            self.found.push(Block { path: self.path.clone(), parts: start..self.parts.len(), size, headed });
        }
        Some((size, headed))
    }
    fn visit(&mut self, child: Id) -> Option<(usize, bool)> {
        self.path.push(child);
        let out = self.collect(child);
        self.path.pop();
        out
    }
}

fn blocks(tree: &Tree, root: Id) -> (Vec<Block>, Vec<String>) {
    let mut c = Collect { tree, parts: vec![], path: vec![root], found: vec![] };
    c.collect(root);
    (c.found, c.parts)
}

fn positioned(tree: &Tree, n: Id) -> bool {
    matches!(tree.style(n, "position"), Some("sticky" | "fixed"))
}

fn has_h1(tree: &Tree, n: Id) -> bool {
    tree.walk(n).any(|k| tree.tag(k) == t::H1)
}

fn panel_roots(tree: &Tree, blocks: &[Block], parts: &[String]) -> Option<(Id, Id)> {
    let mut at: HashMap<&[String], usize> = HashMap::new();
    let mut tiers: Vec<Vec<&Block>> = vec![];
    for block in blocks {
        let own = &parts[block.parts.clone()];
        if own.len() <= 12 && own.iter().filter(|p| money(p).is_some()).count() >= 2 {
            let i = *at.entry(own).or_insert_with(|| {
                tiers.push(vec![]);
                tiers.len() - 1
            });
            tiers[i].push(block);
        }
    }
    let trigger = |branch: Id| {
        tree.walk(branch).any(|n| {
            matches!(tree.tag(n), t::H1 | t::ASIDE) || tree.attr(n, "role") == Some("complementary") || positioned(tree, n)
        })
    };
    for matches in &tiers {
        let first = &matches[0].path;
        for other in &matches[1..] {
            if let Some((&left, &right)) = first.iter().zip(&other.path).find(|(a, b)| a != b) {
                if trigger(left) || trigger(right) {
                    if has_h1(tree, right) && !has_h1(tree, left) {
                        return Some((right, left));
                    }
                    return Some((left, right));
                }
            }
        }
    }
    None
}

fn repeats(short: &Block, full: &Block, parts: &[String]) -> bool {
    let (a, b) = (&parts[short.parts.clone()], &parts[full.parts.clone()]);
    if a == b {
        return true;
    }
    if !(full.headed && short.headed && a.last() == b.last()) {
        return false;
    }
    let mut remaining = b.iter();
    a.iter().all(|part| remaining.any(|p| p == part))
}

fn purchase_parts(tree: &Tree, n: Id, out: &mut Vec<String>) {
    let tag = tree.tag(n);
    if tag == t::A && tree.attr(n, "href") == Some("#") {
        let words: Vec<&str> = tree.walk(n).map(|k| strip(tree.text(k))).filter(|s| !s.is_empty()).collect();
        if matches!(fold(&words.join(" ")).as_str(), "edit selections" | "edit options") {
            return;
        }
    }
    if tag == t::A || tag == t::IMG {
        out.push(labelled(tree, n));
    } else if matches!(tag, t::INPUT | t::IFRAME | t::VIDEO | t::AUDIO) {
        let mut held: Vec<(&str, &str)> = tree.attrs(n).collect();
        held.sort_unstable();
        let mut key = String::from("(");
        repr(tree.name(n), &mut key);
        key.push_str(", (");
        for (k, v) in held {
            repr(k, &mut key);
            key.push_str(": ");
            repr(v, &mut key);
            key.push_str(", ");
        }
        key.push_str("))");
        out.push(key);
    }
    let text = squash(tree.text(n));
    if !text.is_empty() {
        out.push(text);
    }
    for &child in tree.kids(n) {
        purchase_parts(tree, child, out);
    }
}

fn sticky_copies(tree: &Tree, root: Id, main: Id, side: Id) -> HashSet<Id> {
    let found: HashSet<Id> = tree.walk(root).filter(|n| *n == main || *n == side).collect();
    let mut removed = HashSet::new();
    if !found.contains(&main) || !found.contains(&side) {
        return removed;
    }
    let mut primary = vec![];
    purchase_parts(tree, main, &mut primary);
    for node in tree.walk(side) {
        if !positioned(tree, node) {
            continue;
        }
        let mut parts = vec![];
        purchase_parts(tree, node, &mut parts);
        if parts.iter().filter(|p| money(p).is_some()).count() >= 2 {
            let mut remaining = primary.iter();
            if parts.iter().all(|p| remaining.any(|q| q == p)) {
                removed.insert(node);
            }
        }
    }
    removed
}

fn without(tree: &mut Tree, n: Id, removed: &HashSet<Id>) -> Id {
    let kids = tree.kids(n).to_vec();
    let mut kept = Vec::with_capacity(kids.len());
    for c in kids {
        if !removed.contains(&c) {
            kept.push(without(tree, c, removed));
        }
    }
    tree.with_kids(n, &kept)
}

pub fn deduplicate_blocks(tree: &mut Tree, root: Id) -> (Id, usize) {
    let (blocks, parts) = blocks(tree, root);
    let Some((main, side)) = panel_roots(tree, &blocks, &parts) else { return (root, 0) };
    let order: HashMap<Id, usize> = tree.walk(root).enumerate().map(|(i, n)| (n, i)).collect();
    let mut by_start: HashMap<(bool, &str), Vec<&Block>> = HashMap::new();
    let mut removed = sticky_copies(tree, root, main, side);
    let mut sorted: Vec<&Block> = blocks.iter().collect();
    let last = |b: &Block| b.path[b.path.len() - 1];
    sorted.sort_by_cached_key(|b| (std::cmp::Reverse(b.size), b.path.contains(&side), order[&last(b)]));
    for block in sorted {
        if (!block.path.contains(&main) && !block.path.contains(&side)) || block.path.iter().any(|n| removed.contains(n)) {
            continue;
        }
        let key = parts[block.parts.start].as_str();
        let on_side = block.path.contains(&side);
        if by_start.get(&(!on_side, key)).is_some_and(|held| held.iter().any(|full| repeats(block, full, &parts))) {
            removed.insert(last(block));
        } else {
            by_start.entry((on_side, key)).or_default().push(block);
        }
    }
    if removed.is_empty() {
        return (root, 0);
    }
    (without(tree, root, &removed), removed.len())
}
