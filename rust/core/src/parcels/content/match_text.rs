//! `text.match_text`
use crate::joint::text_ordinals::plain_ordinal;
use crate::patterns::text_match_text::{CODE, EMPHASIS, FORMATTED_AFTER_DIGIT, LINK, MARK_CHAR, MARKS, TAG};
use crate::py::{decimal, nfkc};
use crate::re::Match;
use std::borrow::Cow;

fn joined_label(text: &str, mark: &Match, out: &mut String) {
    let mut value = mark.name("label").unwrap_or("");
    if let Some(nested) = LINK.whole(value).or_else(|| EMPHASIS.whole(value)) {
        value = nested.name("label").unwrap_or("");
    }
    let (before, after) = (&text[..mark.start()], &text[mark.end()..]);
    // Nothing before `mark.end()` can be the backslash `TAG` looks back for.
    if TAG.starts(after).is_some() || before.ends_with("<sup>") || before.ends_with("<sub>") {
        out.push_str(value);
        return;
    }
    let from = before.char_indices().rev().nth(119).map_or(0, |x| x.0);
    out.push_str(if plain_ordinal(&before[from..], value, "") { value } else { mark.all() });
}
fn script_spelling(text: &str, mark: &Match, out: &mut String) {
    let left = text[..mark.start()].chars().next_back();
    let right = text[mark.end()..].chars().next();
    let starts_signed_power = !mark.all().starts_with("</") && matches!(right, Some('.' | '+' | '-' | '\u{2212}'));
    if left.is_some_and(decimal) && (right.is_some_and(decimal) || starts_signed_power) {
        out.push(' ');
    }
}
/// Whether `CODE` can match at all: a backtick, a tilde fence or an indented line.
fn may_hold_code(text: &str) -> bool {
    text.contains('`') || text.contains("~~~") || text.contains("\n    ") || text.contains("\n\t") || text.starts_with("    ") || text.starts_with('\t')
}
fn prose_spelling(text: &str) -> String {
    let mut text = Cow::Borrowed(text);
    if text.contains("](") {
        let made = LINK.sub(&text, |m, out| joined_label(&text, m, out)).into_owned();
        text = Cow::Owned(made);
    }
    if text.contains('*') {
        let made = EMPHASIS.sub(&text, |m, out| joined_label(&text, m, out)).into_owned();
        text = Cow::Owned(made);
    }
    if !text.contains("su") {
        return text.into_owned();
    }
    TAG.sub(&text, |m, out| script_spelling(&text, m, out)).into_owned()
}
pub fn compatible(text: &str) -> Cow<'_, str> {
    if text.is_ascii() && !text.contains('*') && !text.contains("](") && !text.contains("<su") {
        return Cow::Borrowed(text);
    }
    respelled(text)
}
fn respelled(text: &str) -> Cow<'_, str> {
    let mut text = Cow::Borrowed(text);
    if text.contains("<sup>")
        || text.contains("<sub>")
        || ((text.contains('*') || text.contains("](")) && FORMATTED_AFTER_DIGIT.is(&text))
    {
        let mut parts = String::new();
        let mut start = 0;
        if may_hold_code(&text) {
            for code in CODE.each(&text) {
                parts.push_str(&prose_spelling(&text[start..code.start()]));
                parts.push_str(code.all());
                start = code.end();
            }
        }
        parts.push_str(&prose_spelling(&text[start..]));
        text = Cow::Owned(parts);
    }
    if text.is_ascii() {
        return text;
    }
    if MARK_CHAR.is(&text) {
        let mut out = String::new();
        let mut start = 0;
        for found in MARKS.each(&text) {
            out.push_str(&nfkc(&text[start..found.start()]));
            out.push_str(found.all());
            start = found.end();
        }
        out.push_str(&nfkc(&text[start..]));
        return Cow::Owned(out);
    }
    Cow::Owned(nfkc(&text).into_owned())
}
