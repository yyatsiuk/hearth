//! `engine.extract.place.closures`: dated hours and closures as the page's text writes them.
use super::Line;
use crate::data::place_closures::{LINE_CHARS, MAX_CHARS, MAX_STATEMENTS};
use crate::patterns::place_closures::{BARE, CLOSURE_SECTION, DATE, HOLIDAY, HOURS_SECTION, STATE, TODAY_SECTION, WEEKDAY_START};
use crate::py;

fn short(text: &str) -> bool {
    py::chars(text) as i64 <= LINE_CHARS
}

fn dated(text: &str) -> bool {
    HOLIDAY.is(text) || DATE.is(text)
}

fn today(text: &str) -> bool {
    py::lower(text).starts_with("today")
}

pub fn joined(parts: &[&str]) -> String {
    let mut text = parts[0].to_string();
    for part in &parts[1..] {
        text.push_str(if text.ends_with(':') { " " } else { " \u{b7} " });
        text.push_str(part);
    }
    py::head(&text, MAX_CHARS as usize).to_string()
}

/// Line i and the short lines after it that continue its statement.
pub fn run(lines: &[Line], i: usize, whole: bool) -> Vec<&str> {
    let first = &lines[i];
    let mut parts = vec![first.text.as_str()];
    let mut named = HOLIDAY.is(&first.text);
    for later in lines.iter().skip(i + 1).take(if whole { 7 } else { 2 }) {
        let text = later.text.as_str();
        if later.heading || later.section != first.section || !short(text) {
            break;
        }
        let next_day = WEEKDAY_START.starts(text).is_some() && !DATE.is(text);
        if !whole && (next_day || today(text)) {
            break; // the next day's own line ("Thu., Nov. 26" is today's date, not a day)
        }
        // "Christmas Eve:" after "Thanksgiving Day: Closed" starts the next statement.
        if text.ends_with(':') || (named && whole && HOLIDAY.is(text)) {
            break;
        }
        if !(dated(text) || STATE.is(text)) {
            break;
        }
        parts.push(text);
        named = named || HOLIDAY.is(text);
    }
    parts
}

pub fn statements(lines: &[Line]) -> Vec<(String, String)> {
    let mut out = vec![];
    let mut i = 0;
    while i < lines.len() {
        let line = &lines[i];
        let section = line.section.as_str();
        let whole = CLOSURE_SECTION.is(section) || TODAY_SECTION.is(section);
        // A closure's own name over its date ("Cesar Chavez Day" / "Wednesday, March 31").
        let named_date = lines.get(i + 1).is_some_and(|f| f.section == section && DATE.is(&f.text));
        let starts = !line.heading
            && short(&line.text)
            && ((whole && (dated(&line.text) || STATE.is(&line.text) || named_date)) || (HOURS_SECTION.is(section) && (HOLIDAY.is(&line.text) || today(&line.text))));
        if !starts {
            i += 1;
            continue;
        }
        let parts = run(lines, i, whole);
        let stated = parts.join(" ");
        if STATE.is(&stated) || CLOSURE_SECTION.is(section) {
            out.push((label(section, &stated), joined(&parts)));
        }
        i += parts.len();
    }
    out
}

/// The heading, when the statement does not say on its own what it is about.
pub fn label(section: &str, stated: &str) -> String {
    if section.is_empty() || BARE.starts(section).is_some() || py::lower(stated).starts_with(&*py::lower(section)) {
        return String::new();
    }
    if today(stated) && TODAY_SECTION.is(section) {
        return String::new();
    }
    if CLOSURE_SECTION.is(section) && STATE.is(stated) {
        return String::new();
    }
    section.trim_end_matches(':').to_string()
}

/// At most six statements, in page order, and how many more there were.
pub fn special_statements(lines: &[Line]) -> (Vec<String>, usize) {
    let mut found: Vec<(String, String)> = vec![];
    for (label, text) in statements(lines) {
        if !found.iter().any(|f| f.0 == text) {
            let shown = if label.is_empty() { text.clone() } else { format!("{label}: {text}") };
            found.push((text, shown)); // one copy of each
        }
    }
    let max = MAX_STATEMENTS as usize;
    let more = found.len().saturating_sub(max);
    (found.into_iter().take(max).map(|f| f.1).collect(), more)
}
