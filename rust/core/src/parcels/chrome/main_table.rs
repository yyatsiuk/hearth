//! `engine.extract.main_table`
use crate::joint::drawn_tables::{header_row, row_cells, table_rows};
use crate::names::t;
use crate::py::{split, strip};
use crate::tree::{Id, Tree};
use std::collections::HashMap;

fn record_width(tree: &Tree, row: Id, columns: usize) -> usize {
    let cells = row_cells(tree, row);
    let width = cells.len();
    let layout = |n: Id| matches!(tree.tag(n), t::ARTICLE | t::SECTION | t::FORM | t::UL | t::OL | t::NAV | t::H1 | t::H2 | t::H3 | t::TABLE);
    if width < 2 || cells.iter().any(|&cell| tree.walk(cell).any(layout)) {
        return 0;
    }
    let value = |cell: &&Id| !strip(&tree.text_content(**cell)).is_empty() && !tree.walk(**cell).any(|n| tree.tag(n) == t::A);
    let values = cells.iter().filter(value).count();
    if values >= (if width == columns { 1 } else { 2 }) { width } else { 0 }
}
fn size(tree: &Tree, n: Id) -> usize {
    split(&tree.text_content(n)).map(crate::py::chars).sum()
}
pub fn table_landmark(tree: &Tree, root: Id) -> Option<Id> {
    let mut total = None;
    for aside in tree.walk(root) {
        if tree.tag(aside) != t::ASIDE && tree.attr(aside, "role") != Some("complementary") {
            continue;
        }
        for table in tree.walk(aside) {
            if tree.tag(table) != t::TABLE || matches!(tree.attr(table, "role"), Some("presentation" | "none")) {
                continue;
            }
            let total = *total.get_or_insert_with(|| size(tree, root));
            if size(tree, table) * 2 <= total {
                continue;
            }
            if tree.walk(table).any(|n| n != table && tree.tag(n) == t::TABLE) {
                continue;
            }
            let rows = table_rows(tree, table);
            let columns = match rows.first() {
                Some(&first) if header_row(tree, first) => row_cells(tree, first).len(),
                _ => 0,
            };
            let mut widths: HashMap<usize, usize> = HashMap::new();
            for &row in &rows[usize::from(columns != 0)..] {
                *widths.entry(record_width(tree, row, columns)).or_default() += 1;
            }
            if widths.iter().any(|(&width, &count)| width != 0 && count >= 2) {
                return Some(aside);
            }
        }
    }
    None
}
