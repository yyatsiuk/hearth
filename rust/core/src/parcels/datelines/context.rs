//! `text.page_date_context`
use std::borrow::Cow;

use super::Calendar;
use crate::data::text_page_date_context::FIELD_BREAKS;
use crate::fail::{Fail, R};
use crate::joint::text_page_date_context::{article_heading, byline_author, prose_lines};
use crate::page::Doc;
use crate::parcels::dates::{calendar, lines_kept};
use crate::patterns::text_page_date_context::*;
use crate::patterns::text_period_text::DAY;
use crate::py;
use crate::re::Re;
use crate::url::urlsplit;
use crate::value::V;
use crate::when::Date;

pub fn call(function: &str, a: &V) -> Option<R<V>> {
    let text = |name: &str| a.get(name).str();
    let size = |name: &str| a.get(name).int() as usize;
    Some(match function {
        "date_context" => {
            let addresses = a.get("addresses").strs();
            date_context(text("text"), size("edge"), text("title"), (addresses[0], addresses[1])).map(V::from)
        }
        "byline_matches_day" => {
            let doc = Doc::from(a.get("doc"));
            byline_matches_day(&doc, text("day"), size("edge"), calendar, a.get("update").bool()).map(V::from)
        }
        "release_dateline" => release_dateline(text("url"), text("title"), text("markdown"), size("limit")).map(V::from),
        "body_update_fields" => Ok(body_update_fields(text("markdown"), &crate::patterns::text_article_datelines::OTHER_SECTION).into()),
        _ => return None,
    })
}

fn single_field_group(opening: &str) -> bool {
    // A new card can begin at a plain link, even without another heading or history link.
    let mut kinds: Vec<bool> = vec![];
    let mut separated = false;
    for line in py::lines(opening) {
        if let Some(m) = FIELD.starts(line) {
            let label = py::fold(m.all());
            let label = label.trim_start_matches(['-', '*', '_', ' ']);
            let publication = label.starts_with("published") || label.starts_with("first published");
            if separated || kinds.contains(&publication) {
                return false;
            }
            kinds.push(publication);
        } else if !kinds.is_empty()
            && BARE_LINK.starts(line.trim_start_matches(['-', '*', ' '])).is_some()
            && HISTORY_LINK.whole(line).is_none()
        {
            separated = true;
        }
    }
    true
}

fn names_other_record(section: &str, heading: &str, fragment: &str) -> bool {
    let fragment = py::fold(fragment);
    for link in NAMES_OTHER_RECORD_1.each(section) {
        let (label, target) = (link.at(1), link.at(2));
        if HISTORY_LINK.whole(link.all()).is_some() || py::fold(label) == py::fold(heading) {
            continue;
        }
        let record = target.trim_end_matches('/').rsplit('/').next().unwrap_or("").rsplit('#').next().unwrap_or("");
        if fragment == py::fold(record) || fragment == py::split(&py::fold(label)).collect::<Vec<_>>().join("-") {
            return true;
        }
    }
    false
}

/// `heading[0].index(" ")`
fn level(heading: &str) -> usize {
    heading.find(' ').unwrap_or(heading.len())
}

/// Only one dated record under its own heading can claim a local history link.
fn history_text<'a>(text: &'a str, edge: usize, title: &str, addresses: (&str, &str)) -> Cow<'a, str> {
    let opening = py::head(text, edge);
    let links = HISTORY_LINK.each(opening);
    if links.is_empty()
        || !py::lines(opening)
            .iter()
            .any(|line| HISTORY_LINK.whole(line).is_some() || (FIELD.starts(line).is_some() && HISTORY_LINK.is(line)))
    {
        return Cow::Borrowed(text);
    }
    let sections: Vec<&str> = HISTORY_TEXT_1.split(opening).into_iter().flatten().collect();
    let records: Vec<&str> = sections.iter().copied().filter(|s| HISTORY_LINK.is(s) || FIELD.is(s)).collect();
    let mut unique = links.len() == 1 && records.len() == 1;
    let mut out = String::with_capacity(text.len());
    for &section in &sections {
        let heading = HEADING.starts(section);
        let named = heading.as_ref().is_some_and(|h| py::partition(&py::fold(title), " | ").0 == py::fold(py::strip(h.at(1))));
        let single = single_field_group(section);
        if unique && named {
            if let Some(h) = &heading {
                let mine = level(h.all());
                if HEADING.each(opening).iter().filter(|x| level(x.all()) <= mine).count() != 1 {
                    unique = false;
                }
            }
        }
        if unique && named && single {
            let link = &links[0];
            let (address, _, fragment) = py::partition(link.at(1), "#");
            if !fragment.is_empty()
                && (address.is_empty() || address == addresses.0 || address == addresses.1)
                && !names_other_record(section, title, fragment)
            {
                // A standalone control ends card scope; an inline field retains its link
                // for the bounded publication-field reader.
                let lines: Vec<&str> = section.split('\n').map(|l| if l == link.all() { "History" } else { l }).collect();
                out.push_str(&lines.join("\n"));
                continue;
            }
        }
        if records.contains(&section) && (!named || !single) {
            out.push_str(&hide_fields(section));
        } else {
            out.push_str(&FIELD.sub(section, |m, out| {
                if HISTORY_LINK.is(m.all()) {
                    blank(m.all(), out);
                } else {
                    out.push_str(m.all());
                }
            }));
        }
    }
    out.push_str(&text[opening.len()..]);
    Cow::Owned(out)
}

/// The last `\S`-holding lines of `text` from byte `start` on.
fn lines_from(text: &str, start: usize) -> Vec<crate::re::Match<'_>> {
    let (mut out, mut at) = (vec![], start);
    while let Some(m) = NONEMPTY.search_from(text, at) {
        at = m.end();
        out.push(m);
    }
    out
}

/// A closing field after the final list needs a separate page-level boundary. The position is a byte.
fn footer_field(text: &str, edge: usize) -> Option<(usize, String)> {
    let start = text.len() - py::tail(text, edge).len();
    let mut tail = lines_from(text, start);
    tail.drain(..tail.len().saturating_sub(16));
    // Closing prose can follow a field, but a subsequent list or section means the
    // candidate did not follow the page's last list.
    while tail.last().is_some_and(|m| FOOTER_FIELD.starts(m.all()).is_none()) {
        let line = py::strip(tail.pop()?.all());
        if ITEM.starts(line).is_some() || BARE_LINK.starts(line).is_some() || HEADING.starts(line).is_some() || RULE.whole(line).is_some() {
            return None;
        }
    }
    if tail.len() < 2 {
        return None;
    }
    let mut before = &tail[tail.len() - 2];
    // A short licensing notice sometimes separates the feedback prompt from its date.
    let license_note = FOOTER_FIELD_1.is(before.all());
    if tail.len() > 2 && license_note && ITEM.starts(before.all()).is_none() {
        before = &tail[tail.len() - 3];
    }
    if !(RULE.whole(before.all()).is_some() || FEEDBACK.whole(before.all()).is_some()) {
        return None;
    }
    let headings = enclosing(text, before.start());
    for heading in &headings {
        if SIDEBAR.is(heading.at(1)) {
            return Some((heading.start(), String::new()));
        }
    }
    let start = headings.last().map_or(0, |h| h.end());
    if let Some(first) = dated_list(&text[start..before.start()], license_note) {
        return Some((start + first, String::new()));
    }
    tail.last().map(|m| (m.start(), m.all().to_string()))
}

/// Inspect the last list back to its start, including dates on continuation lines. The answer is a byte.
fn dated_list(section: &str, license_note: bool) -> Option<usize> {
    let mut count = 0;
    let (mut bulleted, mut dated) = (false, false);
    let mut offset = section.len();
    let mut first = offset;
    for raw in lines_kept(section).into_iter().rev() {
        offset -= raw.len();
        let line = py::strip(raw);
        if line.is_empty() || (count == 0 && RULE.whole(line).is_some()) {
            continue;
        }
        let listed = ITEM.starts(line).is_some();
        let item = listed || BARE_LINK.starts(line).is_some();
        let visible = DATED_LIST_1.put(line, "]");
        let has_date = FIELD.starts(&visible).is_some() || ITEM_DAY.is(&visible);
        if !item && !has_date && !raw.starts_with([' ', '\t']) {
            break;
        }
        dated |= has_date;
        if item {
            first = offset;
            count += 1;
        }
        bulleted |= listed;
    }
    // A lone card before the page's feedback and licensing notices isn't a list.
    (dated && count > 0 && (bulleted || count > 1 || !license_note)).then_some(first)
}

fn enclosing(text: &str, end: usize) -> Vec<crate::re::Match<'_>> {
    let mut parents: Vec<crate::re::Match> = vec![];
    for heading in HEADING.each(&text[..end]) {
        let mine = level(heading.all());
        while parents.last().is_some_and(|p| level(p.all()) >= mine) {
            parents.pop();
        }
        parents.push(heading);
    }
    parents
}

/// `".".ljust(len(m[0]))`
fn blank(field: &str, out: &mut String) {
    out.push('.');
    out.extend(std::iter::repeat_n(' ', py::chars(field).saturating_sub(1)));
}

// Keep edge budgets and line boundaries stable while removing a card's date labels.
fn hide_fields(text: &str) -> Cow<'_, str> {
    FIELD.sub(text, |m, out| blank(m.all(), out))
}

/// The footer's position is in characters, as Python counts.
pub fn date_context(text: &str, edge: usize, title: &str, addresses: (&str, &str)) -> R<(String, Option<(usize, String)>)> {
    let text = history_text(text, edge, title, addresses);
    Ok(match footer_field(&text, edge) {
        Some((start, line)) if line.is_empty() => (format!("{}{}", &text[..start], hide_fields(&text[start..])), None),
        footer => {
            let footer = footer.map(|(at, line)| (py::index(&text, at), line));
            (text.into_owned(), footer)
        }
    })
}

/// A day introducing a linked item is not a byline when the next items repeat that layout.
fn starts_dated_entries(lines: &[&str]) -> bool {
    lines.len() >= 4
        && BARE_LINK.starts(lines[1]).is_some()
        && lines[2..].windows(2).any(|w| {
            (ITEM_DAY.whole(w[0]).is_some() || DAY.whole(w[0]).is_some() || recent_update(w[0])) && BARE_LINK.starts(w[1]).is_some()
        })
}

// An opening author credit can stand in for the title. A section, example or
// sentence ending in "team" cannot establish ownership of the following clock.
fn article_credit(line: &str, doc: &Doc) -> bool {
    let author = doc.meta("author");
    let name = if py::lower(py::head(line, 3)) == "by " { py::from(line, 3) } else { "" };
    if author.filter(|a| !a.is_empty()).is_some_and(|a| a == line || a == name) {
        return true;
    }
    let mut words = py::split(name).peekable();
    words.peek().is_some() && words.all(|w| w.chars().next().is_some_and(py::upper_letter))
}

fn recent_update(line: &str) -> bool {
    if CLOCK_UPDATE.whole(line).is_some() {
        return true;
    }
    AGO.whole(line).is_some_and(|ago| {
        let limit = if py::lower(ago.at(2)) == "hour" { 24 } else { 1440 };
        py::int(ago.at(1)).is_some_and(|n| n <= limit)
    })
}

pub fn byline_matches_day(doc: &Doc, day: &str, edge: usize, calendar: Calendar, update: bool) -> R<bool> {
    // Only a complete dateline under this article's heading or author can back its clock.
    let mut opening = py::head(&doc.markdown, edge);
    if opening.len() < doc.markdown.len() && doc.markdown.as_bytes()[opening.len()] != b'\n' {
        opening = py::rpartition(opening, "\n").0;
    }
    let lines: Vec<&str> = py::lines(opening).into_iter().filter(|l| !py::strip(l).is_empty()).collect();
    let mut lines = &lines[..];
    let Some(&top) = lines.first() else { return Ok(false) };
    if top.starts_with("# ") && article_heading(&top[2..], doc) {
        lines = &lines[1..];
    } else if !update || !article_credit(py::partition(top, " \u{b7} ").0, doc) {
        return Ok(false);
    }
    let Some(&top) = lines.first() else { return Ok(false) };
    if lines.len() > 1 && !top.contains(" \u{b7} ") && article_credit(top, doc) {
        lines = &lines[1..];
    }
    let (mut raw, separator, mut author) = py::partition(lines[0], " \u{b7} ");
    if separator && article_credit(raw, doc) {
        (raw, author) = (author, raw);
    }
    if raw.starts_with("    ") || raw.starts_with('\t') || (separator && !byline_author(author, doc)) {
        return Ok(false);
    }
    if starts_dated_entries(lines) {
        return Ok(false);
    }
    if update && recent_update(raw) {
        return Ok(true);
    }
    let stamp = Date::parse(day).ok_or(Fail::Python("a byline day that is no date"))?;
    nearby_day(raw, stamp, calendar)
}

fn nearby_day(raw: &str, stamp: Date, calendar: Calendar) -> R<bool> {
    if let Some(p) = calendar(raw)? {
        return Ok(p.first == p.last && (p.first.ordinal() - stamp.ordinal()).abs() <= 1);
    }
    // A month and day without a year can cross New Year at UTC midnight.
    if DAY.whole(raw).is_some() {
        for year in [stamp.year - 1, stamp.year, stamp.year + 1] {
            if calendar(&format!("{raw} {year}"))?.is_some_and(|p| (p.first.ordinal() - stamp.ordinal()).abs() <= 1) {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

fn named_release(slug: &str, version: &str, heading: &str, title: &str) -> bool {
    let title = py::fold(title);
    if !title.contains(&py::fold(heading)) && !title.contains("release notes") {
        return false;
    }
    if slug.strip_prefix('v').unwrap_or(slug) == version {
        return true;
    }
    NAMED_RELEASE_1.whole(slug).is_some_and(|compact| {
        compact.at(2) == version.replace('.', "") && py::fold(heading).contains(&format!("{} {version}", compact.at(1)))
    })
}

pub fn release_dateline(url: &str, title: &str, markdown: &str, limit: usize) -> R<String> {
    let none = String::new();
    let Some(address) = urlsplit(url)? else { return Ok(none) };
    let path: Vec<&str> = address.path.trim_end_matches('/').split('/').collect();
    if path.len() < 2 || !matches!(&*py::lower(path[path.len() - 2]), "release" | "releases") {
        return Ok(none);
    }
    let mut opening = py::head(markdown, limit);
    if opening.len() < markdown.len() && markdown.as_bytes()[opening.len()] != b'\n' {
        opening = py::rpartition(opening, "\n").0;
    }
    let slug = py::lower(path[path.len() - 1]);
    let (mut credit, mut version) = (false, "");
    for m in prose_lines(opening) {
        let line = py::strip(m.all());
        if let Some(heading) = RELEASE_DATELINE_1.whole(line) {
            let text = heading.at(1);
            if !version.is_empty() {
                if let Some(dated) = RELEASE_DATELINE_3.whole(text) {
                    return Ok(if dated.at(2).trim_end_matches(',') == version { dated.at(1).to_string() } else { none });
                }
                break;
            }
            // The version outlives this line: it is a part of `opening`.
            let Some(found) = VERSION.search(line) else { continue };
            version = found.all();
            if !named_release(&slug, version, text, title) {
                break;
            }
        } else if !version.is_empty() {
            if !credit {
                if let Some(field) = RELEASE_FIELD.whole(&line.replace("**", "")) {
                    return Ok(field.at(1).to_string());
                }
            }
            // A release may credit its author or link to its successor before the date.
            if line.starts_with("Note:") && line.contains(version) && line.contains("superseded by") {
                continue;
            }
            if RELEASE_DATELINE_2.whole(line).is_some() {
                credit = true;
                continue;
            }
            break;
        }
    }
    Ok(none)
}

/// Yield explicit revision fields from article prose, outside cards and auxiliary sections.
pub fn body_update_fields(markdown: &str, other_section: &Re) -> Vec<String> {
    let mut out = vec![];
    if !UPDATE_FIELD.is(markdown) {
        return out;
    }
    let first_title = BODY_UPDATE_FIELDS_1.search(markdown).map(|m| m.start());
    let mut hidden = 0;
    for m in prose_lines(markdown) {
        if first_title.is_some_and(|at| m.start() < at) {
            continue;
        }
        let raw = m.all();
        let line = py::strip(raw);
        if let Some(heading) = SECTION.whole(raw) {
            let mine = py::chars(py::partition(line, " ").0);
            if hidden > 0 && mine > hidden {
                continue;
            }
            let title = heading.at(1);
            let foreign = other_section.whole(title).is_some() || AUXILIARY.is(title);
            hidden = if foreign || BARE_LINK.starts(title).is_some() || ITEM_DAY.starts(title).is_some() { mine } else { 0 };
            continue;
        }
        if hidden > 0 {
            continue;
        }
        if RULE.whole(line).is_some() || FEEDBACK.whole(line).is_some() || other_section.whole(line).is_some() {
            hidden = 7;
            continue;
        }
        if BARE_LINK.whole(line).is_some() && BODY_UPDATE_FIELDS_2.starts(line).is_none() {
            hidden = 7;
            continue;
        }
        if ITEM.starts(line).is_some() {
            if ITEM_DAY.is(line) || BARE_LINK.starts(&ITEM.put(line, "")).is_some() {
                hidden = 7;
            }
            continue;
        }
        if line.starts_with('|') || AUXILIARY.starts(line).is_some() {
            continue;
        }
        let prose = INLINE_MARKUP.put(line, " ").replace("**", "");
        for label in UPDATE_FIELD.each(&prose) {
            let prefix = py::rstrip(&prose[..label.start()]);
            // A field starts a clause, or is a capitalized metadata label after prose.
            // "The package was updated on ..." dates the package.
            let owner = prefix.trim_end_matches(|c| c == ' ' || FIELD_BREAKS.contains(c));
            let owner = owner.rsplit(' ').next().unwrap_or("");
            if AUXILIARY.whole(owner).is_some() {
                continue;
            }
            let last = prefix.chars().next_back();
            let field = last.is_none_or(|c| FIELD_BREAKS.contains(c));
            if field
                || (last.is_some_and(py::alnum)
                    && label.all().chars().next().is_some_and(py::upper_letter)
                    && prose[label.end()..].starts_with(':'))
            {
                out.push(prose[label.start()..].to_string());
            }
        }
    }
    out
}
