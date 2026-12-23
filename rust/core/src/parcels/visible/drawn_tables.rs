//! `engine.extract.drawn_tables`, the part this parcel owns.
use crate::data::drawn_tables::{CELL_BLOCK, CELL_ROLES, DIV_TABLE_COMPLEX, GRID};
use crate::joint::drawn_tables::{header_row, is_row, is_table, own_hidden, row_cells, table_rows};
use crate::names::t;
use crate::patterns::drawn_tables::{CELL_BUTTON_1, CELL_BUTTON_2, CELL_BUTTON_3, CITATION_SUMMARY_1};
use crate::py::{chars, decimal, fold, squash, strip};
use crate::tree::{Change, Id, Tree, set};
use std::collections::HashSet;

pub fn filtered_checkbox_row(tree: &Tree, n: Id) -> bool {
    is_row(tree, n) && own_hidden(tree, n) && tree.walk(n).any(|c| tree.tag(c) == t::INPUT && tree.attr(c, "type") == Some("checkbox"))
}
/// The closure inside `cell_button`.
fn displayed(tree: &mut Tree, child: Id) -> Option<Id> {
    if let Some(b) = tree.rect(child)
        && b.w <= 2.0
        && b.h <= 2.0
        && tree.style(child, "position") == Some("absolute")
        && CELL_BUTTON_3.whole(strip(&tree.text_content(child))).is_some()
    {
        return None;
    }
    let kids: Vec<Id> = tree.kids(child).to_vec().into_iter().filter_map(|c| displayed(tree, c)).collect();
    Some(tree.with_kids(child, &kids))
}
pub fn cell_button(tree: &mut Tree, n: Id) -> Id {
    if CELL_BUTTON_1.starts(tree.at(n, "aria-label")).is_some() && CELL_BUTTON_2.whole(strip(&tree.text_content(n))).is_some() {
        return n;
    }
    let kids: Vec<Id> = tree.kids(n).to_vec().into_iter().filter_map(|c| displayed(tree, c)).collect();
    tree.replace(n, Change { tag: Some("span"), kids: Some(kids), ..Change::default() })
}
fn used_text(tree: &Tree, root: Id, parts: &[Id]) -> bool {
    let included: HashSet<Id> = parts.iter().copied().collect();
    let mut pending = vec![root];
    while let Some(n) = pending.pop() {
        if included.contains(&n) {
            continue;
        }
        if tree.tag(n) != t::COMMENT && !strip(tree.text(n)).is_empty() {
            return false;
        }
        pending.extend_from_slice(tree.kids(n));
    }
    true
}
pub fn normalize_grid(tree: &mut Tree, grid: Id) -> Id {
    if tree.tag(grid) == t::TABLE || !tree.attr(grid, "role").is_some_and(|r| GRID.contains(&r)) {
        return grid;
    }
    let rows = table_rows(tree, grid);
    if rows.is_empty() || !header_row(tree, rows[0]) || !used_text(tree, grid, &rows) {
        return grid;
    }
    let mut converted = vec![];
    for row in rows {
        let cells = row_cells(tree, row);
        if cells.is_empty() || !used_text(tree, row, &cells) {
            return grid;
        }
        let cells = cells.into_iter().map(|c| native_cell(tree, c)).collect();
        converted.push(tree.replace(row, Change { tag: Some("tr"), kids: Some(cells), ..Change::default() }));
    }
    tree.replace(grid, Change { tag: Some("table"), kids: Some(converted), ..Change::default() })
}
fn native_cell(tree: &mut Tree, cell: Id) -> Id {
    let mut attrs = tree.attr_pairs(cell);
    for name in ["colspan", "rowspan"] {
        if let Some(value) = tree.attr(cell, &format!("aria-{name}"))
            && !tree.has(cell, name)
        {
            set(&mut attrs, name, value);
        }
    }
    let role = tree.at(cell, "role");
    let tag = CELL_ROLES.iter().find(|r| r.0 == role).map_or_else(|| tree.name(cell).to_string(), |r| r.1.to_string());
    if tree.tag(cell) == t::A {
        attrs.retain(|a| a.0 != "href");
        return tree.replace(cell, Change { tag: Some(&tag), attrs: Some(attrs), kids: Some(vec![cell]), ..Change::default() });
    }
    tree.replace(cell, Change { tag: Some(&tag), attrs: Some(attrs), ..Change::default() })
}
pub fn empty_table(tree: &Tree, table: Id) -> bool {
    let rows = table_rows(tree, table);
    if rows.is_empty() || !header_row(tree, rows[0]) {
        return false;
    }
    let data: Vec<Id> = rows[1..].iter().copied().filter(|r| !header_row(tree, *r) && !row_cells(tree, *r).is_empty()).collect();
    let expected = tree.at(table, "aria-rowcount");
    let declared = !expected.is_empty() && expected.len() <= 8 && expected.bytes().all(|b| b.is_ascii_digit());
    let has_slot = !data.is_empty() || (declared && expected.parse::<usize>().is_ok_and(|n| n > rows.len()));
    has_slot
        && !data.iter().any(|row| {
            tree.walk(*row).any(|c| !strip(tree.text(c)).is_empty() || matches!(tree.tag(c), t::A | t::IMG | t::INPUT))
        })
}
fn filled(tree: &Tree, n: Id) -> Vec<Id> {
    tree.kids(n)
        .iter()
        .copied()
        .filter(|c| tree.tag(*c) != t::COMMENT && (tree.tag(*c) != t::TEXT || !strip(tree.text(*c)).is_empty()))
        .collect()
}
fn div_table_cells(tree: &Tree, row: Id, css_table: bool) -> Option<Vec<Id>> {
    let cells = filled(tree, row);
    if cells.is_empty() || cells.iter().any(|c| !CELL_BLOCK.has(tree.tag(*c))) {
        return None;
    }
    if css_table && !cells.iter().all(|c| tree.style(*c, "display") == Some("table-cell")) {
        return None;
    }
    for cell in &cells {
        if tree.walk(*cell).any(|n| DIV_TABLE_COMPLEX.has(tree.tag(n))) {
            return None;
        }
        if chars(&squash(&tree.text_content(*cell))) > 100 {
            return None;
        }
    }
    Some(cells)
}
fn css_table_rows(tree: &Tree, n: Id) -> Option<Vec<Id>> {
    if !matches!(tree.style(n, "display"), Some("table" | "inline-table")) {
        return None;
    }
    let mut rows = vec![];
    for &child in tree.kids(n) {
        if tree.tag(child) == t::COMMENT || (tree.tag(child) == t::TEXT && strip(tree.text(child)).is_empty()) {
            continue;
        }
        match tree.style(child, "display").unwrap_or("") {
            "table-row" => rows.push(child),
            "table-header-group" | "table-row-group" | "table-footer-group" => {
                let group = filled(tree, child);
                if group.is_empty() || !group.iter().all(|r| tree.style(*r, "display") == Some("table-row")) {
                    return None;
                }
                rows.extend(group);
            }
            _ => return None,
        }
    }
    (rows.len() >= 2).then_some(rows)
}
/// Anonymous cells only when layout shows distinct rows in stable columns.
fn aligned_columns(tree: &Tree, grid: &[Vec<Id>]) -> bool {
    let mut previous_bottom: Option<f64> = None;
    let mut first_columns: Vec<f64> = vec![];
    for row in grid {
        let boxes: Vec<_> = row.iter().filter_map(|c| tree.rect(*c)).filter(|b| b.w > 0.0 && b.h > 0.0).collect();
        if boxes.len() != row.len() {
            return false;
        }
        let top = boxes.iter().map(|b| b.y).fold(f64::NEG_INFINITY, |a, b| if b > a { b } else { a });
        let bottom = boxes.iter().map(|b| b.y + b.h).fold(f64::INFINITY, |a, b| if b < a { b } else { a });
        if bottom <= top || previous_bottom.is_some_and(|p| top < p - 4.0) {
            return false;
        }
        if boxes.windows(2).any(|p| p[0].x + p[0].w > p[1].x + 4.0) {
            return false;
        }
        let columns: Vec<f64> = boxes.iter().map(|b| b.x).collect();
        if !first_columns.is_empty() && first_columns.iter().zip(&columns).any(|(x, y)| (x - y).abs() > 32.0) {
            return false;
        }
        if first_columns.is_empty() {
            first_columns = columns;
        }
        previous_bottom = Some(bottom);
    }
    true
}
fn link_only(tree: &Tree, cell: Id) -> bool {
    let text = squash(&tree.text_content(cell));
    if text.is_empty() {
        return false;
    }
    let linked: usize = tree.walk(cell).filter(|a| tree.tag(*a) == t::A).map(|a| chars(&squash(&tree.text_content(a)))).sum();
    linked >= chars(&text)
}
fn as_table(tree: &mut Tree, n: Id, rows: &[Id], grid: &[Vec<Id>]) -> Id {
    let mut made = vec![];
    for (&row, cells) in rows.iter().zip(grid) {
        let cells = cells.iter().map(|&c| tree.replace(c, Change { tag: Some("td"), ..Change::default() })).collect();
        made.push(tree.replace(row, Change { tag: Some("tr"), kids: Some(cells), ..Change::default() }));
    }
    tree.replace(n, Change { tag: Some("table"), kids: Some(made), ..Change::default() })
}
fn same_width(grid: &[Vec<Id>]) -> bool {
    !grid.is_empty() && grid.iter().all(|r| r.len() == grid[0].len())
}
fn flex_div_table(tree: &Tree, n: Id) -> Option<(Vec<Id>, Vec<Vec<Id>>)> {
    let rows = filled(tree, n);
    if rows.len() < 2 || rows.iter().any(|r| tree.tag(*r) != tree.tag(rows[0])) || !matches!(tree.tag(rows[0]), t::DIV | t::LI) {
        return None;
    }
    let grid: Vec<Vec<Id>> = rows.iter().filter_map(|r| div_table_cells(tree, *r, false)).collect();
    if grid.len() != rows.len() || !same_width(&grid) {
        return None;
    }
    if !(3..=12).contains(&grid[0].len()) || !used_text(tree, n, &rows) || !aligned_columns(tree, &grid) {
        return None;
    }
    let all: Vec<Id> = grid.iter().flatten().copied().collect();
    if all.iter().filter(|c| link_only(tree, **c)).count() * 2 >= all.len() {
        return None;
    }
    let data: Vec<Id> = grid.iter().flat_map(|r| r[1..].iter().copied()).collect();
    let measured = data.iter().filter(|c| tree.text_content(**c).chars().any(decimal)).count();
    if data.is_empty() || measured * 4 < data.len() {
        return None;
    }
    Some((rows, grid))
}
/// Promote a `div`-built table to `<table>`.
pub fn normalize_div_table(tree: &mut Tree, n: Id) -> Id {
    if !matches!(tree.tag(n), t::DIV | t::SECTION | t::UL) || is_table(tree, n) {
        return n;
    }
    if let Some(rows) = css_table_rows(tree, n) {
        let grid: Vec<Vec<Id>> = rows.iter().filter_map(|r| div_table_cells(tree, *r, true)).collect();
        if grid.len() == rows.len() && same_width(&grid) && (2..=12).contains(&grid[0].len()) && used_text(tree, n, &rows) {
            return as_table(tree, n, &rows, &grid);
        }
    }
    if let Some((rows, grid)) = flex_div_table(tree, n) {
        return as_table(tree, n, &rows, &grid);
    }
    n
}
/// A compact, numeric citation summary can live in a navigation rail.
pub fn citation_summary(tree: &Tree, root: Id) -> Option<Id> {
    for table in tree.walk(root) {
        if tree.tag(table) != t::TABLE || !tree.boxed(table) {
            continue;
        }
        let rows = table_rows(tree, table);
        if !(3..=5).contains(&rows.len()) || !header_row(tree, rows[0]) {
            continue;
        }
        let mut metrics = HashSet::new();
        for &row in &rows[1..] {
            let values: Vec<String> = row_cells(tree, row).into_iter().map(|c| squash(&tree.text_content(c))).collect();
            if values.len() >= 2 && values[1..].iter().all(|v| CITATION_SUMMARY_1.whole(v).is_some()) {
                metrics.insert(fold(&values[0]));
            }
        }
        if ["citations", "h-index", "i10-index"].iter().all(|m| metrics.contains(*m)) {
            return Some(table);
        }
    }
    None
}
