//! `engine.extract.widget_chrome`
use crate::data::widget_chrome::{FIELDS, TEXT_INPUTS};
use crate::fail::{Fail, R};
use crate::joint::article_body::is_article_body;
use crate::joint::drawn_tables::{row_cells, table_rows};
use crate::names::{heading, t};
use crate::patterns::widget_chrome::{ORPHAN_CONTROL_LABEL_1, POLICY};
use crate::py::{fold, lower, strip};
use crate::tree::{Id, Tree};
use crate::url::{clean_url, urlsplit};
use std::collections::HashMap;

fn discarded_field(tree: &Tree, n: Id) -> bool {
    let typed = || tree.input(n).is_some_and(|v| !v.is_empty());
    match tree.tag(n) {
        t::SELECT => !tree.at(n, "aria-controls").is_empty(),
        t::TEXTAREA => !(typed() || !strip(&tree.text_content(n)).is_empty()),
        t::INPUT => {
            TEXT_INPUTS.contains(&lower(tree.attr(n, "type").unwrap_or("text")).as_ref())
                && !(typed() || !tree.at(n, "value").is_empty())
        }
        _ => false,
    }
}
/// A lone label would survive when its only neighbour, the widget, is omitted.
pub fn orphan_control_label(tree: &Tree, parent: Id) -> Option<Id> {
    let kids = tree.kids(parent);
    if kids.len() < 2 || !kids.iter().any(|c| FIELDS.has(tree.tag(*c))) {
        return None;
    }
    let parts: Vec<Id> = kids.iter().copied().filter(|c| tree.tag(*c) != t::TEXT || !strip(tree.text(*c)).is_empty()).collect();
    if parts.len() != 2 {
        return None;
    }
    let (field, label) = if FIELDS.has(tree.tag(parts[0])) { (parts[0], parts[1]) } else { (parts[1], parts[0]) };
    if !discarded_field(tree, field) {
        return None;
    }
    if tree.tag(label) == t::LABEL {
        let linked = !tree.at(field, "id").is_empty() && tree.attr(label, "for") == tree.attr(field, "id");
        if linked && tree.walk(label).all(|n| matches!(tree.tag(n), t::LABEL | t::TEXT | t::SPAN)) {
            return Some(label);
        }
    }
    if tree.tag(parent) == t::LABEL && tree.walk(label).all(|n| matches!(tree.tag(n), t::TEXT | t::SPAN)) {
        return Some(label);
    }
    // Old forms put the search prompt in an anonymous text node.
    let search = tree.attr(field, "type") == Some("search") || matches!(tree.attr(field, "name"), Some("q" | "query" | "search"));
    let prompt = tree.tag(parent) == t::FORM && search && ORPHAN_CONTROL_LABEL_1.whole(tree.text(label)).is_some();
    (tree.tag(label) == t::TEXT && prompt).then_some(label)
}
/// The host and port of an address; Python raises where this cannot split it.
fn netloc(address: &str) -> R<String> {
    urlsplit(address)?.map(|p| p.netloc).ok_or(Fail::Python("an address Python refuses"))
}
fn policy_links(tree: &Tree, n: Id, base: &str) -> R<bool> {
    if !matches!(tree.tag(n), t::SPAN | t::DIV | t::CENTER | t::TD | t::P) || tree.kids(n).len() < 5 {
        return Ok(false);
    }
    let parts: Vec<Id> = tree.kids(n).iter().copied().filter(|c| tree.tag(*c) != t::TEXT || !strip(tree.text(*c)).is_empty()).collect();
    if parts.len() < 5 || parts.len() % 2 == 0 {
        return Ok(false);
    }
    let links: Vec<Id> = parts.iter().copied().step_by(2).collect();
    if !links.iter().all(|c| tree.tag(*c) == t::A && !tree.at(*c, "href").is_empty())
        || !parts.iter().skip(1).step_by(2).all(|c| tree.tag(*c) == t::TEXT && matches!(strip(tree.text(*c)), "|" | "\u{b7}" | "\u{2022}"))
    {
        return Ok(false);
    }
    let mut policy: Vec<(String, Id)> = vec![];
    for &a in &links {
        let text = tree.text_content(a);
        let name = fold(strip(&text));
        if POLICY.whole(&name).is_none() {
            continue;
        }
        match policy.iter_mut().find(|p| p.0 == name) {
            Some(p) => p.1 = a,
            None => policy.push((name, a)),
        }
    }
    if policy.len() < 2 || policy.len() * 2 < links.len() {
        return Ok(false);
    }
    for (_, a) in policy {
        let address = clean_url(tree.at(a, "href"), base)?.unwrap_or_default();
        if netloc(&address)? == netloc(base)? {
            return Ok(true);
        }
    }
    Ok(false)
}
fn content_boundary(tree: &Tree, n: Id) -> bool {
    if tree.tag(n) == t::MAIN || tree.attr(n, "role") == Some("main") {
        return true;
    }
    if tree.tag(n) == t::TABLE {
        // Follow a single-cell layout table, never a data table's last cell or notes.
        if tree.kids(n).iter().any(|c| matches!(tree.tag(*c), t::CAPTION | t::THEAD | t::TFOOT)) {
            return true;
        }
        return table_rows(tree, n).into_iter().any(|row| row_cells(tree, row).len() > 1);
    }
    matches!(tree.tag(n), t::ARTICLE | t::UL | t::OL | t::FIGURE | t::DETAILS | t::BLOCKQUOTE | t::PRE | t::TH) || is_article_body(tree, n)
}
/// The last readable branch below `n`, the deepest node first.
fn last_branch(tree: &Tree, n: Id) -> Vec<Id> {
    if tree.frame_url(n).is_some_and(|u| !u.is_empty()) || tree.tag(n) == t::IMG {
        return vec![n];
    }
    for &child in tree.kids(n).iter().rev() {
        let mut path = last_branch(tree, child);
        if !path.is_empty() {
            path.push(n);
            return path;
        }
    }
    if strip(tree.text(n)).is_empty() { vec![] } else { vec![n] }
}
pub fn trailing_policy_row(tree: &Tree, nodes: &[Id], ends: &HashMap<Id, Id>, base: &str) -> R<Option<Id>> {
    let Some(&first) = nodes.first() else { return Ok(None) };
    let path = last_branch(tree, first);
    let mut row = None;
    for &node in &path {
        if policy_links(tree, node, base)? {
            row = Some(node);
            break;
        }
    }
    let Some(row) = row else { return Ok(None) };
    if tree.frame_url(path[0]).is_some_and(|u| !u.is_empty()) || path.iter().any(|n| content_boundary(tree, *n)) {
        return Ok(None);
    }
    // A policy directory may be the page itself: require a body of its own.
    let (mut has_body, mut heading_end, mut last_text) = (false, 0i64, -1i64);
    for (i, &prior) in nodes.iter().enumerate() {
        if prior == row {
            break;
        }
        if heading(tree.tag(prior)) {
            heading_end = i64::from(ends[&prior].0);
        }
        if !strip(tree.text(prior)).is_empty() {
            last_text = i as i64;
        }
        if !has_body
            && matches!(tree.tag(prior), t::P | t::LI | t::TD | t::DD)
            && ends[&prior].0 < ends[&row].0
            && !strip(&tree.text_content(prior)).is_empty()
        {
            has_body = true;
        }
    }
    Ok((has_body && last_text >= heading_end).then_some(row))
}
