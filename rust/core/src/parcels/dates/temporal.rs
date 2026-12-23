//! `temporal`, `temporal_projection` and the saved form of `text.period_text`.
use std::sync::LazyLock;

use super::text_dates::{on_read_day, parse_when, plausible};
use crate::data::temporal::{CLOSING_LINES, OPENING_CHARS};
use crate::fail::{Fail, R};
use crate::joint::json::{J, loads};
use crate::joint::text_dates::{When, month_number};
use crate::joint::text_page_date_context::{article_heading, byline_author, navigation_sections};
use crate::joint::text_period_text::{Period, StatedPeriod};
use crate::page::Doc;
use crate::parcels::datelines::{self, Stated};
use crate::patterns::temporal::{DATE_TOKEN, DOCUMENT_DATES_1, LINE_DATES_1, LINK_TARGET, PERMALINK_DAY_1, STATED_YEAR, YEAR_ENDED};
use crate::py;
use crate::url::urlsplit;
use crate::value::V;
use crate::when::{Date, DateTime, month_days};

const OPENING: usize = OPENING_CHARS as usize;

pub fn call(name: &str, a: &V) -> Option<R<V>> {
    Some(match name {
        "temporal.stated_period" => stated_period(a.get("value").str()).map(V::from),
        "temporal.document_dates" => full(a.get("doc")).and_then(|d| document_dates(&d)).map(|d| V::List(d.into_iter().map(V::from).collect())),
        "temporal.page_timestamp" => full(a.get("doc")).and_then(|d| page_timestamp(&d.doc, a.get("key").str())).map(V::from),
        "temporal_projection.with_main_dates" => with_main_dates(a.get("full"), a.get("main")),
        "text_period_text.encode_dates" => Ok(encode_dates(&a.get("dates").list().iter().map(Stated::from).collect::<Vec<_>>()).into()),
        "text_period_text.saved_dates" => saved_dates(a.get("value").str()).map(|d| d.map(|d| V::List(d.into_iter().map(V::from).collect())).into()),
        _ => return None,
    })
}

/// A `Document` with what `page::Doc` leaves out.
struct Full {
    doc: Doc,
    url: String,
    ok: bool,
}
fn full(v: &V) -> R<Full> {
    Ok(Full { doc: Doc::from(v), url: v.get("url").str().into(), ok: matches!(v.get("status"), V::Str(s) if s == "ok") })
}

/// `year_first(year, month, day)` of the patterns `_YEAR`, `_MONTH` and `_DAY`, the only ones it is made with.
pub fn year_first() -> &'static fancy_regex::Regex {
    static MADE: LazyLock<fancy_regex::Regex> = LazyLock::new(|| {
        let month = "(?:[Jj][Aa][Nn](?:[Uu][Aa][Rr][Yy])?|[Ff][Ee][Bb](?:[Rr][Uu][Aa][Rr][Yy])?|[Mm][Aa][Rr](?:[Cc][Hh])?\
                     |[Aa][Pp][Rr](?:[Ii\u{130}\u{131}][Ll])?|[Mm][Aa][Yy]|[Jj][Uu][Nn](?:[Ee])?|[Jj][Uu][Ll](?:[Yy])?|[Aa][Uu][Gg](?:[Uu][Ss\u{17f}][Tt])?\
                     |[Ss\u{17f}][Ee][Pp](?:[Tt](?:[Ee][Mm][Bb][Ee][Rr])?)?|[Oo][Cc][Tt](?:[Oo][Bb][Ee][Rr])?|[Nn][Oo][Vv](?:[Ee][Mm][Bb][Ee][Rr])?\
                     |[Dd][Ee][Cc](?:[Ee][Mm][Bb][Ee][Rr])?)";
        let space = r"[\s\x1c-\x1f]";
        let made = format!(r"\A(?:19|20)[0-9]{{2}}{space}+{month}\.?(?:{space}+[0-9]{{1,2}}(?![:\p{{Nd}}]))?(?![\p{{L}}\p{{N}}_]|[./-]\p{{Nd}})");
        crate::re::dynamic(&made)
    });
    &MADE
}

fn named_date(value: &str) -> String {
    let value = value.replace(',', " ").replace('.', "");
    let mut parts: Vec<&str> = py::split(&value).collect();
    let decimal = |s: &str| !s.is_empty() && py::every(s, py::decimal);
    if !(2..=3).contains(&parts.len()) || py::chars(parts[parts.len() - 1]) != 4 || !decimal(parts[parts.len() - 1]) {
        return String::new();
    }
    if decimal(parts[0]) && parts.len() == 3 {
        parts.swap(0, 1);
    }
    let Some(month) = month_number(parts[0]) else { return String::new() };
    if parts.len() == 3 && !decimal(parts[1]) {
        return String::new();
    }
    let day = match parts.len() {
        3 => match py::int(parts[1]) {
            Some(d) => format!("-{d:02}"),
            // A number too long to read states no day of any month.
            None => return String::new(),
        },
        _ => String::new(),
    };
    format!("{}-{month:02}{day}", parts[parts.len() - 1])
}

/// Reads a stated date as a period: `temporal._calendar`.
pub fn calendar(value: &str) -> R<Option<Period>> {
    let mut when = parse_when(value)?;
    if when.is_none() {
        when = parse_when(&named_date(value))?;
    }
    let Some(when) = when else { return Ok(None) };
    let label = when.day().to_string();
    let odd = || Fail::Python("a stated date that is no date");
    let values: Vec<i64> = label.split('-').map(|p| py::int(p).ok_or_else(odd)).collect::<R<_>>()?;
    let day = |y: i64, m: i64, d: i64| Date::new(y, m, d).ok_or_else(odd);
    let year = values[0];
    let (first, last) = match values.len() {
        1 => (day(year, 1, 1)?, day(year, 12, 31)?),
        2 => (day(year, values[1], 1)?, day(year, values[1], month_days(year as i32, values[1] as u32).into())?),
        _ => {
            let d = Date::parse(&label).ok_or_else(odd)?;
            (d, d)
        }
    };
    Ok(Some(Period { first, last, label }))
}

/// The calendar period a bare date string states, such as a search engine's publishedDate.
pub fn stated_period(value: &str) -> R<Option<Period>> {
    calendar(value)
}

pub fn span(first: &str, last: &str) -> R<Option<Period>> {
    let (start, end) = (calendar(first)?, calendar(last)?);
    Ok(match (start, end) {
        (Some(s), Some(e)) if s.first <= e.last => Some(Period { first: s.first, last: e.last, label: format!("{} to {}", s.label, e.label) }),
        _ => None,
    })
}

fn stated(kind: &str, period: Period, bounded: bool) -> Stated {
    Stated { stated: StatedPeriod { kind: kind.into(), period, bounded, explicit: true }, precise: None }
}

/// Dates under the keys of the Python dict, in the order they were first set.
type Dict = Vec<(String, Stated)>;
fn get<'a>(found: &'a Dict, key: &str) -> Option<&'a Stated> {
    found.iter().find(|f| f.0 == key).map(|f| &f.1)
}
fn set_default(found: &mut Dict, key: &str, value: Stated) {
    if get(found, key).is_none() {
        found.push((key.into(), value));
    }
}
fn set(found: &mut Dict, key: &str, value: Stated) {
    match found.iter_mut().find(|f| f.0 == key) {
        Some(f) => f.1 = value,
        None => found.push((key.into(), value)),
    }
}

fn named_period(text: &str) -> R<Option<Stated>> {
    if let Some(m) = STATED_YEAR.search(text) {
        return Ok(calendar(m.at(1))?.map(|p| stated("Period", p, true)));
    }
    if let Some(m) = YEAR_ENDED.search(text) {
        if let Some(period) = calendar(m.at(1))? {
            return Ok(Some(stated("Year ended", period, true)));
        }
    }
    Ok(None)
}

fn field_line(raw: &str) -> String {
    py::strip_of(raw, " #*_\t").replace("**", "")
}

fn line_dates(title: &str, opening: &str, pdf: bool, established: bool) -> R<Dict> {
    let mut found = Dict::new();
    let opening = if pdf { opening } else { py::head(opening, OPENING) };
    let lines = std::iter::once(title).chain(py::lines(opening).into_iter().filter(|l| !py::strip(l).is_empty()));
    for (index, raw) in lines.take(if pdf { usize::MAX } else { 16 }).enumerate() {
        let line = field_line(raw);
        if line.starts_with('|') {
            continue;
        }
        if let Some(s) = datelines::labelled(&line, false, established)? {
            let kind = s.stated.kind.clone();
            set_default(&mut found, &kind, s);
        }
        if index == 0 || LINE_DATES_1.starts(&line).is_some() {
            if let Some(s) = named_period(&line)? {
                set_default(&mut found, "Period", s);
            }
        }
    }
    Ok(found)
}

pub fn permalink_day(url: &str) -> R<Option<Period>> {
    // A day in a publisher's article path can corroborate a dateline, never establish one.
    let Some(parts) = urlsplit(url)? else { return Ok(None) };
    match PERMALINK_DAY_1.search(&parts.path) {
        Some(m) => calendar(&format!("{}-{}-{}", m.at(1), m.at(2), m.at(3))),
        None => Ok(None),
    }
}

/// The lines of `s.splitlines(keepends=True)`.
pub fn lines_kept(s: &str) -> Vec<&str> {
    let at = |l: &str| l.as_ptr() as usize - s.as_ptr() as usize;
    let starts: Vec<usize> = py::lines(s).into_iter().map(at).collect();
    (0..starts.len()).map(|i| &s[starts[i]..starts.get(i + 1).copied().unwrap_or(s.len())]).collect()
}

fn without_event_datelines(doc: &Doc) -> Doc {
    // Stripping markup can turn an event clock into a plain "Published: <date>" line.
    // Exclude its occurrences only from the date reader; keep independently stated dates.
    let Some(fields) = doc.meta("event_datelines").filter(|f| !f.is_empty()) else { return doc.clone() };
    let mut remaining = py::lines(fields);
    let mut markdown = String::with_capacity(doc.markdown.len());
    for line in lines_kept(&doc.markdown) {
        let plain = py::squash(&line.replace("**", ""));
        match remaining.iter().position(|r| *r == plain) {
            Some(i) => {
                remaining.remove(i);
                markdown.push('\n');
            }
            None => markdown.push_str(line),
        }
    }
    let meta = doc.meta.iter().filter(|m| m.0 != "event_datelines").cloned().collect();
    Doc { markdown, meta, ..doc.clone() }
}

fn fetched(doc: &Doc) -> R<DateTime> {
    DateTime::parse(&doc.fetched_at).filter(|d| d.date.year < 9999).ok_or(Fail::Python("a fetch time this port cannot read"))
}

fn document_dates(page: &Full) -> R<Vec<Stated>> {
    if !page.ok {
        return Ok(vec![]);
    }
    if let Some(saved) = page.doc.meta("main_datelines") {
        if let Some(dates) = saved_dates(saved)? {
            return Ok(dates);
        }
    }
    let mut doc = without_event_datelines(&page.doc);
    let mut footer = None;
    if doc.content_type == "html" {
        let title = doc.title.as_deref().unwrap_or("");
        let (text, found) = datelines::date_context(&doc.markdown, OPENING, title, (&page.url, &doc.final_url))?;
        footer = found;
        doc.markdown = text;
    }
    let original = doc.clone();
    if doc.content_type == "html" {
        doc.markdown = datelines::page_date_text(&doc, OPENING)?;
    }
    let dates = dates_of(&doc, &original, footer)?;
    if dates.iter().any(|d| d.stated.kind == "Published") {
        return datelines::with_marked_dates(&original, dates);
    }
    let Some(day) = permalink_day(&doc.final_url)? else { return datelines::with_marked_dates(&original, dates) };
    // Some articles put the byline just outside the main text. Require the article
    // heading, a byline immediately beneath it, and the same day in the landed URL.
    let lines: Vec<&str> = py::lines(py::head(&doc.markdown, OPENING)).into_iter().map(py::strip).filter(|l| !l.is_empty()).collect();
    let mut dates = dates;
    for pair in lines.windows(2) {
        let Some(heading) = DOCUMENT_DATES_1.whole(pair[0]) else { continue };
        if !article_heading(heading.at(1), &doc) {
            continue;
        }
        let (raw, separator, author) = py::partition(pair[1], " \u{b7} ");
        if separator && byline_author(author, &doc) && calendar(raw)?.as_ref() == Some(&day) {
            dates.insert(0, stated("Published", day, false));
            break;
        }
    }
    datelines::with_marked_dates(&original, dates)
}

/// Labelled dates in a page's closing lines ("About this page", "Updated: ...").
fn closing_dates(markdown: &str) -> R<Dict> {
    let lines: Vec<&str> = py::lines(py::tail(markdown, OPENING)).into_iter().filter(|l| !py::strip(l).is_empty()).collect();
    let mut found = Dict::new();
    for raw in &lines[lines.len().saturating_sub(CLOSING_LINES as usize)..] {
        let line = field_line(raw);
        // The latest of "Updated" and "Reviewed" is the page's own last date.
        if let Some(s) = datelines::labelled(&line, false, true)? {
            if s.stated.kind != "Effective" && get(&found, &s.stated.kind).is_none_or(|o| o.stated.period.first < s.stated.period.first) {
                let kind = s.stated.kind.clone();
                set(&mut found, &kind, s);
            }
        }
    }
    Ok(found)
}

pub fn page_timestamp(doc: &Doc, key: &str) -> R<Option<When>> {
    let Some(when) = parse_when(doc.meta(key).unwrap_or(""))? else { return Ok(None) };
    let fetched_at = fetched(doc)?;
    if !plausible(&when, fetched_at) {
        return Ok(None);
    }
    if doc.content_type != "html" {
        return Ok(Some(when));
    }
    let root = urlsplit(&doc.final_url)?.is_some_and(|a| (a.path.is_empty() || a.path == "/") && a.query.is_empty() && a.fragment.is_empty());
    let update = key == "modified_time";
    let read_day = on_read_day(&when, fetched_at)?;
    let doc = without_event_datelines(doc);
    if update && read_day && datelines::body_confirms_revision(&doc, when.day())? {
        return Ok(Some(when));
    }
    if root && navigation_sections(&doc.markdown) {
        return Ok(None);
    }
    if (!update && !root) || !read_day {
        return Ok(Some(when));
    }
    Ok(datelines::byline_matches_day(&doc, when.day(), OPENING, calendar, update)?.then_some(when))
}

/// The page's own labelled dates, then trusted metadata for what the page does not state.
fn dates_of(doc: &Doc, original: &Doc, footer: Option<(usize, String)>) -> R<Vec<Stated>> {
    let pdf = doc.content_type == "pdf";
    let html = doc.content_type == "html";
    let mut found = line_dates(doc.title.as_deref().unwrap_or(""), &datelines::opening(doc), pdf, true)?;
    if !pdf {
        // An unlabelled date heading can date the subject (a hearing, a rate table).
        for (kind, s) in closing_dates(&doc.markdown)? {
            set_default(&mut found, &kind, s);
        }
    }
    let fetched_at = fetched(doc)?;
    let today = fetched_at.date;
    let next_day = today.plus(1).ok_or(Fail::Python("a fetch time this port cannot read"))?;
    if html {
        for s in datelines::owned_fields(original, footer.as_ref())? {
            let kind = s.stated.kind.clone();
            set_default(&mut found, &kind, s);
        }
        let title = original.title.as_deref().unwrap_or("");
        let release = datelines::release_dateline(&original.final_url, title, &original.markdown, OPENING)?;
        if let Some(period) = calendar(&release)? {
            if period.first <= next_day {
                set_default(&mut found, "Published", stated("Published", period, false));
            }
        }
        for (kind, key) in [("Published", "visible_published"), ("Updated", "visible_updated")] {
            if let Some(period) = calendar(doc.meta(key).unwrap_or(""))? {
                set_default(&mut found, kind, stated(kind, period, false));
            }
        }
    }
    let stated_kinds: Vec<String> = found.iter().map(|f| f.0.clone()).collect();
    let original_fetched = fetched(original)?;
    for (key, kind) in [("published_time", "Published"), ("modified_time", "Updated")] {
        let mut when = if kind == "Updated" { datelines::byline_revision(original)? } else { None };
        if when.is_none() {
            when = page_timestamp(original, key)?;
        }
        match when.filter(|w| plausible(w, fetched_at)) {
            Some(when) => {
                let period = calendar(when.day())?;
                let already = stated_kinds.iter().any(|k| k == kind);
                // A release already past at fetch time can contradict metadata (Kubernetes).
                // A future conference or support deadline says nothing about the page's age.
                if let Some(p) = &period {
                    // A read-day HTML revision already has independent backing in the article.
                    if kind == "Updated" && !already && !(html && on_read_day(&when, original_fetched)?) && later_text_date(&doc.markdown, p.last, today)? {
                        continue;
                    }
                }
                if let Some(period) = period {
                    let apart_from_page = already && get(&found, kind).is_some_and(|page| apart(&page.stated.period, &period));
                    if !apart_from_page {
                        set(&mut found, kind, stated(kind, period, false));
                    }
                }
            }
            None => {
                if get(&found, kind).is_some_and(|f| today.ordinal() < f.stated.period.first.ordinal() - 1) {
                    found.retain(|f| f.0 != kind);
                }
            }
        }
    }
    datelines::resolve(found, today)
}

fn later_text_date(markdown: &str, after: Date, through: Date) -> R<bool> {
    let visible = LINK_TARGET.put(markdown, " ");
    for m in DATE_TOKEN.each(&visible) {
        if let Some(p) = calendar(m.all())? {
            if after < p.first && p.last <= through {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

fn apart(page: &Period, meta: &Period) -> bool {
    (page.first.ordinal() - meta.first.ordinal()).abs() > 1
}

pub fn with_main_dates(full_value: &V, main_value: &V) -> R<V> {
    let (all, main) = (full(full_value)?, full(main_value)?);
    let encoded = encode_dates(&document_dates(&main)?);
    let V::Rec(name, held) = full_value else { return Err(Fail::Python("a document that is no record")) };
    let V::Map(meta) = full_value.get("meta") else { return Err(Fail::Python("a document without metadata")) };
    let mut meta = meta.clone();
    let mut put = |key: &str, value: String| {
        match meta.iter_mut().find(|(k, _)| matches!(k, V::Str(s) if s == key)) {
            Some(m) => m.1 = V::Str(value),
            None => meta.push((V::Str(key.into()), V::Str(value))),
        }
    };
    put("main_datelines", encoded);
    // The masthead can change whether a raw modification stamp can veto a window decision.
    let modified = page_timestamp(&main.doc, "modified_time")?;
    if modified != page_timestamp(&all.doc, "modified_time")? {
        put("main_window_modified", modified.map_or_else(String::new, |m| m.text));
    }
    let held = held.iter().map(|(k, v)| (k.clone(), if k == "meta" { V::Map(meta.clone()) } else { v.clone() })).collect();
    Ok(V::Rec(name.clone(), held))
}

/// A text as pydantic writes it in JSON.
fn json_text(text: &str, out: &mut String) {
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if c < ' ' => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
}

pub fn encode_dates(dates: &[Stated]) -> String {
    let mut out = String::from("[");
    for (i, d) in dates.iter().enumerate() {
        let s = &d.stated;
        out.push_str(if i == 0 { "{\"kind\":" } else { ",{\"kind\":" });
        json_text(&s.kind, &mut out);
        out.push_str(&format!(",\"period\":{{\"first\":\"{}\",\"last\":\"{}\",\"label\":", s.period.first.iso(), s.period.last.iso()));
        json_text(&s.period.label, &mut out);
        out.push_str(&format!("}},\"bounded\":{},\"explicit\":{}}}", s.bounded, s.explicit));
    }
    out.push(']');
    out
}

/// None where pydantic refuses the text. Forms it would convert (a number for a date) are left to Python.
pub fn saved_dates(value: &str) -> R<Option<Vec<Stated>>> {
    let Some(read) = loads(value)? else { return Ok(None) };
    let J::List(items) = &read else { return Ok(None) };
    let odd = Fail::Python("saved dates in an unusual form");
    let mut out = vec![];
    for item in items {
        if !item.is_map() {
            return Ok(None);
        }
        let (Some(kind), Some(period)) = (item.get("kind"), item.get("period")) else { return Ok(None) };
        let (Some(first), Some(last), Some(label)) = (period.get("first"), period.get("last"), period.get("label")) else {
            return Err(odd);
        };
        let (Some(kind), Some(label)) = (kind.str(), label.str()) else { return Ok(None) };
        let date = |v: &J| v.str().and_then(Date::parse).ok_or(odd.clone());
        let flag = |name: &str| match item.get(name) {
            None => Ok(true),
            Some(J::Bool(b)) => Ok(*b),
            Some(_) => Err(odd.clone()),
        };
        let period = Period { first: date(first)?, last: date(last)?, label: label.into() };
        out.push(Stated { stated: StatedPeriod { kind: kind.into(), period, bounded: flag("bounded")?, explicit: flag("explicit")? }, precise: None });
    }
    Ok(Some(out))
}
