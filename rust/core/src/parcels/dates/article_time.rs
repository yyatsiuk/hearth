//! `engine.extract.article_time`
use std::collections::HashSet;

use crate::data::article_time::INLINE_LABEL_TAGS;
use crate::fail::R;
use crate::patterns::article_time::{EVENT, LABEL, PUBLISHED, SCHEMA, UPDATED, WORDS_1};
use crate::py;
use crate::tree::{Id, Kind, Tree};
use crate::value::V;

pub fn call(t: &mut Tree, function: &str, a: &V) -> Option<R<V>> {
    let v = match function {
        "clock_label" => clock_label(t, a.get("clock").node(), a.get("parent").opt_node(), match a.get("index") {
            V::Int(i) => Some(*i as usize),
            _ => None,
        })
        .into(),
        "event_clock" => event_clock(t, a.get("clock").node(), a.get("parent").opt_node(), a.get("label").str()).into(),
        "label_kind" => label_kind(a.get("label").str()).into(),
        "split_clock_text" => split_clock_text(a.get("text").str()).into(),
        "clock_kind" => clock_kind(t, a.get("clock").node(), a.get("parent").node(), a.get("label").str()).into(),
        _ => return None,
    };
    Some(Ok(v))
}

pub fn inline_label(tree: &Tree, n: Id) -> bool {
    INLINE_LABEL_TAGS.names.contains(&tree.name(n))
}

/// Take the visible inline label immediately before the clock, stopping at any heading/field.
pub fn clock_label(tree: &Tree, clock: Id, parent: Option<Id>, index: Option<usize>) -> String {
    let Some(parent) = parent else { return String::new() };
    let children = tree.kids(parent);
    let index = index.unwrap_or_else(|| children.iter().position(|c| *c == clock).unwrap_or(0)).min(children.len());
    let mut start = index;
    while start > 0 && inline_label(tree, children[start - 1]) {
        start -= 1;
    }
    let mut parts: Vec<&str> = vec![];
    for child in &children[start..index] {
        let mut nodes = vec![*child];
        while let Some(node) = nodes.pop() {
            // `getattr(node, "rect", True)`: only a DOM node has a box to lack.
            if (tree.kind(node) == Kind::Dom && !tree.boxed(node)) || tree.has(node, "hidden") || tree.at(node, "aria-hidden") == "true" {
                continue;
            }
            if !inline_label(tree, node) {
                parts.clear();
                continue;
            }
            let text = py::strip(tree.text(node));
            if !text.is_empty() {
                parts.push(text);
            }
            nodes.extend(tree.kids(node).iter().rev());
        }
    }
    parts.join(" ")
}

fn words(tree: &Tree, n: Id, keys: &[&str]) -> String {
    let names = keys.iter().map(|k| tree.at(n, k)).collect::<Vec<_>>().join(" ");
    WORDS_1.put(&names.replace('_', " "), " ").into_owned()
}

pub fn event_clock(tree: &Tree, clock: Id, parent: Option<Id>, label: &str) -> bool {
    // Explicit event fields can also carry a generic template's publication class or microdata.
    let context = match parent {
        Some(p) if matches!(tree.name(p), "p" | "span" | "div") => words(tree, p, &["class", "id"]),
        _ => String::new(),
    };
    let names = words(tree, clock, &["class", "id", "itemprop", "property", "aria-label"]);
    EVENT.is(&names) || EVENT.is(&context) || EVENT.is(label)
}

pub fn label_kind(label: &str) -> &'static str {
    match LABEL.whole(py::strip(label)) {
        None => "",
        Some(m) if m.name("rev").is_some_and(|r| !r.is_empty()) => "updated",
        Some(_) => "published",
    }
}

pub fn split_clock_text(text: &str) -> (&str, &str) {
    if let Some(m) = LABEL.starts(text) {
        let rest = &text[m.end()..];
        if rest.chars().next().is_some_and(|c| py::space(c) || m.all().ends_with(':')) {
            return (py::strip(m.all()), py::lstrip(rest));
        }
    }
    ("", text)
}

pub fn clock_kind(tree: &Tree, clock: Id, parent: Id, label: &str) -> &'static str {
    let stated = |n: Id| format!("{} {}", tree.at(n, "itemprop"), tree.at(n, "property"));
    let mut joined = stated(clock);
    if py::split(&joined).next().is_none() && matches!(tree.name(parent), "span" | "p" | "div") {
        joined = stated(parent);
    }
    let properties: Vec<&str> = py::split(&joined).collect();
    if !properties.is_empty() {
        let kinds: HashSet<&str> = properties.iter().filter_map(|p| SCHEMA.whole(p)).map(|m| m.at(1)).collect();
        if kinds.len() != 1 {
            return "";
        }
        return if kinds.contains("datePublished") { "published" } else { "updated" };
    }
    let kind = label_kind(label);
    if !kind.is_empty() {
        return kind;
    }
    let names = words(tree, clock, &["class", "id"]);
    let (published, updated) = (PUBLISHED.is(&names), UPDATED.is(&names));
    match (published, updated) {
        (true, false) => "published",
        (false, true) => "updated",
        _ => "",
    }
}
