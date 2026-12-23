//! `engine.extract.data_dumps`
use crate::data::data_dumps::{BARE_PAGE, KEPT, MARKUP_SHARE, MIN_CHARS, MIN_KEYS, MIN_TAGS};
use crate::fail::{Fail, R};
use crate::joint::json::{J, loads};
use crate::names::t;
use crate::patterns::data_dumps::{JSON_KEY, JSON_START, TAG};
use crate::py::{chars, strip, thousands};
use crate::tree::{Id, Kind, Tree};
use std::collections::HashMap;

/// `json.loads` is strict: a raw control character inside a string refuses the text. `text` is valid otherwise.
fn raw_control_in_string(text: &str) -> bool {
    let (mut inside, mut escaped) = (false, false);
    for b in text.bytes() {
        if escaped {
            escaped = false;
        } else if inside && b == b'\\' {
            escaped = true;
        } else if b == b'"' {
            inside = !inside;
        } else if inside && b < 0x20 {
            return true;
        }
    }
    false
}
/// Brackets nested past the joint reader's limit are left to Python, whose own limit gives the other answer.
fn json_kind(text: &str) -> R<Option<String>> {
    let body = strip(text);
    if !(body.starts_with(['{', '[']) && body.ends_with(['}', ']'])) {
        return Ok(None);
    }
    let value = match loads(body) {
        Err(Fail::Python("JSON nested very deeply")) => return Err(Fail::Python("data dump with JSON nested very deeply")),
        other => other?,
    };
    if value.is_some() && raw_control_in_string(body) {
        return Ok(None);
    }
    let count = |n: usize| thousands(n as i64);
    Ok(match value {
        Some(J::Map(m)) => Some(format!("a JSON object with {} keys", count(m.len()))),
        Some(J::List(l)) => Some(format!("a JSON array of {} items", count(l.len()))),
        _ => None,
    })
}
fn cut_json_kind(text: &str) -> Option<String> {
    (JSON_START.starts(text).is_some() && JSON_KEY.all(text).len() as i64 >= MIN_KEYS).then(|| "JSON data (cut off)".into())
}
fn markup_kind(text: &str) -> Option<String> {
    let tags = TAG.all(text);
    let held: usize = tags.iter().map(|t| chars(t)).sum();
    (tags.len() as i64 >= MIN_TAGS && held as f64 >= MARKUP_SHARE * chars(text) as f64).then(|| "markup source".into())
}
pub fn describe(text: &str) -> R<Option<String>> {
    if (chars(text) as i64) < MIN_CHARS {
        return Ok(None);
    }
    let kind = json_kind(text)?.or_else(|| markup_kind(text)).or_else(|| cut_json_kind(text));
    Ok(kind.map(|kind| format!("Left out: {kind}, {} characters (mode full keeps it).", thousands(chars(strip(text)) as i64))))
}
fn found(tree: &Tree, n: Id, out: &mut HashMap<Id, (String, usize)>) -> R<()> {
    if KEPT.has(tree.tag(n)) {
        return Ok(());
    }
    if tree.tag(n) == t::TEXT {
        if let Some(line) = describe(tree.text(n))? {
            out.insert(n, (line, chars(strip(tree.text(n)))));
        }
        return Ok(());
    }
    tree.kids(n).iter().try_for_each(|c| found(tree, *c, out))
}
fn rewrite(tree: &mut Tree, n: Id, lines: &HashMap<Id, String>) -> Id {
    if let Some(line) = lines.get(&n) {
        return tree.text_node(Kind::Inline, line, None);
    }
    if tree.kids(n).is_empty() || KEPT.has(tree.tag(n)) {
        return n;
    }
    let mut children = tree.kids(n).to_vec();
    for child in &mut children {
        *child = rewrite(tree, *child, lines);
    }
    tree.with_kids(n, &children)
}
pub fn mark_dumps(tree: &mut Tree, root: Id) -> R<Id> {
    let mut held = HashMap::new();
    found(tree, root, &mut held)?;
    if held.is_empty() {
        return Ok(root);
    }
    let total = chars(strip(&tree.text_content(root))) as i64;
    let lines: HashMap<Id, String> =
        held.into_iter().filter(|(_, (_, size))| total - *size as i64 > BARE_PAGE).map(|(i, (line, _))| (i, line)).collect();
    Ok(if lines.is_empty() { root } else { rewrite(tree, root, &lines) })
}
