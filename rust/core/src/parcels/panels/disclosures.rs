//! `engine.extract.product.disclosures`
use super::{DEEPEST, Parents, TOO_DEEP};
use crate::fail::R;
use crate::joint::selection_controls::hidden;
use crate::patterns::content::HIDDEN_STYLE;
use crate::py::strip;
use crate::tree::{Id, Tree};

fn heading(tree: &Tree, n: Id) -> bool {
    matches!(tree.name(n), "h2" | "h3" | "h4" | "h5" | "h6")
}

pub fn elements(tree: &Tree, node: Id) -> Vec<Id> {
    tree.kids(node).iter().copied().filter(|c| tree.name(*c) != "#comment" && (tree.name(*c) != "#text" || !strip(tree.text(*c)).is_empty())).collect()
}

pub fn independently_hidden(tree: &Tree, node: Id) -> bool {
    hidden(tree, node) || HIDDEN_STYLE.is(tree.at(node, "style"))
}

pub fn cell_content(tree: &mut Tree, node: Id, depth: usize) -> R<Id> {
    if depth > DEEPEST {
        return Err(TOO_DEEP);
    }
    let mut kids = vec![];
    for child in tree.kids(node).to_vec() {
        if !independently_hidden(tree, child) {
            kids.push(cell_content(tree, child, depth + 1)?);
        }
    }
    Ok(tree.with_kids(node, &kids))
}

/// A visible section heading followed only by a collapsed, populated data table.
pub fn collapsed_product_table(tree: &mut Tree, node: Id) -> R<Option<(Id, Id)>> {
    if !matches!(tree.name(node), "section" | "div") || tree.kids(node).len() < 2 {
        return Ok(None);
    }
    let parts = elements(tree, node);
    if parts.len() != 2 || !heading(tree, parts[0]) || !tree.boxed(parts[0]) {
        return Ok(None);
    }
    let slot = parts[1];
    if tree.boxed(slot) || !matches!(tree.name(slot), "div" | "table") {
        return Ok(None);
    }
    let mut table = slot;
    while tree.name(table) == "div" {
        let children = elements(tree, table);
        if children.len() != 1 {
            break;
        }
        table = children[0];
        if independently_hidden(tree, table) {
            break;
        }
    }
    if tree.name(table) != "table" || (table != slot && independently_hidden(tree, table)) {
        return Ok(None);
    }
    const ALLOWED: &[&str] = &["table", "tbody", "thead", "tfoot", "tr", "td", "th", "span", "b", "strong", "#text"];
    let table = cell_content(tree, table, 0)?;
    if tree.walk(table).any(|n| !ALLOWED.contains(&tree.name(n))) {
        return Ok(None);
    }
    let rows: Vec<Vec<Id>> = tree.walk(table).filter(|n| tree.name(*n) == "tr").map(|n| elements(tree, n)).collect();
    if rows.len() < 2
        || rows[0].len() < 2
        || rows.iter().any(|row| {
            row.len() != rows[0].len()
                || !row.iter().all(|c| matches!(tree.name(*c), "td" | "th") && !strip(&tree.text_content(*c)).is_empty())
        })
    {
        return Ok(None);
    }
    Ok(Some((slot, table)))
}

pub fn has_value(tree: &Tree, node: Id, depth: usize) -> R<bool> {
    if depth > DEEPEST {
        return Err(TOO_DEEP);
    }
    if heading(tree, node) || matches!(tree.name(node), "a" | "button" | "input" | "select" | "nav") || hidden(tree, node) {
        return Ok(false);
    }
    if tree.boxed(node) && !strip(tree.text(node)).is_empty() {
        return Ok(true);
    }
    for &c in tree.kids(node) {
        if has_value(tree, c, depth + 1)? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Some tab lists scroll to visible named sections without mounting their ARIA panels.
pub fn visible_tab_section(tree: &Tree, tab: Id, target: &str, parents: &Parents) -> R<bool> {
    if tree.attr(tab, "role") != Some("tab") {
        return Ok(false);
    }
    let Some(&group) = parents.get(&tab) else { return Ok(false) };
    if tree.attr(group, "role") != Some("tablist") {
        return Ok(false);
    }
    let mut group = group;
    let mut steps = 0;
    while let Some(&parent) = parents.get(&group) {
        let siblings = elements(tree, parent);
        let Some(index) = siblings.iter().position(|n| *n == group) else {
            return Err(crate::fail::Fail::Python("a tab list that is not among its parent's elements"));
        };
        for &section in &siblings[index + 1..] {
            if !tree.boxed(section) || !matches!(tree.name(section), "article" | "section" | "div") {
                continue;
            }
            let named = tree.attrs(section).any(|(name, value)| {
                matches!(name, "id" | "data-section" | "data-module-name")
                    && !value.is_empty()
                    && target.strip_suffix(value).is_some_and(|x| x.ends_with('-'))
            });
            if !named {
                continue;
            }
            if tree.walk(section).any(|n| heading(tree, n) && tree.boxed(n)) {
                return has_value(tree, section, 0);
            }
        }
        if siblings.len() != 1 {
            break;
        }
        group = parent;
        steps += 1;
        if steps > parents.len() {
            return Err(crate::fail::Fail::Python("parents that run in a circle"));
        }
    }
    Ok(false)
}
