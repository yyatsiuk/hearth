//! `engine.extract.code.diff`
use super::{any_of, class_tokens};
use super::code_blocks::is_code_chrome;
use crate::data::code_diff::{DIFF_ADD_EXACT, DIFF_CONTEXT_CLASSES, DIFF_REMOVE_EXACT, DIFF_SHORT_ADD, DIFF_SHORT_REMOVE};
use crate::joint::code_fields::language_from_attrs;
use crate::names::t;
use crate::py::{squash, strip};
use crate::tree::{Id, Tree};

/// Text and its mark: "", "add" or "remove".
type Segment<'a> = (&'a str, &'static str);

pub fn content_language(tree: &Tree, n: Id) -> String {
    tree.walk(n).map(|item| language_from_attrs(tree, item)).find(|l| !l.is_empty()).unwrap_or_default()
}
fn diff_mark(tree: &Tree, n: Id, diff_context: bool) -> &'static str {
    match tree.tag(n) {
        t::INS => return "add",
        t::DEL => return "remove",
        _ => {}
    }
    let tokens = class_tokens(tree, n);
    if any_of(&tokens, DIFF_REMOVE_EXACT) {
        return "remove";
    }
    if any_of(&tokens, DIFF_ADD_EXACT) {
        return "add";
    }
    if diff_context || any_of(&tokens, DIFF_CONTEXT_CLASSES) {
        if any_of(&tokens, DIFF_SHORT_REMOVE) {
            return "remove";
        }
        if any_of(&tokens, DIFF_SHORT_ADD) {
            return "add";
        }
    }
    ""
}
fn has_diff_ancestor_hint(tree: &Tree, n: Id) -> bool {
    any_of(&class_tokens(tree, n), &["has-diff", "diff"])
}
fn collect_segments<'a>(tree: &'a Tree, n: Id, is_root: bool, inherited_mark: &'static str, diff_context: bool, out: &mut Vec<Segment<'a>>) {
    if !is_root && is_code_chrome(tree, n) {
        return;
    }
    let mark = if !inherited_mark.is_empty() || is_root { inherited_mark } else { diff_mark(tree, n, diff_context) };
    let ctx = diff_context || has_diff_ancestor_hint(tree, n);
    let text = tree.text(n);
    if tree.tag(n) == t::TEXT {
        if !text.is_empty() && text != "\u{200b}" {
            out.push((text, mark));
        }
        return;
    }
    let mut children = tree.kids(n);
    let slate = |c: &Id| tree.tag(*c) == t::DIV && tree.attr(*c, "data-slate-node") == Some("element");
    if is_root && !children.is_empty() && text.is_empty() && children.iter().all(slate) {
        for (idx, &child) in children.iter().enumerate() {
            if idx > 0 && out.last().is_none_or(|s| !s.0.ends_with('\n')) {
                out.push(("\n", ""));
            }
            collect_segments(tree, child, false, mark, ctx, out);
        }
        return;
    }
    if !text.is_empty() {
        out.push((text, mark));
    }
    if is_root && text.is_empty() && children.iter().filter(|c| tree.tag(**c) == t::CODE).count() == 1 {
        let mut non_ws = children.iter().enumerate().filter(|(_, c)| !(tree.tag(**c) == t::TEXT && strip(tree.text(**c)).is_empty()));
        if let (Some((i, only)), None) = (non_ws.next(), non_ws.next())
            && tree.tag(*only) == t::CODE
            && children.len() > 1
        {
            children = &children[i..=i];
        }
    }
    let before = out.len();
    for &child in children {
        collect_segments(tree, child, false, mark, ctx, out);
    }
    if !mark.is_empty() && out.len() == before {
        out.push(("", mark));
    }
}
/// One line: its parts, and as bits the marks of its text and of its blanks.
#[derive(Default)]
struct Line<'a> {
    parts: Vec<&'a str>,
    content: u8,
    blank: u8,
}
fn bit(mark: &str) -> u8 {
    match mark {
        "add" => 2,
        "remove" => 4,
        _ => 1,
    }
}
fn split_diff_lines(segments: &[Segment]) -> (Vec<(String, &'static str)>, bool) {
    let mut lines = vec![Line::default()];
    for &(text, mark) in segments {
        for (idx, part) in text.split('\n').enumerate() {
            if idx > 0 {
                lines.push(Line::default());
            }
            let line = lines.last_mut().expect("never empty");
            if !part.is_empty() {
                line.parts.push(part);
                if !strip(part).is_empty() {
                    line.content |= bit(mark);
                } else if !mark.is_empty() {
                    line.blank |= bit(mark);
                }
            } else if !mark.is_empty() {
                line.blank |= bit(mark);
            }
        }
    }
    let trailing_newline = segments.last().is_some_and(|s| s.0.ends_with('\n'));
    if trailing_newline && lines.last().is_some_and(|l| l.parts.is_empty() && l.blank == 0) {
        lines.pop();
    }
    let only = |m: u8| match m {
        2 => "add",
        4 => "remove",
        _ => "",
    };
    let records = lines.iter().map(|l| (l.parts.concat(), only(if l.content != 0 { l.content } else { l.blank }))).collect();
    (records, trailing_newline)
}
fn apply_diff_markers(segments: &[Segment]) -> (String, bool) {
    let raw = || segments.iter().map(|s| s.0).collect::<String>();
    if !segments.iter().any(|s| !s.1.is_empty()) {
        return (raw(), false);
    }
    let (records, trailing_newline) = split_diff_lines(segments);
    let mut marked = records.iter().filter(|r| !r.1.is_empty()).peekable();
    if marked.peek().is_none() {
        return (raw(), false);
    }
    if marked.all(|(text, mark)| (*mark == "add" && text.starts_with('+')) || (*mark == "remove" && text.starts_with('-'))) {
        return (raw(), true);
    }
    let formatted: Vec<String> = records
        .iter()
        .map(|(text, mark)| match *mark {
            "remove" => format!("- {text}"),
            "add" => format!("+ {text}"),
            _ if text.is_empty() => String::new(),
            _ => format!("  {text}"),
        })
        .collect();
    let mut result = formatted.join("\n");
    if trailing_newline {
        result.push('\n');
    }
    (result, true)
}
pub fn extract_code(tree: &Tree, n: Id) -> (String, String) {
    let mut segments = vec![];
    collect_segments(tree, n, true, "", has_diff_ancestor_hint(tree, n), &mut segments);
    let (mut text, is_diff) = apply_diff_markers(&segments);
    let children = tree.kids(n);
    if children.iter().any(|c| tree.tag(*c) == t::CODE)
        && tree.tag(children[0]) == t::TEXT
        && strip(tree.text(children[0])).is_empty()
        && text.starts_with('\n')
    {
        text.remove(0);
        if text.ends_with("\n ") || text.ends_with("\n\t") {
            text.pop();
        }
    }
    (text, if is_diff { "diff".into() } else { content_language(tree, n) })
}
pub fn code_inline_text(tree: &Tree, n: Id) -> String {
    if is_code_chrome(tree, n) {
        return String::new();
    }
    let text = tree.text(n);
    if tree.tag(n) == t::TEXT {
        return if text == "\u{200b}" { String::new() } else { text.into() };
    }
    let mut out = text.to_string();
    for &c in tree.kids(n) {
        out.push_str(&code_inline_text(tree, c));
    }
    out
}
fn gather(tree: &Tree, root: Id, item: Id, parts: &mut String) {
    if item != root && is_code_chrome(tree, item) {
        return;
    }
    if tree.tag(item) == t::TEXT {
        parts.push_str(tree.text(item));
        return;
    }
    let block = item != root && matches!(tree.tag(item), t::DIV | t::P | t::BR);
    if block {
        parts.push(' ');
    }
    parts.push_str(tree.text(item));
    for &child in tree.kids(item) {
        gather(tree, root, child, parts);
    }
    if block {
        parts.push(' ');
    }
}
pub fn code_heading_text(tree: &Tree, n: Id) -> String {
    let mut parts = String::new();
    gather(tree, n, n, &mut parts);
    squash(&parts)
}
