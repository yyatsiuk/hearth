//! `policy.throttle`
use crate::data::policy_throttle::{MAX_WAIT_S, QUOTA_PREFIXES};
use crate::py::{digit, digit_value, int, lower, split, strip};
use crate::when::{Date, DateTime};

/// `float(value)`; None where Python raises ValueError.
fn float(value: &str) -> Option<f64> {
    let text: Vec<char> = strip(value).chars().collect();
    let mut plain = String::with_capacity(text.len());
    for (i, c) in text.iter().enumerate() {
        match digit_value(*c) {
            Some(d) => plain.push(char::from(b'0' + d as u8)),
            // An underscore stands between two digits and nowhere else.
            None if *c == '_' => {
                let digit_at = |j: usize| text.get(j).is_some_and(|c| digit_value(*c).is_some());
                if i == 0 || !digit_at(i - 1) || !digit_at(i + 1) {
                    return None;
                }
            }
            None if c.is_ascii() => plain.push(*c),
            None => return None,
        }
    }
    plain.parse().ok()
}
const MONTHS: [&str; 24] = [
    "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
];
const ZONES: [(&str, i64); 14] = [
    ("UT", 0), ("UTC", 0), ("GMT", 0), ("Z", 0), ("AST", -400), ("ADT", -300), ("EST", -500), ("EDT", -400),
    ("CST", -600), ("CDT", -500), ("MST", -700), ("MDT", -600), ("PST", -800), ("PDT", -700),
];

/// `int(text)` with a sign and underscores.
fn whole_number(text: &str) -> Option<i64> {
    let text = strip(text);
    let (negative, digits) = match text.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, text.strip_prefix('+').unwrap_or(text)),
    };
    if digits.starts_with('_') || digits.ends_with('_') || digits.contains("__") {
        return None;
    }
    let n = int(&digits.replace('_', ""))?;
    Some(if negative { -n } else { n })
}
/// `email.utils.parsedate_to_datetime`, as microseconds of `DateTime::instant`. None where Python raises, or where the
/// time has no zone: subtracting it from an aware time raises TypeError, which the caller catches too.
fn mail_date(value: &str) -> Option<i64> {
    let mut data: Vec<String> = split(value).map(str::to_string).collect();
    let first = data.first()?;
    if first.ends_with(',') || ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].contains(&&*lower(first)) {
        data.remove(0);
    } else if let Some(i) = first.rfind(',') {
        data[0] = first[i + 1..].to_string();
    }
    if data.len() == 3 {
        let mut stuff: Vec<String> = data[0].split('-').map(str::to_string).collect();
        if stuff.len() == 3 {
            stuff.extend_from_slice(&data[1..]);
            data = stuff;
        }
    }
    if data.len() == 4 {
        let s = data[3].clone();
        match s.find('+').or_else(|| s.find('-')) {
            Some(i) if i > 0 => {
                data[3] = s[..i].to_string();
                data.push(s[i..].to_string());
            }
            _ => data.push(String::new()),
        }
    }
    if data.len() < 5 {
        return None;
    }
    let [mut dd, mut mm, mut yy, mut tm, mut tz]: [String; 5] = std::array::from_fn(|i| data[i].clone());
    if dd.is_empty() || mm.is_empty() || yy.is_empty() {
        return None;
    }
    mm = lower(&mm).into_owned();
    if !MONTHS.contains(&mm.as_str()) {
        (dd, mm) = (mm, lower(&dd).into_owned());
    }
    let mut month = MONTHS.iter().position(|m| *m == mm)? as i64 + 1;
    if month > 12 {
        month -= 12;
    }
    if dd.ends_with(',') {
        dd.pop();
    }
    if yy.find(':').is_some_and(|i| i > 0) {
        std::mem::swap(&mut yy, &mut tm);
    }
    if yy.ends_with(',') {
        yy.pop();
    }
    if !digit(yy.chars().next()?) {
        std::mem::swap(&mut yy, &mut tz);
    }
    if tm.ends_with(',') {
        tm.pop();
    }
    let mut clock: Vec<&str> = tm.split(':').collect();
    if clock.len() == 1 && clock[0].contains('.') {
        clock = clock[0].split('.').collect();
    }
    let (hour, minute, second) = match clock[..] {
        [h, m] => (h, m, "0"),
        [h, m, s] => (h, m, s),
        _ => return None,
    };
    let (mut year, day) = (whole_number(&yy)?, whole_number(&dd)?);
    let (hour, minute, second) = (whole_number(hour)?, whole_number(minute)?, whole_number(second)?);
    if year < 100 {
        year += if year > 68 { 1900 } else { 2000 };
    }
    let zone = tz.to_uppercase();
    let mut offset = ZONES.iter().find(|z| z.0 == zone).map(|z| z.1);
    if offset.is_none() {
        offset = whole_number(&zone);
        if offset == Some(0) && zone.starts_with('-') {
            offset = None;
        }
    }
    let mut offset = offset?;
    if offset != 0 {
        let size = offset.checked_abs()?;
        let seconds = (size / 100).checked_mul(3600)?.checked_add((size % 100) * 60)?;
        offset = if offset < 0 { -seconds } else { seconds };
    }
    if offset.abs() >= 86_400 || !(0..24).contains(&hour) || !(0..60).contains(&minute) || !(0..60).contains(&second) {
        return None;
    }
    let date = Date::new(year, month, day)?;
    let micros = (hour * 3600 + minute * 60 + second) * 1_000_000;
    Some(DateTime { date, micros, offset: Some(offset as i32) }.instant())
}
/// `datetime.now(UTC)`, in the same count.
fn clock() -> i64 {
    let since = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default();
    let epoch = DateTime { date: Date { year: 1970, month: 1, day: 1 }, micros: 0, offset: Some(0) };
    epoch.instant() + since.as_micros() as i64
}
pub fn retry_after_seconds(value: Option<&str>, now: Option<DateTime>) -> f64 {
    let Some(value) = value.filter(|v| !v.is_empty()) else { return 0.0 };
    let seconds = match float(value) {
        Some(seconds) => seconds,
        None => match mail_date(value) {
            Some(date) => (date - now.map_or_else(clock, DateTime::instant)) as f64 / 1e6,
            None => return 0.0,
        },
    };
    if seconds.is_finite() && seconds > 0.0 { seconds.min(MAX_WAIT_S) } else { 0.0 }
}
fn quota_spent(headers: &[(&str, &str)]) -> bool {
    headers.iter().any(|(name, value)| {
        let name = lower(name);
        QUOTA_PREFIXES.iter().any(|p| name.starts_with(p)) && name.ends_with("remaining") && strip(value) == "0"
    })
}
pub fn asks_to_wait(http_status: Option<i64>, retry_after: Option<&str>, headers: Option<&[(&str, &str)]>) -> bool {
    if http_status == Some(429) {
        return true;
    }
    if matches!(http_status, Some(403 | 503)) && headers.is_some_and(quota_spent) {
        return true;
    }
    if retry_after.is_none() || http_status.is_some_and(|s| s < 300) {
        return false;
    }
    if http_status.is_some_and(|s| s < 400) {
        return retry_after_seconds(retry_after, None) > 0.0;
    }
    true
}
