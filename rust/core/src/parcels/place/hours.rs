//! `engine.extract.place.hours` and `hours_text`: opening hours, from structured data and from one line of text.
use crate::data::place_hours::{DAYS, MAX_SPECIAL, NAMES, ORDINALS};
use crate::data::place_hours_text::DAY_NAMES;
use crate::fail::R;
use crate::joint::json::J;
use crate::joint::product_data::objects;
use crate::patterns::place_hours::{MINUTES_OF_1, TEXT_HOURS, TEXT_WEEKS_1, TIME};
use crate::patterns::place_hours_text as text;
use crate::py;
use std::borrow::Cow;

/// The handed-in `resolve`: a value of the data as the item it stands for.
pub type Resolve<'a> = dyn Fn(Option<&J>) -> R<J> + 'a;
/// Days (0 is Monday) and their openings, in the order they were added.
type Week = Vec<(i64, Vec<String>)>;

/// `scalar(mapping.get(name))`.
pub(super) fn scalar(value: Option<&J>) -> String {
    value.map_or_else(String::new, J::scalar)
}

fn named(held: &[(&str, i64)], name: &str) -> Option<i64> {
    held.iter().find(|x| x.0 == name).map(|x| x.1)
}

/// `objects(value)`.
pub(super) fn maps(value: Option<&J>) -> Vec<&J> {
    value.map_or_else(Vec::new, objects)
}

/// `value if isinstance(value, list) else [value]`, a missing one as [None].
pub(super) fn listed(value: Option<&J>) -> Cow<'_, [J]> {
    value.map_or_else(|| Cow::Owned(vec![J::Null]), |v| Cow::Borrowed(v.each()))
}

fn clock_of(value: Option<&J>) -> String {
    let value = scalar(value);
    TIME.starts(&value).map_or_else(String::new, |m| format!("{}:{}", py::int(m.at(1)).unwrap_or(0), m.at(2)))
}

/// One opening, as the data states it.
pub fn span(opens: Option<&J>, closes: Option<&J>) -> String {
    let (start, end) = (clock_of(opens), clock_of(closes));
    if start.is_empty() || end.is_empty() {
        return String::new();
    }
    if start == "0:00" && end == "0:00" {
        return "closed".into();
    }
    if start == "0:00" && end == "23:59" {
        return "24 hours".into();
    }
    format!("{start}-{end}")
}

pub fn day(value: Option<&J>) -> Option<i64> {
    let value = scalar(value);
    let last = value.rsplit('/').next().unwrap_or("").rsplit(':').next().unwrap_or("");
    named(NAMES, &py::fold(last))
}

pub fn minutes_of(opening: &str) -> Option<(i64, i64)> {
    let m = MINUTES_OF_1.whole(opening)?;
    let n = |i: usize| py::int(m.at(i)).unwrap_or(i64::MAX / 128);
    Some((n(1).saturating_mul(60).saturating_add(n(2)), n(3).saturating_mul(60).saturating_add(n(4))))
}

/// Two openings one day cannot both have: overlapping times, or closed beside open.
pub fn clash(stated: &[String], opening: &str) -> bool {
    stated.iter().filter(|other| *other != opening).any(|other| match (minutes_of(other), minutes_of(opening)) {
        (Some(first), Some(second)) => first.0 < second.1 && second.0 < first.1,
        _ => true,
    })
}

/// Into the first week where it clashes with nothing; split shifts share a week.
fn place(weeks: &mut Vec<Week>, days: &[i64], opening: &str) {
    let held = |week: &Week, d: i64| week.iter().position(|x| x.0 == d);
    let free = weeks.iter().position(|week| !days.iter().any(|d| clash(held(week, *d).map_or(&[][..], |i| &week[i].1), opening)));
    let at = free.unwrap_or_else(|| {
        weeks.push(vec![]);
        weeks.len() - 1
    });
    let week = &mut weeks[at];
    for d in days {
        let i = held(week, *d).unwrap_or_else(|| {
            week.push((*d, vec![]));
            week.len() - 1
        });
        if !week[i].1.iter().any(|x| x == opening) {
            week[i].1.push(opening.to_string());
        }
    }
}

fn specification_weeks(specs: &[J]) -> Vec<Week> {
    let mut weeks = vec![];
    for spec in specs {
        if spec.get("validFrom").is_some_and(J::truth) || spec.get("validThrough").is_some_and(J::truth) {
            continue; // a dated entry is special hours, not the regular week
        }
        let opening = span(spec.get("opens"), spec.get("closes"));
        let days: Vec<i64> = listed(spec.get("dayOfWeek")).iter().filter_map(|v| day(Some(v))).collect();
        if !opening.is_empty() && !days.is_empty() {
            place(&mut weeks, &days, &opening);
        }
    }
    weeks
}

fn text_weeks(values: Option<&J>) -> (Vec<Week>, Vec<String>) {
    let (mut weeks, mut unread) = (vec![], Vec::<String>::new());
    // Squarespace writes an empty week as ", , , , , , ".
    let held = listed(values);
    for line in held.iter().map(J::scalar).filter(|x| TEXT_WEEKS_1.is(x)) {
        // One string can hold several entries: "Mo-Fr 09:00-17:00, Sa 10:00-14:00".
        let mut parts: Vec<&str> = TEXT_HOURS.each(&line).iter().map(|m| m.all()).collect();
        if parts.is_empty() {
            parts.push(&line);
        }
        for part in parts {
            if let Some((days, opening)) = text_opening(part) {
                place(&mut weeks, &days, &opening);
            } else if !unread.iter().any(|x| x == part) {
                unread.push(part.to_string());
            }
        }
    }
    (weeks, unread)
}

pub fn ranges(days: &[i64]) -> String {
    let name = |d: i64| DAYS[d as usize];
    let one = |start: i64, last: i64| if start == last { name(start).to_string() } else { format!("{}-{}", name(start), name(last)) };
    let mut parts = vec![];
    let (mut start, mut previous) = (days[0], days[0]);
    for &d in &days[1..] {
        if d == previous + 1 {
            previous = d;
            continue;
        }
        parts.push(one(start, previous));
        (start, previous) = (d, d);
    }
    parts.push(one(start, previous));
    parts.join(", ")
}

/// Mon to Sun, one part per distinct schedule, in the order of each part's first day.
pub fn week_line(week: &[(i64, Vec<String>)]) -> String {
    let mut sorted: Vec<&(i64, Vec<String>)> = week.iter().collect();
    sorted.sort_by_key(|x| x.0);
    let mut groups: Vec<(String, Vec<i64>)> = vec![];
    for (d, openings) in sorted {
        let hours = openings.join(", ");
        match groups.iter_mut().find(|g| g.0 == hours) {
            Some(g) => g.1.push(*d),
            None => groups.push((hours, vec![*d])),
        }
    }
    groups.iter().map(|(hours, days)| format!("{} {hours}", ranges(days))).collect::<Vec<_>>().join(" \u{b7} ")
}

/// Each schedule on its own labelled line, then any hours as the page wrote them.
pub fn regular_hours(item: &J, resolve: &Resolve) -> R<Vec<(String, String)>> {
    let specs = maps(item.get("openingHoursSpecification")).into_iter().map(|s| resolve(Some(s))).collect::<R<Vec<J>>>()?;
    let mut weeks = specification_weeks(&specs);
    let mut unread = vec![];
    if weeks.is_empty() {
        (weeks, unread) = text_weeks(item.get("openingHours"));
    }
    let mut lines: Vec<(String, String)> = weeks
        .iter()
        .enumerate()
        .map(|(i, week)| {
            let label = if i == 0 { "Hours".to_string() } else { format!("Hours, {} list", ORDINALS[i.min(5)]) };
            (label, week_line(week))
        })
        .collect();
    if !unread.is_empty() {
        lines.push(("Hours as written".into(), py::head(&unread.join("; "), 300).to_string()));
    }
    Ok(lines)
}

/// Dated hours (holidays, seasons) with their dates, at most six and a count.
pub fn special_hours(item: &J, resolve: &Resolve) -> R<String> {
    let mut specs = vec![];
    for key in ["specialOpeningHoursSpecification", "openingHoursSpecification"] {
        for s in maps(item.get(key)) {
            specs.push(resolve(Some(s))?);
        }
    }
    let mut entries: Vec<String> = vec![];
    for spec in &specs {
        let date = |name: &str| py::head(&scalar(spec.get(name)), 10).to_string();
        let (start, end) = (date("validFrom"), date("validThrough"));
        let opening = span(spec.get("opens"), spec.get("closes"));
        if (start.is_empty() && end.is_empty()) || opening.is_empty() {
            continue;
        }
        let dates = if end.is_empty() || end == start {
            start
        } else if start.is_empty() {
            format!("to {end}")
        } else {
            format!("{start} to {end}")
        };
        let entry = format!("{dates} {opening}");
        if !entries.contains(&entry) {
            entries.push(entry);
        }
    }
    let max = MAX_SPECIAL as usize;
    let shown = entries[..entries.len().min(max)].join(" \u{b7} ");
    Ok(if entries.len() > max { format!("{shown} \u{b7} {} more dates", entries.len() - max) } else { shown })
}

pub fn minutes(hour: &str, minute: Option<&str>, half: Option<&str>) -> Option<i64> {
    let mut h = py::int(hour)?;
    let m = match minute.filter(|s| !s.is_empty()) {
        Some(s) => py::int(s)?,
        None => 0,
    };
    if let Some(half) = half.filter(|s| !s.is_empty()) {
        if !(1..=12).contains(&h) {
            return None;
        }
        h = h % 12 + if py::lower(half).starts_with('p') { 12 } else { 0 };
    }
    (h <= 24 && m <= 59).then_some(h * 60 + m)
}

pub fn clock(minutes: i64) -> String {
    format!("{}:{:02}", minutes.div_euclid(60), minutes.rem_euclid(60))
}

/// "9:00-20:30", "closed" or "24 hours" for the times part of a line, or "".
pub fn opening(line: &str) -> String {
    let line = py::squash(line);
    let line = py::strip_of(&line, " .;");
    if text::CLOSED.starts(line).is_some() {
        return "closed".into();
    }
    if text::ALL_DAY.starts(line).is_some() {
        return "24 hours".into();
    }
    let Some(m) = text::RANGE.starts(line) else { return String::new() };
    stated_span(minutes(m.at(1), m.get(2), m.get(3)), minutes(m.at(4), m.get(5), m.get(6)))
}

/// `_span`.
pub fn stated_span(start: Option<i64>, end: Option<i64>) -> String {
    let (Some(start), Some(end)) = (start, end) else { return String::new() };
    if start == 0 && end == 0 {
        return "closed".into(); // Google's structured-data convention, as in span()
    }
    if (start, end) == (0, 23 * 60 + 59) {
        return "24 hours".into();
    }
    format!("{}-{}", clock(start), clock(end))
}

/// `_days`.
pub fn days(line: &str) -> Vec<i64> {
    let mut days = vec![];
    for part in text::DAYS_1.split(py::strip(line)).into_iter().flatten() {
        if matches!(part, "," | "&" | "and" | "") {
            continue;
        }
        let ends: Vec<i64> = text::DAYS_2.split(part).into_iter().map(|p| named(DAY_NAMES, &py::fold(py::strip_of(p.unwrap_or(""), " ."))).unwrap_or(-1)).collect();
        if ends.len() > 2 || ends.iter().any(|e| *e < 0) {
            return vec![];
        }
        let (first, last) = (ends[0], ends[ends.len() - 1]);
        // "Fr-Mo" runs over the weekend.
        if first <= last {
            days.extend(first..=last);
        } else {
            days.extend((first..7).chain(0..=last));
        }
    }
    days
}

/// The days and the opening one line of text states, or None when it states neither.
pub fn text_opening(line: &str) -> Option<(Vec<i64>, String)> {
    let line = py::squash(line);
    let m = text::DAYS.starts(&line)?;
    let (days, hours) = (days(m.name("days")?), opening(m.name("rest")?));
    (!days.is_empty() && !hours.is_empty()).then_some((days, hours))
}
