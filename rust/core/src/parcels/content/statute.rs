//! `text.statute`
use super::match_text::compatible;
use crate::data::text_statute::LEVELS;
use crate::fail::{Fail, R};
use crate::patterns::text_statute::{BARE, DIVISION, RANGE, REF};
use crate::py::{alpha, fold, lower, rstrip, space, strip, strip_of};
use crate::re::Match;

/// An isolated, complete structural label; a citation inside a sentence is prose.
pub fn caption_level(label: &str) -> R<Option<i64>> {
    let made = compatible(label);
    let text = rstrip(strip(&made)).trim_end_matches('.');
    if REF.whole(text).is_some() || RANGE.whole(text).is_some() {
        return Ok(Some(6));
    }
    let Some(division) = DIVISION.whole(text) else { return Ok(None) };
    let name = lower(division.at(1));
    match LEVELS.iter().find(|l| l.0 == name) {
        Some(level) => Ok(Some(level.1)),
        None => Err(Fail::Python("a division word spelled with a special letter")),
    }
}
fn identifier(found: &Match) -> (String, String) {
    if let Some(article) = found.name("article").filter(|a| !a.is_empty()) {
        return ("article".into(), article.into());
    }
    let mut unit = fold(found.name("unit").unwrap_or(""));
    if matches!(unit.as_str(), "s." | "\u{a7}") {
        unit = "section".into();
    } else if matches!(unit.as_str(), "art." | "стаття") {
        unit = "article".into();
    }
    (unit, fold(found.name("number").unwrap_or("")))
}
/// A leading identifier, or a top heading combining the law's name and § caption.
pub fn heading_id(title: &str, top: bool) -> Option<(String, String)> {
    let made = compatible(title);
    let text: &str = &made;
    let mut found = REF.starts(text).map(|m| (m.end(), m));
    if found.is_none()
        && top
        && let Some(mark) = text.find(" \u{a7}")
        && let Some(embedded) = REF.starts(&text[mark + 1..])
    {
        let end = mark + 1 + embedded.end();
        if !strip_of(&text[end..], " .:-\u{2013}\u{2014}").is_empty() {
            found = Some((end, embedded));
        }
    }
    if let Some((end, reference)) = &found
        && end_number(text, *end)
    {
        return Some(identifier(reference));
    }
    let bare = BARE.starts(text)?;
    end_number(text, bare.end()).then(|| (String::new(), fold(bare.all())))
}
fn end_number(text: &str, end: usize) -> bool {
    text[end..].chars().next().is_none_or(|c| space(c) || ".:\u{2013}\u{2014}-".contains(c) || alpha(c)) || text[..end].ends_with('条')
}
