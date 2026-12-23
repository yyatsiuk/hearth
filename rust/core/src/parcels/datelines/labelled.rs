//! `LabelledPeriods` of `text.period_text`, with the patterns `temporal` makes its one instance from.
use crate::fail::{Fail, R};
use crate::joint::text_period_text::{Period, StatedPeriod, chronological};
use crate::parcels::dates::{calendar, year_first};
use crate::patterns::temporal::{DATE_TOKEN, DAY_RANGE, FULL_RANGE, LABEL, YEAR_RANGE, YEAR_TOKEN};
use crate::patterns::text_period_text::DATELINE_END;
use crate::py;
use crate::value::V;
use crate::when::Date;

/// A `StatedPeriod`, or with `precise` a `_YearFirst`.
#[derive(Clone, Debug, PartialEq)]
pub struct Stated {
    pub stated: StatedPeriod,
    pub precise: Option<Period>,
}
impl From<Stated> for V {
    fn from(s: Stated) -> V {
        match (s.precise, V::from(s.stated)) {
            (Some(precise), V::Rec(_, mut held)) => {
                held.push(("precise".into(), precise.into()));
                V::Rec("_YearFirst".into(), held)
            }
            (_, plain) => plain,
        }
    }
}
impl From<&V> for Stated {
    fn from(v: &V) -> Stated {
        let precise = matches!(v, V::Rec(name, _) if name == "_YearFirst").then(|| Period::from(v.get("precise")));
        Stated { stated: v.into(), precise }
    }
}

pub fn call(function: &str, a: &V) -> Option<R<V>> {
    let flag = |name: &str| matches!(a.get(name), V::Bool(true));
    Some(match function {
        "LabelledPeriods.labelled" => labelled(a.get("line").str(), flag("complete"), flag("established")).map(V::from),
        "LabelledPeriods.resolve" => {
            let V::Map(found) = a.get("found") else { return None };
            let found = found.iter().map(|(k, v)| (k.str().to_string(), Stated::from(v))).collect();
            resolve(found, a.get("today").into()).map(|d| V::List(d.into_iter().map(V::from).collect()))
        }
        _ => return None,
    })
}

#[derive(Clone, Copy, PartialEq)]
enum By {
    DayRange,
    Range,
    YearFirst,
    Plain,
}

fn stated(kind: &str, period: Period, bounded: bool, precise: Option<Period>) -> Stated {
    Stated { stated: StatedPeriod { kind: kind.into(), period, bounded, explicit: true }, precise }
}

pub fn labelled(line: &str, complete: bool, established: bool) -> R<Option<Stated>> {
    let Some(label) = LABEL.starts(line) else { return Ok(None) };
    let Some(kind) = [("effective", "Effective"), ("published", "Published"), ("updated", "Updated")]
        .into_iter()
        .find_map(|(group, kind)| label.name(group).map(|_| kind))
    else {
        return Ok(None);
    };
    let text = &line[label.end()..];
    let found = DAY_RANGE
        .starts(text)
        .map(|m| (m, By::DayRange))
        .or_else(|| FULL_RANGE.starts(text).map(|m| (m, By::Range)))
        .or_else(|| YEAR_RANGE.starts(text).map(|m| (m, By::Range)));
    // (the pattern, the end of its match, its groups)
    let (by, end, groups): (By, usize, Vec<&str>) = match found {
        Some((m, by)) => (by, m.end(), (0..m.len()).map(|i| m.at(i)).collect()),
        None => {
            let first = year_first().find(text).map_err(|_| Fail::Python("a dateline beyond the backtracking limit"))?;
            if let Some(m) = first {
                (By::YearFirst, m.end(), vec![m.as_str()])
            } else if let Some(m) = DATE_TOKEN.starts(text).or_else(|| YEAR_TOKEN.starts(text)) {
                (By::Plain, m.end(), vec![m.all()])
            } else {
                return Ok(None);
            }
        }
    };
    if complete && DATELINE_END.whole(&text[end..]).is_none() {
        return Ok(None);
    }
    let period = match by {
        By::DayRange => {
            let [_, month, first, last, end_month, end_day, year] = groups[..] else { return Ok(None) };
            let end_month = if end_month.is_empty() { month } else { end_month };
            let end_day = if end_day.is_empty() { last } else { end_day };
            crate::parcels::dates::span(&format!("{month} {first} {year}"), &format!("{end_month} {end_day} {year}"))?
        }
        By::Range => crate::parcels::dates::span(groups[1], groups[2])?,
        By::YearFirst | By::Plain => {
            let mut period = calendar(groups[0])?;
            if established && by == By::YearFirst {
                if let Some(year) = calendar(py::head(text, 4))? {
                    if let Some(precise) = period {
                        return Ok(Some(stated(kind, year, false, Some(precise))));
                    }
                    period = Some(year);
                }
            }
            return Ok(period.map(|p| stated(kind, p, false, None)));
        }
    };
    Ok(period.map(|p| stated(kind, p, kind == "Effective", None)))
}

fn ordered(found: &[(String, Stated)]) -> bool {
    let get = |key: &str| found.iter().find(|f| f.0 == key).map(|f| &f.1.stated);
    chronological(get("Published"), get("Updated"))
}

pub fn resolve(found: Vec<(String, Stated)>, today: Date) -> R<Vec<Stated>> {
    let next_day = today.plus(1).ok_or(Fail::Python("a fetch time this port cannot read"))?;
    let mut precise: Vec<(String, Stated)> = found
        .iter()
        .map(|(key, s)| {
            let refined = s.precise.as_ref().filter(|p| key == "Effective" || p.first <= next_day);
            let s = refined.map_or_else(|| s.clone(), |p| stated(&s.stated.kind, p.clone(), false, None));
            (key.clone(), s)
        })
        .collect();
    if !ordered(&precise) {
        if ordered(&found) {
            // Keep the established revision when refining publication would erase it.
            for key in ["Published", "Updated"] {
                let kept = found.iter().find(|f| f.0 == key).ok_or(Fail::Python("a date Python would not find"))?;
                if let Some(held) = precise.iter_mut().find(|f| f.0 == key) {
                    held.1 = kept.1.clone();
                }
            }
        } else {
            precise.retain(|f| f.0 != "Updated");
        }
    }
    Ok(["Published", "Updated", "Effective", "Period"]
        .iter()
        .filter_map(|k| precise.iter().find(|f| f.0 == *k).map(|f| f.1.clone()))
        .collect())
}
