//! `engine.extract.edge_tables`
use crate::names::t;
use crate::py::strip;
use crate::tree::{Id, Rect, Tree};

pub fn text_beside(tree: &Tree, table: Id, root: Id) -> bool {
    tree.rect(table).is_some_and(|b| any_beside(tree, root, table, b))
}
pub fn has_column_headings(tree: &Tree, table: Id) -> bool {
    let Some(row) = first_row(tree, table) else { return false };
    let cells: Vec<Id> = tree.kids(row).iter().copied().filter(|c| matches!(tree.tag(*c), t::TH | t::TD)).collect();
    cells.len() > 1 && cells.iter().all(|c| tree.tag(*c) == t::TH)
}
fn level_beside(rect: Rect, b: Rect) -> bool {
    let level = rect.y < b.y + b.h && rect.y + rect.h > b.y;
    level && (rect.x >= b.x + b.w || rect.x + rect.w <= b.x)
}
/// Python's `_text_rects` and the `any` over it in one walk.
fn any_beside(tree: &Tree, node: Id, without: Id, b: Rect) -> bool {
    if node == without {
        return false;
    }
    if tree.tag(node) == t::TEXT
        && !strip(tree.text(node)).is_empty()
        && tree.rect(node).is_some_and(|r| r.w > 0.0 && level_beside(r, b))
    {
        return true;
    }
    tree.kids(node).iter().any(|c| any_beside(tree, *c, without, b))
}
/// `next(_rows(table), None)`.
fn first_row(tree: &Tree, node: Id) -> Option<Id> {
    tree.kids(node).iter().find_map(|&child| match tree.tag(child) {
        t::TR => Some(child),
        t::THEAD | t::TBODY | t::TFOOT => first_row(tree, child),
        _ => None,
    })
}
