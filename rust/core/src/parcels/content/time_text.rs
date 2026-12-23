//! `engine.extract.time_text`
use crate::patterns::time_text::{DAY, YEAR};
use crate::py::{int, strip};

pub fn has_year(text: &str) -> bool {
    YEAR.is(text)
}
/// The calendar day a `datetime` value states, exactly as written.
pub fn stated_day(value: &str) -> String {
    let Some(found) = DAY.starts(strip(value)) else { return String::new() };
    let (Some(year), Some(month), Some(day)) = (int(found.at(1)), int(found.at(2)), int(found.at(3))) else {
        return String::new();
    };
    let leap = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    let days = match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => 28 + i64::from(leap),
        _ => 0,
    };
    if year < 1 || day < 1 || day > days {
        return String::new();
    }
    format!("{year:04}-{month:02}-{day:02}")
}
