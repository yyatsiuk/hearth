//! `engine.extract.code.fields`
use super::{any_of, class_tokens, new_pre};
use crate::data::code_fields::{CODE_EDITOR_CLASSES, CODE_FIELD_WORDS, FORM_WORDS, RICH_TEXT_TAGS, STUB_TEXTS};
use crate::joint::code_fields::language_from_attrs;
use crate::names::t;
use crate::patterns::code_fields::{CAMEL_CASE, WORDS_1};
use crate::py::{lower, strip};
use crate::tree::{Id, Kind, Tree, set};

/// Whether one of the words of `value` is in `set`.
fn words(value: &str, set: &[&str]) -> bool {
    let spaced = CAMEL_CASE.put(value, " ");
    WORDS_1.split(&spaced).into_iter().flatten().any(|part| !part.is_empty() && set.contains(&&*lower(part)))
}
fn joined_attrs(tree: &Tree, n: Id) -> String {
    ["class", "id", "aria-label"].map(|k| tree.at(n, k)).join(" ")
}
fn has_form_signal(tree: &Tree, n: Id) -> bool {
    tree.has(n, "placeholder") || tree.has(n, "required") || ["name", "id", "aria-label", "class"].iter().any(|a| words(tree.at(n, a), FORM_WORDS))
}
pub fn is_ordinary_form(tree: &Tree, n: Id) -> bool {
    if tree.tag(n) != t::FORM {
        return false;
    }
    if words(&[tree.at(n, "class"), tree.at(n, "id")].join(" "), FORM_WORDS) {
        return true;
    }
    if !tree.at(n, "action").is_empty() {
        return true;
    }
    tree.walk(n).any(|c| {
        let kind = || lower(tree.at(c, "type"));
        (tree.tag(c) == t::INPUT && matches!(&*kind(), "submit" | "search")) || (tree.tag(c) == t::BUTTON && kind() == "submit")
    })
}
pub fn textarea_text(tree: &Tree, n: Id) -> String {
    tree.input(n).map_or_else(|| tree.text_content(n), str::to_string)
}
pub fn is_code_textarea(tree: &Tree, n: Id, in_form: bool, in_code: bool) -> bool {
    if tree.tag(n) != t::TEXTAREA || in_code {
        return false;
    }
    let text = textarea_text(tree, n);
    let stripped = strip(&text);
    if stripped.is_empty() || STUB_TEXTS.contains(&&*lower(stripped)) || has_form_signal(tree, n) {
        return false;
    }
    let code_markers = !language_from_attrs(tree, n).is_empty() || words(&joined_attrs(tree, n), CODE_FIELD_WORDS);
    if in_form && !code_markers {
        return false;
    }
    if code_markers || (tree.has(n, "readonly") && stripped.contains('\n')) {
        return true;
    }
    lower(tree.at(n, "spellcheck")) == "false" && (matches!(tree.style(n, "white-space"), Some("pre" | "pre-wrap")) || stripped.contains('\n'))
}
pub fn promote_textarea(tree: &mut Tree, n: Id) -> Id {
    let mut attrs = tree.attr_pairs(n);
    let lang = language_from_attrs(tree, n);
    if !lang.is_empty() {
        set(&mut attrs, "data-code-lang", &lang);
    }
    let text = textarea_text(tree, n);
    let rect = tree.rect(n);
    let child = tree.text_node(Kind::Dom, &text, rect);
    new_pre(tree, &attrs, n, &[child])
}
fn is_contenteditable(tree: &Tree, n: Id) -> bool {
    tree.attr(n, "contenteditable").is_some_and(|v| matches!(&*lower(strip(v)), "" | "true" | "plaintext-only"))
}
pub fn is_code_contenteditable(tree: &Tree, n: Id, in_form: bool, in_code: bool) -> bool {
    if !is_contenteditable(tree, n) || in_code || strip(&tree.text_content(n)).is_empty() {
        return false;
    }
    if has_form_signal(tree, n) || tree.walk(n).any(|child| child != n && RICH_TEXT_TAGS.has(tree.tag(child))) {
        return false;
    }
    if any_of(&class_tokens(tree, n), CODE_EDITOR_CLASSES) || !language_from_attrs(tree, n).is_empty() {
        return true;
    }
    if in_form {
        return false;
    }
    let code_hint = words(&joined_attrs(tree, n), CODE_FIELD_WORDS);
    lower(tree.at(n, "spellcheck")) == "false" && (code_hint || matches!(tree.style(n, "white-space"), Some("pre" | "pre-wrap")))
}
pub fn is_form_contenteditable(tree: &Tree, n: Id, in_form: bool) -> bool {
    if !is_contenteditable(tree, n) {
        return false;
    }
    has_form_signal(tree, n) || (in_form && lower(tree.at(n, "role")) == "textbox")
}
