//! `engine.extract.fact_boxes`
use crate::names::t;
use crate::py::strip;
use crate::tree::{Id, Tree};

const LABEL_CHARS: usize = 40;
const FACTS: usize = 3;

fn is_fact(tree: &Tree, node: Id) -> bool {
    if !matches!(tree.tag(node), t::P | t::LI | t::DIV) {
        return false;
    }
    let mut parts = tree.kids(node).iter().copied().filter(|c| tree.tag(*c) != t::TEXT || !strip(tree.text(*c)).is_empty());
    let (Some(first), Some(last)) = (parts.next(), parts.last()) else { return false };
    if !matches!(tree.tag(first), t::STRONG | t::B) || tree.tag(last) != t::TEXT {
        return false;
    }
    let label = tree.text_content(first);
    (1..=LABEL_CHARS).contains(&strip(&label).chars().count()) && !tree.walk(node).any(|n| tree.tag(n) == t::A)
}
pub fn holds_facts(tree: &Tree, node: Id) -> bool {
    let (mut found, mut stack) = (0, vec![node]);
    while let Some(item) = stack.pop().filter(|_| found < FACTS) {
        if tree.tag(item) != t::A {
            found += usize::from(is_fact(tree, item));
            stack.extend(tree.kids(item));
        }
    }
    found >= FACTS
}
