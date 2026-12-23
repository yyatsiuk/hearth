//! `engine.extract.markdown_scripts`
use super::markdown_math::tex;
use crate::fail::R;
use super::markdown_typography::typography_marks;
use crate::data::markdown_scripts::{DIGIT_FORMS, DIGITS, NOTE_CLASSES, SCRIPT_TAGS, TOKEN_TAGS};
use crate::joint::markdown_math::{is_equation_table, is_math_node};
use crate::patterns::markdown_scripts::{ATOM, INDEX, LABEL_WORD, NOTE_ANCHOR, NOTE_CALL_1, NOTE_CALL_2, NOTE_DEFINITION, NOTE_LABEL_1, NOTE_SYMBOLS};
use crate::py::{decimal, every, fold, rstrip, split, strip};
use crate::tree::{Change, Id, Kind, Tree};
use crate::value::V;
use std::collections::{HashMap, HashSet};

pub(super) fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let node = || a.get("node").node();
    Some(Ok(match name {
        "_walk" => t.all(node()).into(),
        "_wrap" => wrap(t, &a.get("children").nodes(), a.get("left").str(), a.get("right").str(), a.get("html").bool()).into(),
        "note_context" => note_context(t, node()).into(),
        "_digits" => digits(t, node(), a.get("tag").str()).into(),
        "_reference_mark" => reference_mark(a.get("label").str()).into(),
        "_note_label" => note_label(t, node(), a.get("core").str(), a.get("note").bool()).into(),
        "_script" => {
            let note = a.get("note");
            script(t, a.get("tag").str(), node(), (!note.is_none()).then(|| note.bool())).into()
        }
        "_operand" => operand(t, node()).into(),
        "_mathml" => mathml(t, node()).into(),
        "_atom" => atom(t, a.get("source").str()).into(),
        "_note_call" => note_call(t, a.get("previous").node(), a.get("definition").str(), a.get("cell").str()).into(),
        "_typographic_text" => typographic_text(t, a.get("body").node(), a.get("replacement").str(), a.get("note").bool()).into(),
        "mark_scripts" => return Some(mark_scripts(t, a.get("root").node(), a.get("language").str()).map(V::from)),
        _ => return None,
    }))
}

fn text(tree: &mut Tree, kind: Kind, text: &str) -> Id {
    tree.text_node(kind, text, None)
}
fn span(tree: &mut Tree, kids: &[Id]) -> Id {
    tree.element(Kind::Inline, "span", kids)
}
fn wrap(tree: &mut Tree, children: &[Id], left: &str, right: &str, html: bool) -> Id {
    let marker = if html { Kind::Script } else { Kind::Inline };
    let mut kids = Vec::with_capacity(children.len() + 2);
    kids.push(text(tree, marker, left));
    kids.extend_from_slice(children);
    kids.push(text(tree, marker, right));
    span(tree, &kids)
}
fn shown(tree: &Tree, c: Id) -> bool {
    tree.name(c) != "#text" || !strip(tree.text(c)).is_empty()
}
pub fn note_context(tree: &Tree, node: Id) -> bool {
    let href = tree.at(node, "href");
    if tree.name(node) == "a" && !href.is_empty() {
        if NOTE_ANCHOR.is(href) {
            return true;
        }
        let mut label = node;
        while matches!(tree.name(label), "a" | "span" | "b" | "strong" | "i" | "em") {
            let mut kids = tree.kids(label).iter().copied().filter(|c| shown(tree, *c));
            match (kids.next(), kids.next()) {
                (Some(only), None) => label = only,
                _ => break,
            }
        }
        if tree.name(label) == "sup" && (href.contains('#') || reference_mark(strip(&tree.text_content(label)))) {
            return true;
        }
    }
    tree.name(node) == "dt-fn"
        || matches!(tree.attr(node, "role"), Some("doc-noteref" | "doc-biblioref"))
        || split(tree.at(node, "class")).any(|c| NOTE_CLASSES.contains(&c))
}
fn digits(tree: &mut Tree, node: Id, tag: &str) -> Id {
    if tree.name(node) == "#text" {
        let forms = DIGIT_FORMS.iter().find(|f| f.0 == tag).map_or(&[][..], |f| f.1);
        let changed: String = tree
            .text(node)
            .chars()
            .map(|c| forms.iter().find(|p| p.0 == i64::from(u32::from(c))).and_then(|p| char::from_u32(p.1 as u32)).unwrap_or(c))
            .collect();
        return tree.replace(node, Change { text: Some(changed), ..Change::default() });
    }
    let kids: Vec<Id> = tree.kids(node).to_vec().into_iter().map(|c| digits(tree, c, tag)).collect();
    tree.replace(node, Change { kids: Some(kids), ..Change::default() })
}
fn reference_mark(label: &str) -> bool {
    (!label.is_empty() && every(label, decimal)) || NOTE_SYMBOLS.whole(label).is_some()
}
fn note_label(tree: &mut Tree, node: Id, core: &str, note: bool) -> Option<Id> {
    if (core.starts_with('[') && core.ends_with(']')) || matches!(core, "®" | "™" | "$" | ",") {
        return Some(node);
    }
    let linked = |n: Id| {
        let href = tree.at(n, "href");
        tree.name(n) == "a" && !href.is_empty() && (href.contains('#') || (reference_mark(core) && strip(&tree.text_content(n)) == core))
    };
    if note || tree.walk(node).any(linked) {
        if NOTE_SYMBOLS.whole(core).is_some() {
            return Some(node);
        }
        let children = tree.kids(node).to_vec();
        if core.ends_with(',') && children.len() == 1 && tree.name(children[0]) == "#text" {
            let all = tree.text(children[0]);
            let all = rstrip(all);
            let label = all.strip_suffix(',').unwrap_or(all).to_string();
            let label = text(tree, Kind::Inline, &label);
            let wrapped = wrap(tree, &[label], "[", "]", false);
            let comma = text(tree, Kind::Inline, ",");
            return Some(span(tree, &[wrapped, comma]));
        }
        if NOTE_LABEL_1.whole(core).is_some() {
            return Some(wrap(tree, &children, "[", "]", false));
        }
        return Some(node);
    }
    None
}
fn plain_tokens(tree: &Tree, node: Id) -> bool {
    tree.walk(node).all(|n| TOKEN_TAGS.has(tree.tag(n)) && tree.kind(n) != Kind::Script)
}
fn script(tree: &mut Tree, tag: &str, node: Id, note: Option<bool>) -> Id {
    let raw = tree.text_content(node);
    let core = strip(&raw);
    if core.is_empty() {
        return node;
    }
    if tag == "sup"
        && let Some(note) = note
        && let Some(label) = note_label(tree, node, core, note)
    {
        return label;
    }
    if core.chars().all(|c| DIGITS.contains(c)) && !tree.walk(node).any(|n| tree.name(n) == "a") {
        return digits(tree, node, tag);
    }
    let children = if plain_tokens(tree, node) { vec![text(tree, Kind::Inline, &raw)] } else { tree.kids(node).to_vec() };
    wrap(tree, &children, &format!("<{tag}>"), &format!("</{tag}>"), true)
}
/// The operand and whether it needs parentheses when used as a base.
fn operand(tree: &mut Tree, node: Id) -> (Id, bool) {
    let mut args: Vec<Id> = tree.kids(node).iter().copied().filter(|c| shown(tree, *c)).collect();
    if matches!(tree.name(node), "mstyle" | "mrow" | "semantics" | "mpadded") {
        args.retain(|c| !matches!(tree.name(*c), "annotation" | "annotation-xml"));
        if args.len() == 1 {
            return operand(tree, args[0]);
        }
        let content: Vec<Id> = args.into_iter().map(|a| operand(tree, a).0).collect();
        let result = span(tree, &content);
        if plain_tokens(tree, result) {
            let plain = tree.text_content(result);
            return (text(tree, Kind::Inline, &plain), true);
        }
        return (result, true);
    }
    if tree.name(node) == "mfrac" && args.len() == 2 {
        let numerator = operand(tree, args[0]).0;
        let denominator = operand(tree, args[1]).0;
        let top = wrap(tree, &[numerator], "(", ")", false);
        let bar = text(tree, Kind::Inline, "/");
        let bottom = wrap(tree, &[denominator], "(", ")", false);
        return (span(tree, &[top, bar, bottom]), true);
    }
    if tree.name(node) == "msqrt" {
        let inner: Vec<Id> = args.into_iter().map(|a| operand(tree, a).0).collect();
        return (wrap(tree, &inner, "√(", ")", false), false);
    }
    (node, SCRIPT_TAGS.has(tree.tag(node)))
}
fn mathml(tree: &mut Tree, node: Id) -> Id {
    let args: Vec<Id> = tree.kids(node).iter().copied().filter(|c| shown(tree, *c)).collect();
    if args.is_empty() {
        return node;
    }
    let (mut base, group) = operand(tree, args[0]);
    if group {
        base = wrap(tree, &[base], "(", ")", false);
    }
    // `node.tag[1:]`: msup and msub give "sup" and "sub".
    let tags: Vec<String> = match tree.name(node) {
        "msubsup" => vec!["sub".into(), "sup".into()],
        name => vec![crate::py::from(name, 1).to_string()],
    };
    let mut kids = vec![base];
    for (i, arg) in args[1..].iter().enumerate() {
        let inner = operand(tree, *arg).0;
        let body = span(tree, &[inner]);
        kids.push(script(tree, &tags[i.min(tags.len() - 1)], body, None));
    }
    tree.replace(node, Change { kids: Some(kids), ..Change::default() })
}
/// A complete, simple TeX atom can use the prose convention; other TeX stays intact.
fn atom(tree: &mut Tree, source: &str) -> Option<Id> {
    let found = ATOM.whole(strip(source))?;
    let mut parts = vec![text(tree, Kind::Inline, found.at(1))];
    for index in INDEX.each(found.at(2)) {
        let held = index.get(2).filter(|s| !s.is_empty()).unwrap_or_else(|| index.at(3));
        let held = text(tree, Kind::Inline, held);
        let body = span(tree, &[held]);
        parts.push(script(tree, if index.at(1) == "^" { "sup" } else { "sub" }, body, None));
    }
    Some(span(tree, &parts))
}
fn note_call(tree: &Tree, previous: Id, definition: &str, cell: &str) -> bool {
    let label = tree.text_content(previous);
    let label = strip(&label);
    if cell.is_empty() {
        return NOTE_CALL_2.is(label);
    }
    if cell == "th" && NOTE_CALL_1.whole(label).is_some() {
        return true;
    }
    let folded = fold(definition);
    let words: HashSet<&str> = split(&folded).collect();
    LABEL_WORD.all(label).iter().any(|w| words.contains(fold(w).as_str()))
}
fn typographic_text(tree: &mut Tree, body: Id, replacement: &str, note: bool) -> Id {
    if replacement == "." {
        let plain = tree.text_content(body);
        if let Some(reference) = note_label(tree, body, strip(&plain), note) {
            return reference;
        }
        let mut kids = vec![text(tree, Kind::Inline, ".")];
        kids.extend_from_slice(tree.kids(body));
        return span(tree, &kids);
    }
    if replacement.is_empty() { body } else { text(tree, Kind::Inline, replacement) }
}

struct Marking {
    typography: HashMap<Id, String>,
    definitions: HashMap<String, String>,
}

fn visit(tree: &mut Tree, held: &Marking, mut node: Id, mut note: bool, mut cell: &'static str, mut display: bool) -> R<Id> {
    if is_math_node(tree, node)
        && let Some(source) = tex(tree, node)?
    {
        let block = display || matches!(tree.attr(node, "display"), Some("block" | "true"));
        return Ok(if block { node } else { atom(tree, &source).unwrap_or(node) });
    }
    if tree.kids(node).is_empty() {
        return Ok(node);
    }
    note = note || note_context(tree, node);
    cell = match tree.name(node) {
        "td" => "td",
        "th" => "th",
        _ => cell,
    };
    display = display || is_equation_table(tree, node);
    let style = held.typography.get(&node);
    let before = tree.kids(node).to_vec();
    let mut children: Vec<Id> = Vec::with_capacity(before.len());
    for &child in &before {
        let mut call = false;
        if tree.name(child) == "sup"
            && let Some(&previous) = children.last()
            && let Some(definition) = held.definitions.get(strip(&tree.text_content(child)))
        {
            call = !definition.is_empty() && note_call(tree, previous, definition, cell);
        }
        children.push(visit(tree, held, child, note || call, cell, display)?);
    }
    if children != before {
        if tree.name(node) == "semantics" {
            children.retain(|c| !matches!(tree.name(*c), "annotation" | "annotation-xml"));
        }
        node = tree.replace(node, Change { kids: Some(children), ..Change::default() });
    }
    if matches!(tree.name(node), "sub" | "sup") {
        let kids = tree.kids(node).to_vec();
        let body = span(tree, &kids);
        if let Some(style) = style {
            return Ok(typographic_text(tree, body, style, note));
        }
        let plain = tree.text_content(body);
        if NOTE_DEFINITION.starts(strip(&plain)).is_some_and(|m| held.definitions.contains_key(m.at(1))) {
            return Ok(body);
        }
        let tag = tree.name(node).to_string();
        let made = script(tree, &tag, body, Some(note));
        return Ok(tree.replace(made, Change { tag: Some(&tag), ..Change::default() }));
    }
    Ok(if SCRIPT_TAGS.has(tree.tag(node)) { mathml(tree, node) } else { node })
}

/// `markdown_scripts.mark_scripts`
pub fn mark_scripts(tree: &mut Tree, root: Id, language: &str) -> R<Id> {
    let scripts: Vec<Id> = tree.walk(root).filter(|n| SCRIPT_TAGS.has(tree.tag(*n)) || is_math_node(tree, *n)).collect();
    if scripts.is_empty() {
        return Ok(root);
    }
    let typography = typography_marks(tree, root, language);
    let plain: Vec<(bool, bool, String)> = scripts
        .iter()
        .map(|n| (tree.name(*n) == "sup", tree.name(*n) == "sub", tree.text_content(*n)))
        .collect();
    let numbers: HashSet<&str> = plain.iter().filter(|p| p.0).map(|p| strip(&p.2)).collect();
    let mut definitions = HashMap::new();
    for p in plain.iter().filter(|p| p.0 || p.1) {
        if let Some(m) = NOTE_DEFINITION.starts(strip(&p.2))
            && numbers.contains(m.at(1))
        {
            definitions.insert(m.at(1).to_string(), p.2.clone());
        }
    }
    visit(tree, &Marking { typography, definitions }, root, false, "", false)
}
