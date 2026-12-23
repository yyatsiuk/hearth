//! `engine.extract.posting.text`.
use crate::data::posting_text::{HEAD_LINES, MAX_STATEMENTS, PROSE, STATEMENT_CHARS};
use crate::fail::{Fail, R};
use crate::parcels::place::Line;
use crate::patterns::posting_text::{AMOUNT_LINE, CHIP, CHIPS_1, EXPIRED, OPEN, OTHER_JOBS, PAY_WORDS, RELATIVE, SENTENCE, STATED};
use crate::py::{chars, fold, head, lower, strip};
use crate::value::V;
use crate::when::Date;
use std::collections::HashSet;

#[derive(Clone, PartialEq)]
pub struct Chip {
    pub text: String,
    pub estimate: bool,
}
impl From<Chip> for V {
    fn from(c: Chip) -> V {
        V::rec("Chip", vec![("text", c.text.into()), ("estimate", c.estimate.into())])
    }
}
pub struct PageText {
    pub title: String,
    /// The lines under the posting's heading, before its description.
    head: Vec<String>,
    /// The posting's own lines, before any section about other jobs.
    own: Vec<String>,
    /// The page's first lines, where a site says a posting expired.
    first: Vec<String>,
}
impl From<PageText> for V {
    fn from(p: PageText) -> V {
        V::rec("PageText", vec![("title", p.title.into()), ("head", p.head.into()), ("own", p.own.into()), ("first", p.first.into())])
    }
}
fn texts(v: &V) -> Vec<String> {
    v.strs().into_iter().map(str::to_string).collect()
}
fn page_of(v: &V) -> PageText {
    PageText { title: v.get("title").str().into(), head: texts(v.get("head")), own: texts(v.get("own")), first: texts(v.get("first")) }
}
fn lines_of(v: &V) -> Vec<Line> {
    v.list().iter().map(|l| Line { text: l.get("text").str().into(), heading: l.get("heading").bool(), section: l.get("section").str().into() }).collect()
}
pub fn call(name: &str, a: &V) -> Option<R<V>> {
    Some(Ok(match name {
        "posting_text.page_text" => page_text(&lines_of(a.get("lines")), a.get("title").str()).map_or(V::None, V::from),
        "posting_text.chips" => chips(&page_of(a.get("text"))).into(),
        "posting_text.statements" => {
            let V::Set(shown) = a.get("shown") else { return None };
            let shown = shown.iter().map(|s| s.str().to_string()).collect();
            statements(&page_of(a.get("text")), &shown).into()
        }
        "posting_text.expired" => expired(&page_of(a.get("text"))).into(),
        "posting_text.relative_posted" => return Some(relative_posted(&page_of(a.get("text")), Date::from(a.get("read"))).map(V::from)),
        "posting_text.open_dates" => open_dates(&lines_of(a.get("lines"))).map_or(V::None, |(a, b)| V::List(vec![a.into(), b.into()])),
        _ => return None,
    }))
}
/// The posting's own part of the page, found by its heading.
pub fn page_text(lines: &[Line], title: &str) -> Option<PageText> {
    let key = fold(title);
    let at = lines.iter().position(|l| l.heading && fold(&l.text) == key).or_else(|| lines.iter().position(|l| l.heading))?;
    let end = (at + 1..lines.len()).find(|&i| lines[i].heading && OTHER_JOBS.is(&lines[i].text)).unwrap_or(lines.len());
    let own = &lines[at + 1..end];
    let head = own.iter().take(HEAD_LINES as usize).take_while(|l| chars(&l.text) <= PROSE as usize).map(|l| l.text.clone()).collect();
    let first = lines[(at + 1).saturating_sub(12)..=at].iter().map(|l| l.text.clone()).collect();
    Some(PageText { title: lines[at].text.clone(), head, own: own.iter().map(|l| l.text.clone()).collect(), first })
}
/// Pay lines in the head block ("250K-280K Annually").
pub fn chips(text: &PageText) -> Vec<Chip> {
    let mut found = vec![];
    for (i, line) in text.head.iter().enumerate() {
        if CHIP.starts(line).is_none() || chars(line) > 80 {
            continue;
        }
        let before = if i > 0 { text.head[i - 1].as_str() } else { "" };
        found.push(Chip { text: line.clone(), estimate: CHIPS_1.is(&format!("{line} {before}")) });
    }
    found
}
/// A pay label and the amount on the line below it.
fn labelled_values(lines: &[String]) -> Vec<String> {
    let pay = |w: &[String]| chars(&w[0]) <= 60 && w[0].ends_with(':') && PAY_WORDS.is(&w[0]) && chars(&w[1]) <= 80 && AMOUNT_LINE.is(&w[1]);
    lines.windows(2).filter(|w| pay(w)).map(|w| format!("{} {}", w[0], w[1])).collect()
}
/// Sentences of the posting that state a pay range or a ceiling, each as written, and how many more there are.
pub fn statements(text: &PageText, shown: &HashSet<String>) -> (Vec<String>, usize) {
    let mut found: Vec<String> = labelled_values(&text.own).into_iter().filter(|v| !shown.contains(v)).collect();
    for line in &text.own {
        for part in SENTENCE.split(line).into_iter().flatten() {
            let sentence = strip(part);
            if shown.contains(sentence) || !(STATED.is(sentence) && PAY_WORDS.is(sentence)) {
                continue;
            }
            let mut sentence = sentence.to_string();
            if chars(&sentence) > STATEMENT_CHARS as usize {
                let cut = head(&sentence, STATEMENT_CHARS as usize - 1);
                sentence = format!("{}\u{2026}", cut.rsplit_once(' ').map_or(cut, |c| c.0));
            }
            if !found.contains(&sentence) {
                found.push(sentence);
            }
        }
    }
    let more = found.len().saturating_sub(MAX_STATEMENTS as usize);
    found.truncate(MAX_STATEMENTS as usize);
    (found, more)
}
/// The page's own words that the posting expired or closed, first sentence only.
pub fn expired(text: &PageText) -> String {
    for line in text.first.iter().chain(&text.head) {
        if let Some(m) = EXPIRED.search(line) {
            let start = line[..m.start()].rfind('.').map_or(0, |p| p + 1);
            let end = line[m.end()..].find('.').map_or(line.len(), |p| m.end() + p + 1);
            return strip(&line[start..end]).to_string();
        }
    }
    String::new()
}
/// A "Posted 6 Days Ago" label, and its date counted back from the read's own date.
pub fn relative_posted(text: &PageText, read: Date) -> R<(String, Option<Date>)> {
    let far = Fail::Python("a posting age beyond the calendar");
    for line in &text.head {
        let Some(m) = RELATIVE.search(line) else { continue };
        let label = m.all().to_string();
        let back = if let Some(word) = m.name("word").filter(|w| !w.is_empty()) {
            i64::from(lower(word) == "yesterday")
        } else {
            let n = m.name("n").unwrap_or("");
            let count = if matches!(lower(n).as_ref(), "a" | "an" | "one") { 1 } else { crate::py::int(n).filter(|c| *c < 100_000_000).ok_or_else(|| far.clone())? };
            match lower(m.name("unit").unwrap_or("")).as_ref() {
                "week" => count * 7,
                "day" => count,
                _ => 0,
            }
        };
        return Ok((label, Some(read.plus(-back).ok_or(far)?)));
    }
    Ok((String::new(), None))
}
/// An "Open 11/24/2026 to 12/01/2026" line, as two dates.
pub fn open_dates(lines: &[Line]) -> Option<(String, String)> {
    lines.iter().find_map(|l| OPEN.starts(&l.text).map(|m| (m.at(1).to_string(), m.at(2).to_string())))
}
