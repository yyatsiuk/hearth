//! Parcel `code`: code blocks, their lines and languages.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. The functions other
//! parcels call are at the top, with the `R` of the joint signature. `language_from_attrs` is in `joint`.
use crate::fail::R;
use crate::tree::{Id, Tree};
use crate::value::V;

#[path = "blocks.rs"]
pub mod code_blocks;
#[path = "diff.rs"]
pub mod code_diff;
#[path = "fields.rs"]
pub mod code_fields;
#[path = "lines.rs"]
pub mod code_lines;
pub mod data_dumps;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let node = |a: &V| a.get("node").node();
    let flag = |name: &str| a.get(name).bool();
    Some(Ok(match name {
        "code_blocks.number_gutter" => code_blocks::number_gutter(a.get("tag").str(), &a.get("items").strs()).into(),
        "code_blocks.is_gutter_attrs" => code_blocks::is_gutter_attrs(a.get("classes_str").str()).into(),
        "code_blocks.is_code_gutter" => code_blocks::is_code_gutter(t, node(a)).into(),
        "code_blocks.is_code_chrome" => code_blocks::is_code_chrome(t, node(a)).into(),
        "code_blocks.normalize_code_blocks" => {
            code_blocks::normalize_code_blocks(t, node(a), flag("in_pre"), flag("in_inline"), flag("highlighter")).into()
        }
        "code_diff.content_language" => code_diff::content_language(t, node(a)).into(),
        "code_diff.extract_code" => code_diff::extract_code(t, node(a)).into(),
        "code_diff.code_inline_text" => code_diff::code_inline_text(t, node(a)).into(),
        "code_diff.code_heading_text" => code_diff::code_heading_text(t, node(a)).into(),
        "code_fields.is_ordinary_form" => code_fields::is_ordinary_form(t, node(a)).into(),
        "code_fields.textarea_text" => code_fields::textarea_text(t, node(a)).into(),
        "code_fields.is_code_textarea" => code_fields::is_code_textarea(t, node(a), flag("in_form"), flag("in_code")).into(),
        "code_fields.promote_textarea" => code_fields::promote_textarea(t, node(a)).into(),
        "code_fields.is_code_contenteditable" => code_fields::is_code_contenteditable(t, node(a), flag("in_form"), flag("in_code")).into(),
        "code_fields.is_form_contenteditable" => code_fields::is_form_contenteditable(t, node(a), flag("in_form")).into(),
        "code_lines.code_lines" => code_lines::code_lines(t, node(a)).into(),
        "data_dumps.describe" => match data_dumps::describe(a.get("text").str()) {
            Ok(line) => line.into(),
            Err(why) => return Some(Err(why)),
        },
        "data_dumps.mark_dumps" => match data_dumps::mark_dumps(t, a.get("root").node()) {
            Ok(root) => root.into(),
            Err(why) => return Some(Err(why)),
        },
        _ => return None,
    }))
}

/// `code_diff.code_heading_text`
pub fn code_heading_text(t: &Tree, n: Id) -> R<String> {
    Ok(code_diff::code_heading_text(t, n))
}
/// `code_diff.code_inline_text`
pub fn code_inline_text(t: &Tree, n: Id) -> R<String> {
    Ok(code_diff::code_inline_text(t, n))
}
/// `code_diff.extract_code`
pub fn extract_code(t: &Tree, n: Id) -> R<(String, String)> {
    Ok(code_diff::extract_code(t, n))
}
/// `code_fields.is_code_contenteditable`
pub fn is_code_contenteditable(t: &Tree, n: Id, in_form: bool, in_code: bool) -> R<bool> {
    Ok(code_fields::is_code_contenteditable(t, n, in_form, in_code))
}
/// `code_fields.is_code_textarea`
pub fn is_code_textarea(t: &Tree, n: Id, in_form: bool, in_code: bool) -> R<bool> {
    Ok(code_fields::is_code_textarea(t, n, in_form, in_code))
}
/// `code_fields.is_form_contenteditable`
pub fn is_form_contenteditable(t: &Tree, n: Id, in_form: bool) -> R<bool> {
    Ok(code_fields::is_form_contenteditable(t, n, in_form))
}
/// `code_fields.is_ordinary_form`
pub fn is_ordinary_form(t: &Tree, n: Id) -> R<bool> {
    Ok(code_fields::is_ordinary_form(t, n))
}
/// `code_fields.promote_textarea`
pub fn promote_textarea(t: &mut Tree, n: Id) -> R<Id> {
    Ok(code_fields::promote_textarea(t, n))
}
/// `code_lines.code_lines`
pub fn code_lines(t: &mut Tree, n: Id) -> R<Id> {
    Ok(code_lines::code_lines(t, n))
}

/// The lowered class words of a node.
fn class_tokens(tree: &Tree, n: Id) -> Vec<String> {
    crate::py::split(tree.at(n, "class")).map(|c| crate::py::lower(c).into_owned()).collect()
}
/// `tokens & set`.
fn any_of(tokens: &[String], set: &[&str]) -> bool {
    tokens.iter().any(|t| set.contains(&t.as_str()))
}
/// `Node(tag, attrs=attrs, rect=rect, styles=styles, children=kids)`.
fn new_pre(tree: &mut Tree, attrs: &[(String, String)], like: Id, kids: &[Id]) -> Id {
    let styles = tree.styles(like).map(|(k, v)| (k.to_string(), v.to_string())).collect();
    let rect = tree.rect(like);
    let made = tree.make(crate::tree::Kind::Dom, "pre", "", attrs, kids);
    tree.replace(made, crate::tree::Change { styles: Some(styles), rect: Some(rect), ..Default::default() })
}
/// `replace(node, styles={**node.styles, "display": "block"}, ...)`
fn blocked(tree: &Tree, n: Id) -> Vec<(String, String)> {
    let mut styles = tree.styles(n).map(|(k, v)| (k.to_string(), v.to_string())).collect();
    crate::tree::set(&mut styles, "display", "block");
    styles
}
