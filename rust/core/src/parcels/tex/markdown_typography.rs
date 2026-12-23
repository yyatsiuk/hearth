//! `engine.extract.markdown_typography`
use crate::data::inline_text::BLOCK_TAGS;
use crate::data::markdown_typography::{ABBREVIATIONS, MATH_FUNCTIONS, TRADEMARKS};
use crate::joint::content::readable_text;
use crate::joint::markdown_math::{is_equation_table, is_math_node};
use crate::joint::text_ordinals::plain_ordinal;
use crate::patterns::markdown_typography::{CAPITAL, CENTS, FORMULA_BASE, FORMULA_TAIL, OPERATOR, PRICE, SMALL_PRINT_1, WORD_END};
use crate::py::{alpha, chars, every, lower, lstrip, partition, split, tail, units};
use crate::tree::{Id, Tree};
use crate::value::V;
use std::collections::HashMap;

pub(super) fn call(t: &mut Tree, name: &str, a: &V) -> Option<V> {
    Some(match name {
        "_small_print" => small_print(a.get("text").str()).into(),
        "_replacement" => replacement(t, a.get("node").node(), a.get("before").str(), a.get("lang").str()).into(),
        "typography_marks" => {
            // Python's keys are `id(node)`, in the order they were put in: that of the walk.
            let marks = typography_marks(t, a.get("root").node(), a.get("language").str());
            let root = a.get("root").node();
                V::Map(t.walk(root).filter_map(|n| marks.get(&n).map(|m| (V::Node(n), m.as_str().into()))).collect())
        }
        _ => return None,
    })
}

fn small_print(text: &str) -> bool {
    if units(text) <= 2 {
        return false;
    }
    let terms = OPERATOR.split(text);
    if terms.len() == 1 {
        return true;
    }
    terms.into_iter().flatten().any(|term| {
        let words = SMALL_PRINT_1.all(term);
        words.len() >= 2 && !MATH_FUNCTIONS.contains(&words[0]) && words.iter().any(|w| every(w, alpha) && chars(w) > 1)
    })
}
/// Empty unwraps the children. A decimal point prefixes them. A sign replaces its letters.
fn replacement(tree: &Tree, node: Id, before: &str, lang: &str) -> Option<String> {
    if small_print(&readable_text(tree, node)) {
        return Some(String::new());
    }
    let label = tree.text_content(node);
    if let Some(&(_, sign)) = TRADEMARKS.iter().find(|p| p.0 == label) {
        let bare = tree.kids(node).iter().all(|c| tree.name(*c) == "#text");
        return Some(if bare { sign.into() } else { String::new() });
    }
    if tree.name(node) != "sup" {
        return None;
    }
    if let Some(formula) = FORMULA_BASE.search(before)
        && (chars(&label) == 1 || formula.all().starts_with('='))
    {
        return None;
    }
    if CENTS.whole(&label).is_some() && PRICE.is(before) {
        return Some(if label.starts_with(['.', ',']) { String::new() } else { ".".into() });
    }
    let abbreviation = CAPITAL.search(before).is_some_and(|m| ABBREVIATIONS.contains(&format!("{}{label}", m.at(1)).as_str()));
    let note = !label.is_empty() && label.chars().all(|c| "*†‡§".contains(c)) && WORD_END.is(before);
    (abbreviation || note || plain_ordinal(before, &label, lang)).then(String::new)
}

struct Reading {
    marks: HashMap<Id, String>,
    before: String,
    ambiguous: Option<Id>,
    root: Id,
}

fn classed(tree: &Tree, n: Id, names: [&str; 2]) -> bool {
    split(tree.at(n, "class")).any(|c| names.contains(&c))
}

fn visit(tree: &Tree, state: &mut Reading, node: Id, lang: &str) {
    let name = tree.name(node);
    if is_math_node(tree, node)
        || is_equation_table(tree, node)
        || matches!(name, "msup" | "msub" | "msubsup" | "var" | "code" | "pre")
        || classed(tree, node, ["math", "ltx_Math"])
    {
        state.before.clear();
        state.ambiguous = None;
        return;
    }
    if name == "#text" {
        if let Some(ambiguous) = state.ambiguous {
            let right = lstrip(tree.text(node));
            if !right.is_empty() {
                if FORMULA_TAIL.starts(right).is_some() {
                    state.marks.remove(&ambiguous);
                }
                state.ambiguous = None;
            }
        }
        state.before.push_str(tail(tree.text(node), 120));
        let cut = state.before.len() - tail(&state.before, 120).len();
        state.before.drain(..cut);
        return;
    }
    let boundary = BLOCK_TAGS.has(tree.tag(node)) || name == "br";
    if boundary && node != state.root {
        state.before.clear();
        state.ambiguous = None;
    }
    let held;
    let mut lang = lang;
    if let Some(value) = tree.attr(node, "lang") {
        held = lower(value).into_owned();
        lang = partition(&held, "-").0;
    }
    let script = matches!(name, "sup" | "sub");
    if script {
        state.ambiguous = None;
        if classed(tree, node, ["ltx_sup", "ltx_sub"]) {
            state.before.clear();
            return;
        }
        if let Some(found) = replacement(tree, node, &state.before, lang) {
            state.marks.insert(node, found);
        }
    }
    for &child in tree.kids(node) {
        visit(tree, state, child, lang);
    }
    if boundary {
        state.before.clear();
        state.ambiguous = None;
    } else if script {
        state.before.clear();
        if !state.marks.contains_key(&node) {
            state.before.push(')');
        }
        if name == "sup" && state.marks.get(&node).is_some_and(String::is_empty) {
            let label = tree.text_content(node);
            if chars(&label) == 1 && every(&label, alpha) {
                state.ambiguous = Some(node);
            }
        }
    }
}

/// Read left context across inline wrappers but never across blocks or math objects.
pub fn typography_marks(tree: &Tree, root: Id, language: &str) -> HashMap<Id, String> {
    let language = lower(language).replace('_', "-");
    let mut state = Reading { marks: HashMap::new(), before: String::new(), ambiguous: None, root };
    visit(tree, &mut state, root, partition(&language, "-").0);
    state.marks
}
