//! `text.dates`
use crate::data::text_dates::EARLIEST_YEAR;
use crate::fail::{Fail, R};
use crate::joint::text_dates::{When, month_number};
use crate::patterns::text_dates::{HTTP_DATE, ISO, JS_DATE, PUBMED, REDUCED};
use crate::py;
use crate::value::V;
use crate::when::{Date, DateTime};

const HOUR: i64 = 3_600_000_000;
const DAY: i64 = 24 * HOUR;
const EAST: i64 = 14 * HOUR;
const WEST: i64 = 12 * HOUR;

pub fn call(function: &str, a: &V) -> Option<R<V>> {
    Some(match function {
        "parse_when" => parse_when(a.get("value").str()).map(V::from),
        "plausible" => Ok(plausible(&a.get("when").into(), a.get("read_at").into()).into()),
        "on_read_day" => on_read_day(&a.get("when").into(), a.get("read").into()).map(V::from),
        _ => return None,
    })
}

/// A UTC time `micros` away from a wall clock; None where Python raises OverflowError.
fn shifted(at: DateTime, micros: i64) -> Option<DateTime> {
    DateTime::from_instant(at.instant() + micros, 0).filter(|d| d.date.year <= 9999)
}

/// `hour * 3600 + minute * 60` of "+HH:MM"; None where Python raises ValueError.
fn offset(zone: &str) -> Option<i32> {
    let digits = zone[zone.chars().next()?.len_utf8()..].replace(':', "");
    let hours = py::int(py::head(&digits, 2))?;
    let rest = py::cut(&digits, 2, 4);
    let minutes = if rest.is_empty() { 0 } else { py::int(rest)? };
    if hours > 14 || minutes > 59 {
        return None;
    }
    let delta = (hours * 3600 + minutes * 60) as i32;
    Some(if zone.starts_with('-') { -delta } else { delta })
}

fn wall(year: i64, month: i64, day: i64, hour: i64, minute: i64, second: i64) -> Option<DateTime> {
    if !(0..24).contains(&hour) || !(0..60).contains(&minute) || !(0..60).contains(&second) {
        return None;
    }
    let micros = (hour * 3600 + minute * 60 + second) * 1_000_000;
    Some(DateTime { date: Date::new(year, month, day)?, micros, offset: None })
}

fn instant(moment: DateTime) -> Option<When> {
    if moment.offset.is_none() {
        return local(moment);
    }
    let at = moment.utc().filter(|d| d.date.year <= 9999)?;
    Some(When { text: moment.iso(), earliest: at, latest: at })
}

/// A wall-clock time in an unknown zone.
fn local(moment: DateTime) -> Option<When> {
    let at = DateTime { offset: Some(0), ..moment };
    Some(When { text: moment.iso(), earliest: shifted(at, -EAST)?, latest: shifted(at, WEST)? })
}

/// A calendar date, month or year in an unknown zone.
fn period(year: i64, month: Option<i64>, day: Option<i64>) -> Option<When> {
    let (first, after, text) = match (month, day) {
        (None, _) => (Date::new(year, 1, 1)?, Date::new(year + 1, 1, 1)?, format!("{year:04}")),
        (Some(m), None) => {
            let first = Date::new(year, m, 1)?;
            (first, Date::new(year + m / 12, m % 12 + 1, 1)?, format!("{year:04}-{m:02}"))
        }
        (Some(m), Some(d)) => {
            let first = Date::new(year, m, d)?;
            (first, first.plus(1)?, first.iso())
        }
    };
    let start = DateTime { date: first, micros: 0, offset: Some(0) };
    let end = DateTime { date: after, micros: 0, offset: Some(0) };
    Some(When { text, earliest: shifted(start, -EAST)?, latest: shifted(end, WEST - 1)? })
}

fn iso(m: &crate::re::Match) -> Option<When> {
    let n = |i: usize| py::int(m.at(i));
    let (year, month, day) = (n(1)?, n(2)?, n(3)?);
    if m.get(4).is_none() {
        return period(year, Some(month), Some(day));
    }
    let second = if m.get(6).is_some() { n(6)? } else { 0 };
    let moment = wall(year, month, day, n(4)?, n(5)?, second)?;
    if m.name("utc").is_some() {
        return instant(DateTime { offset: Some(0), ..moment });
    }
    if let Some(zone) = m.name("offset") {
        return instant(DateTime { offset: Some(offset(zone)?), ..moment });
    }
    local(moment)
}

/// `email.utils.parsedate_to_datetime` for the one shape `HTTP_DATE` lets through.
fn http_date(value: &str) -> Option<When> {
    let mut words: Vec<&str> = value.split(' ').collect();
    if words[0].ends_with(',') {
        words.remove(0);
    }
    let [day, month, year, clock, zone] = words[..] else { return None };
    const MONTHS: [&str; 12] = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
    let month = MONTHS.iter().position(|m| *m == py::lower(month))? as i64 + 1;
    let mut year = py::int(year)?;
    if year < 100 {
        year += if year > 68 { 1900 } else { 2000 };
    }
    let mut clock = clock.split(':');
    let hour = py::int(clock.next()?)?;
    let minute = py::int(clock.next()?)?;
    let second = clock.next().map_or(Some(0), py::int)?;
    let moment = wall(year, month, py::int(day)?, hour, minute, second)?;
    let seconds = if zone == "GMT" || zone == "UTC" {
        Some(0)
    } else {
        let number = py::int(&zone[1..])?;
        if number == 0 && zone.starts_with('-') {
            None
        } else {
            let size = (number / 100) * 3600 + (number % 100) * 60;
            if size >= 86_400 {
                return None;
            }
            Some(if zone.starts_with('-') { -size } else { size } as i32)
        }
    };
    instant(DateTime { offset: seconds, ..moment })
}

fn parse(value: &str) -> Option<When> {
    if let Some(m) = ISO.whole(value) {
        return iso(&m);
    }
    if let Some(m) = REDUCED.whole(value) {
        let month = match m.get(2) {
            Some(x) => Some(py::int(x)?),
            None => None,
        };
        let day = match m.get(3) {
            Some(x) => Some(py::int(x)?),
            None => None,
        };
        return period(py::int(m.at(1))?, month, day);
    }
    if let Some(m) = PUBMED.whole(value) {
        if let Some(month) = month_number(m.at(2)) {
            let day = match m.get(3) {
                Some(x) => Some(py::int(x)?),
                None => None,
            };
            return period(py::int(m.at(1))?, Some(month.into()), day);
        }
    }
    if let Some(m) = JS_DATE.whole(value) {
        if let Some(month) = month_number(m.at(1)) {
            let n = |i: usize| py::int(m.at(i));
            let moment = wall(n(3)?, month.into(), n(2)?, n(4)?, n(5)?, n(6)?)?;
            return instant(DateTime { offset: Some(offset(m.at(7))?), ..moment });
        }
    }
    if HTTP_DATE.whole(value).is_some() {
        return http_date(value);
    }
    None
}

/// The date `value` states, or None when it is not one of the accepted formats.
pub fn parse_when(value: &str) -> R<Option<When>> {
    let value = py::squash(value);
    if value.is_empty() || py::chars(&value) > 100 {
        return Ok(None);
    }
    Ok(parse(&value))
}

/// Not a placeholder from before 1990 and not more than a day after the read.
pub fn plausible(when: &When, read_at: DateTime) -> bool {
    py::int(py::head(&when.text, 4)).is_some_and(|y| y >= EARLIEST_YEAR) && when.earliest.instant() <= read_at.instant() + DAY
}

/// Could the stamp be the fetch day or a clock within five minutes of the read?
pub fn on_read_day(when: &When, read: DateTime) -> R<bool> {
    let day = when.day();
    if py::chars(day) != 10 {
        return Ok(false);
    }
    let odd = Fail::Python("a stamp or a read time that is no date");
    if when.earliest.instant() != when.latest.instant() {
        let stated = Date::parse(day).ok_or(odd.clone())?;
        let today = read.utc().ok_or(odd)?.date;
        return Ok((stated.ordinal() - today.ordinal()).abs() <= 1);
    }
    let zone = DateTime::parse(&when.text).and_then(|d| d.offset).ok_or(odd.clone())?;
    let there = DateTime::from_instant(read.instant(), zone).ok_or(odd)?;
    Ok((read.instant() - when.earliest.instant()).abs() <= 5 * 60 * 1_000_000 || day == there.date.iso())
}
