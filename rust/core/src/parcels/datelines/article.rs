//! `text.article_datelines`
use std::borrow::Cow;
use std::collections::HashMap;

use super::context::body_update_fields;
use super::labelled::{Stated, labelled};
use crate::data::temporal::{OPENING_CHARS, PDF_OPENING_CHARS};
use crate::data::text_dates::EARLIEST_YEAR;
use crate::fail::{Fail, R};
use crate::joint::text_dates::{When, month_number};
use crate::joint::text_page_date_context::{article_heading, prose_lines};
use crate::joint::text_period_text::{Period, chronological};
use crate::page::Doc;
use crate::parcels::dates::{calendar, parse_when};
use crate::patterns::temporal::PDF_PAGE;
use crate::patterns::text_article_datelines::*;
use crate::patterns::text_page_date_context::HISTORY_LINK;
use crate::py;
use crate::url::urljoin;
use crate::value::V;

const EDGE: usize = OPENING_CHARS as usize;

pub fn call(function: &str, a: &V) -> Option<R<V>> {
    let doc = || Doc::from(a.get("doc"));
    let list = |d: Vec<Stated>| V::List(d.into_iter().map(V::from).collect());
    Some(match function {
        "page_date_text" => page_date_text(&doc(), a.get("opening_chars").int() as usize).map(V::from),
        "PageDatelines.opening" => Ok(opening(&doc()).into_owned().into()),
        "PageDatelines.owned_fields" => {
            let footer = a.get("footer");
            let footer = (!footer.is_none()).then(|| (footer.list()[0].int() as usize, footer.list()[1].str().to_string()));
            owned_fields(&doc(), footer.as_ref()).map(list)
        }
        "PageDatelines.body_confirms_revision" => body_confirms_revision(&doc(), a.get("day").str()).map(V::from),
        "PageDatelines.byline_revision" => byline_revision(&doc()).map(V::from),
        "PageDatelines.with_marked_dates" => with_marked_dates(&doc(), a.get("dates").list().iter().map(Stated::from).collect()).map(list),
        _ => return None,
    })
}

/// The name of a heading or plain boundary.
fn section_name<'t>(boundary: &crate::re::Match<'t>) -> &'t str {
    let name = boundary.name("heading").filter(|s| !s.is_empty()).or_else(|| boundary.name("plain"));
    py::strip_of(name.unwrap_or(""), " *:")
}

fn section(boundary: &crate::re::Match, hidden: usize, replies: bool) -> usize {
    let title = section_name(boundary);
    let level = match py::chars(boundary.name("marks").unwrap_or("")) {
        0 => 7,
        n => n,
    };
    if hidden > 0 && level > hidden && SECTION_3.whole(title).is_none() {
        return hidden;
    }
    if boundary.name("link").is_some_and(|l| !l.is_empty()) || SECTION_1.whole(title).is_some() || SECTION_2.whole(title).is_some() {
        return level;
    }
    if replies && REPLIES.whole(title).is_some() { level } else { 0 }
}

/// A related section or a linked story's card can supply its own Published line.
fn article_date_text(markdown: &str) -> Cow<'_, str> {
    let mut kept: Vec<&str> = vec![];
    let (mut start, mut hidden) = (0, 0);
    for boundary in BOUNDARY.each(markdown) {
        let level = section(&boundary, hidden, false);
        if level > 0 && hidden == 0 {
            kept.push(&markdown[start..boundary.start()]);
        } else if hidden > 0 && level == 0 {
            start = boundary.start();
        }
        hidden = level;
    }
    if kept.is_empty() {
        return Cow::Borrowed(markdown);
    }
    if hidden == 0 {
        kept.push(&markdown[start..]);
    }
    Cow::Owned(kept.join("\n"))
}

fn unmark(raw: &str) -> (String, bool) {
    let line = py::strip_of(raw, " #\t\r\n");
    let bare = BULLET.put(line, "");
    let value = EMPHASIS.sub(&bare, |m, out| out.push_str(m.at(2))).into_owned();
    let marked = value != line;
    (value, marked)
}

/// Examples and quotations cannot date the article; other stories can only contradict it.
/// A title stands at -1; the other positions are bytes of `markdown`.
fn date_fields(title: &str, markdown: &str, standalone_links: bool, page_footer: bool) -> Vec<(i64, String, bool)> {
    let mut out = vec![(-1, unmark(title).0, true)];
    let mut hidden = 0;
    for m in prose_lines(markdown) {
        let raw = py::rstrip(m.all());
        let line = py::lstrip(raw);
        if let Some(boundary) = BOUNDARY.whole(line) {
            let link = boundary.name("link").is_some_and(|l| !l.is_empty());
            if (standalone_links || !link) && !(page_footer && DATE_FIELDS_1.whole(section_name(&boundary)).is_some()) {
                hidden = section(&boundary, hidden, true);
            }
        } else if REPLIES.whole(line).is_some() {
            hidden = 7;
        }
        let (value, _) = unmark(raw);
        out.push((m.start() as i64, py::strip_of(&value, " *_").replace("**", ""), hidden == 0));
    }
    out
}

/// The publisher explicitly attributes the same lead paragraph to the linked writer.
fn credited_description(doc: &Doc, summary: &str, name: &str) -> R<bool> {
    let description = doc.meta("description").unwrap_or("");
    if summary.is_empty() {
        return Ok(false);
    }
    let space = r"[\s\x1c-\x1f]";
    let made = format!(
        r"\A(?i:{}{space}+(?:made|written|prepared) by {}(?:[.,]|{space}+using\b|\n?\z))",
        crate::re::escape(summary),
        crate::re::escape(name)
    );
    let pattern = fancy_regex::Regex::new(&made).map_err(|_| Fail::Python("an author credit too long for a pattern"))?;
    pattern.is_match(description).map_err(|_| Fail::Python("an author credit beyond the backtracking limit"))
}

fn record_opening<'a>(doc: &Doc, text: &'a str) -> Cow<'a, str> {
    let title = doc.title.as_deref().unwrap_or("");
    // Catalogue entries carry the same fields. The heading must name this book;
    // a printed edition month can run directly into its title in extracted text.
    let booked = BOOK.sub(text, |m, out| {
        let headings = RECORD_OPENING_1.each(&text[..m.start()]);
        let title = py::fold(py::partition(title, " | ").0.trim_end_matches([' ', ':']));
        let heading = headings.last().map(|h| py::fold(h.at(1))).unwrap_or_default();
        if title.is_empty() || headings.is_empty() || !heading.starts_with(&title) {
            return out.push_str(m.all());
        }
        let suffix = py::strip(&heading[title.len()..]);
        if !suffix.is_empty()
            && !(RECORD_OPENING_2.whole(suffix).is_some() && month_number(py::split(suffix).next().unwrap_or("")).is_some())
        {
            return out.push_str(m.all());
        }
        out.push_str(&m.all().replace(m.name("credits").unwrap_or(""), "\n"));
    });
    // Remove only author links in bibliographic fields so preceding cards retain their dates.
    let paper = |m: &crate::re::Match, out: &mut String| {
        let stated = py::fold(title);
        if py::partition(&stated, " | ").0 != py::fold(m.name("title").unwrap_or("")) {
            return out.push_str(m.all());
        }
        out.push_str(&m.all().replace(m.name("credits").unwrap_or(""), "Authors"));
    };
    match booked {
        Cow::Borrowed(b) => PAPER.sub(b, paper),
        Cow::Owned(o) => Cow::Owned(PAPER.sub(&o, paper).into_owned()),
    }
}

fn own_download(line: &str, doc: &Doc) -> R<bool> {
    let Some(link) = OWN_DOWNLOAD_1.whole(line) else { return Ok(false) };
    let page = py::partition(py::partition(&doc.final_url, "#").0, "?").0;
    Ok(urljoin(&doc.final_url, link.at(1))?.is_some_and(|target| target == format!("{page}.pdf")))
}

/// Only complete fields in the original opening or closing budget can gain ownership. Positions are bytes.
fn owned_edge_lines(doc: &Doc, edge: usize, corroborates: impl Fn(&str, &str, &str) -> R<bool>) -> R<HashMap<i64, String>> {
    let text = doc.markdown.as_str();
    let mut head = OWNED_EDGE_LINES_1.each(py::head(text, edge));
    head.truncate(15);
    let mut found = HashMap::new();
    for (index, item) in head.iter().enumerate() {
        if item.end() < text.len() && text.as_bytes()[item.end()] != b'\n' {
            break;
        }
        let line = item.all();
        if let Some(link) = HISTORY_LINK.search(line) {
            if line.starts_with("Published:") && link.end() == line.len() {
                found.insert(item.start() as i64, py::rstrip(&line[..link.start()]).to_string());
            }
        }
        // A later date in advisory prose cannot overrule a pair of labelled fields
        // agreeing independently with both publication and modification metadata.
        if index >= 2
            && own_download(head[index - 2].all(), doc)?
            && corroborates(line, "Updated", "modified_time")?
            && corroborates(head[index - 1].all(), "Published", "published_time")?
        {
            found.insert(item.start() as i64, line.to_string());
        }
    }
    Ok(found)
}

/// Only a corroborated writer credit or the article player identifies a byline link.
fn article_control(text: &str, heading_end: usize, doc: &Doc) -> R<Option<(usize, usize)>> {
    let mut lines = vec![];
    let mut at = heading_end;
    // Four lines are enough: the first three and the one after a player link.
    while lines.len() < 4 {
        let Some(m) = LINE.search_from(text, at) else { break };
        at = m.end();
        lines.push(m);
    }
    for (index, m) in lines.iter().take(3).enumerate() {
        let line = m.all();
        if let Some(link) = CONTROL_LINK.whole(line) {
            let player = py::lower(link.at(1)).starts_with("download ") && lines.get(index + 1).is_some_and(|n| AUDIO.whole(n.all()).is_some());
            let credited = index == 1 && credited_description(doc, lines[0].all(), link.at(1))?;
            return Ok((credited || player).then(|| (m.start(), m.end())));
        }
        if line.starts_with(['#', '[', '-', '>', '`', '~', '*']) {
            break;
        }
    }
    Ok(None)
}

pub fn page_date_text(doc: &Doc, opening_chars: usize) -> R<String> {
    let opening = record_opening(doc, py::head(&doc.markdown, opening_chars));
    let mut markdown = format!("{opening}{}", py::from(&doc.markdown, opening_chars));
    let heading = PAGE_DATE_TEXT_1.search(&opening);
    let Some(heading) = heading.filter(|h| article_heading(h.at(1), doc)) else {
        return Ok(article_date_text(&markdown).into_owned());
    };
    if let Some((start, end)) = article_control(&opening, heading.end(), doc)? {
        markdown.replace_range(start..end, " ");
    }
    // A publisher's suggested citation naming this article starts its own closing material.
    let named = py::fold(heading.at(1));
    let mut at = markdown.len() - py::tail(&markdown, opening_chars).len();
    while let Some(citation) = CITATION.search_from(&markdown, at) {
        at = citation.end();
        if py::fold(&citation.at(1).replace("**", "")).contains(&named) {
            let start = citation.start();
            return Ok(format!("{}\n{}", article_date_text(&markdown[..start]), article_date_text(&markdown[start..])));
        }
    }
    Ok(article_date_text(&markdown).into_owned())
}

/// Only complete marked lines within the original head and tail budgets can date a page.
fn marked_edges(title: &str, markdown: &str, opening: &str, closing_chars: usize, pdf: bool) -> Vec<(i64, String, bool)> {
    let mut head = LINE.each(opening);
    if !pdf {
        head.truncate(15);
    }
    let mut tail = vec![];
    if !pdf {
        let mut at = markdown.len() - py::tail(markdown, closing_chars).len();
        while let Some(m) = LINE.search_from(markdown, at) {
            at = m.end();
            tail.push(m);
        }
    }
    let mut out = vec![];
    let (text, marked) = unmark(title);
    if marked {
        out.push((-1, text, true));
    }
    let last = tail.len().saturating_sub(16);
    for (opening_edge, lines) in [(true, &head[..]), (false, &tail[last..])] {
        for m in lines {
            let (text, marked) = unmark(m.all());
            if marked && (m.end() == markdown.len() || markdown.as_bytes().get(m.end()) == Some(&b'\n')) {
                out.push((m.start() as i64, text, opening_edge));
            }
        }
    }
    out
}

/// `PageDatelines.opening`
pub fn opening(doc: &Doc) -> Cow<'_, str> {
    if doc.content_type != "pdf" {
        return Cow::Borrowed(py::head(&doc.markdown, EDGE));
    }
    if doc.meta("pdf_first_page").unwrap_or("1") != "1" {
        return Cow::Borrowed("");
    }
    // Printed timetables often state the edition below the first table, before the next page.
    let text = py::head(&doc.markdown, PDF_OPENING_CHARS as usize);
    let breaks = PDF_PAGE.each(text);
    Cow::Borrowed(match breaks.first() {
        None => text,
        Some(first) => &text[first.end()..breaks.get(1).map_or(text.len(), |b| b.start())],
    })
}

/// `PageDatelines.owned_fields`; `footer` holds a position in characters.
pub fn owned_fields(doc: &Doc, footer: Option<&(usize, String)>) -> R<Vec<Stated>> {
    let corroborates = |line: &str, kind: &str, key: &str| -> R<bool> {
        if line.is_empty() {
            return Ok(false);
        }
        let Some(meta) = parse_when(doc.meta(key).unwrap_or(""))? else { return Ok(false) };
        Ok(labelled(line, true, false)?.is_some_and(|s| s.stated.kind == kind && s.stated.period.label == meta.day()))
    };
    let read = |fields: HashMap<i64, String>, page_footer: bool, out: &mut Vec<Stated>| -> R<()> {
        if !fields.is_empty() {
            for (pos, _, own) in date_fields("", &doc.markdown, false, page_footer) {
                if let Some(line) = fields.get(&pos).filter(|_| own) {
                    out.extend(labelled(line, true, false)?);
                }
            }
        }
        Ok(())
    };
    let mut out = vec![];
    let opening = owned_edge_lines(doc, EDGE, corroborates)?;
    // A verified page footer can follow related links, but examples and other
    // records still cannot supply its date.
    read(opening, false, &mut out)?;
    let footer = footer.map(|(pos, line)| (py::head(&doc.markdown, *pos).len() as i64, line.clone()));
    read(footer.into_iter().collect(), true, &mut out)?;
    Ok(out)
}

pub fn body_confirms_revision(doc: &Doc, day: &str) -> R<bool> {
    for text in body_update_fields(&doc.markdown, &OTHER_SECTION) {
        if labelled(text.as_str(), false, false)?.is_some_and(|f| f.stated.kind == "Updated" && f.stated.period.label == day) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// The line `^\[author\]\(url\)(?: \(\[@name\]\(url\)\))?$`.
fn profile(line: &str, author: &str) -> bool {
    fn url(rest: &str) -> Option<&str> {
        let end = rest.find(|c: char| c == '(' || c == ')' || py::space(c))?;
        (end > 0).then(|| rest[end..].strip_prefix(')'))?
    }
    let Some(rest) = line.strip_prefix('[').and_then(|r| r.strip_prefix(author)).and_then(|r| r.strip_prefix("](")).and_then(url) else {
        return false;
    };
    if rest.is_empty() {
        return true;
    }
    let Some(rest) = rest.strip_prefix(" ([@") else { return false };
    let Some(end) = rest.find(']') else { return false };
    end > 0 && rest[end..].strip_prefix("](").and_then(url) == Some(")")
}

/// Two dates in a byline can disambiguate the calendar day of a near-midnight revision.
pub fn byline_revision(doc: &Doc) -> R<Option<When>> {
    if doc.content_type != "html" {
        return Ok(None);
    }
    let whole = opening(doc);
    if !whole.contains(r"\|") {
        return Ok(None);
    }
    let published = parse_when(doc.meta("published_time").unwrap_or(""))?;
    let modified = parse_when(doc.meta("modified_time").unwrap_or(""))?;
    let (Some(published), Some(modified)) = (published, modified) else { return Ok(None) };
    let mut text: &str = &whole;
    if text.len() < doc.markdown.len() && doc.markdown.as_bytes()[text.len()] != b'\n' {
        text = py::rpartition(text, "\n").0;
    }
    // An author profile and optional handle preceding the dates are the page's byline.
    let mut text = Cow::Borrowed(text);
    if let Some(author) = doc.meta("author").filter(|a| !a.is_empty()) {
        if author.contains('\n') {
            return Err(Fail::Python("an author name with a line break"));
        }
        text = Cow::Owned(text.split('\n').map(|l| if profile(l, author) { "Author" } else { l }).collect::<Vec<_>>().join("\n"));
    }
    let mut revisions: Vec<Period> = vec![];
    for (_, line, own) in date_fields("", &text, true, false) {
        let fields: Vec<&str> = line.split(r"\|").collect();
        if !own || fields.len() < 2 || calendar(py::strip(fields[0]))? != calendar(published.day())? {
            continue;
        }
        if let Some(revision) = labelled(py::strip(fields[1]), true, false)?.filter(|r| r.stated.kind == "Updated") {
            if !revisions.contains(&revision.stated.period) {
                revisions.push(revision.stated.period);
            }
        }
    }
    if let [day] = &revisions[..] {
        if day.first == day.last {
            if let Some(visible) = parse_when(&day.label)? {
                if visible.overlaps(&modified) && py::chars(modified.day()) == 10 && published.day() <= day.label.as_str() {
                    return Ok(Some(visible));
                }
            }
        }
    }
    Ok(None)
}

pub fn with_marked_dates(doc: &Doc, dates: Vec<Stated>) -> R<Vec<Stated>> {
    let mut found: Vec<(String, Stated)> = vec![];
    for d in &dates {
        match found.iter_mut().find(|f| f.0 == d.stated.kind) {
            Some(f) => f.1 = d.clone(),
            None => found.push((d.stated.kind.clone(), d.clone())),
        }
    }
    let has = |found: &[(String, Stated)], kind: &str| found.iter().any(|f| f.0 == kind);
    let title = doc.title.as_deref().unwrap_or("");
    let opening = opening(doc);
    let pdf = doc.content_type == "pdf";
    let markdown: &str = if pdf { &opening } else { &doc.markdown };
    let mut candidates: HashMap<i64, Stated> = HashMap::new();
    for (pos, line, head) in marked_edges(title, markdown, &opening, EDGE, pdf) {
        if let Some(s) = labelled(&line, true, false)? {
            if !has(&found, &s.stated.kind) && (head || s.stated.kind != "Effective") {
                candidates.insert(pos, s);
            }
        }
    }
    if candidates.is_empty() {
        return Ok(dates);
    }
    let mut seen: HashMap<String, Vec<Period>> = HashMap::new();
    let mut eligible: HashMap<String, Stated> = HashMap::new();
    for (pos, line, own) in date_fields(title, markdown, true, false) {
        let stated = match candidates.get(&pos) {
            Some(s) => Some(s.clone()),
            None => labelled(&line, false, false)?,
        };
        if let Some(s) = stated {
            let periods = seen.entry(s.stated.kind.clone()).or_default();
            if !periods.contains(&s.stated.period) {
                periods.push(s.stated.period.clone());
            }
            if own && candidates.contains_key(&pos) {
                eligible.insert(s.stated.kind.clone(), s);
            }
        }
    }
    for kind in ["Published", "Updated", "Effective"] {
        let Some(added) = eligible.get(kind).filter(|_| seen[kind].len() == 1) else { continue };
        if kind != "Effective" {
            let today = crate::when::DateTime::parse(&doc.fetched_at).and_then(|d| d.date.plus(1));
            let next_day = today.ok_or(Fail::Python("a fetch time this port cannot read"))?;
            let first = added.stated.period.first;
            if i64::from(first.year) < EARLIEST_YEAR || first > next_day {
                continue;
            }
        }
        // Supplemental publication and revision dates cannot displace an established reading.
        let pick = |key: &str| if key == kind { Some(added) } else { found.iter().find(|f| f.0 == key).map(|f| &f.1) };
        if chronological(pick("Published").map(|s| &s.stated), pick("Updated").map(|s| &s.stated)) {
            let added = added.clone();
            match found.iter_mut().find(|f| f.0 == kind) {
                Some(f) => f.1 = added,
                None => found.push((kind.into(), added)),
            }
        }
    }
    Ok(["Published", "Updated", "Effective", "Period", "Year ended"]
        .iter()
        .filter_map(|k| found.iter().find(|f| f.0 == *k).map(|f| f.1.clone()))
        .collect())
}
