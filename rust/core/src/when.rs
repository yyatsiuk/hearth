//! `datetime.date` and `datetime.datetime`, as far as the page read uses them: years 1 to 9999, offsets in seconds.
use crate::py;
use crate::value::V;

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub struct Date {
    pub year: i32,
    pub month: u32,
    pub day: u32,
}
fn leap(y: i32) -> bool {
    y % 4 == 0 && (y % 100 != 0 || y % 400 == 0)
}
pub fn month_days(year: i32, month: u32) -> u32 {
    match month {
        2 => 28 + u32::from(leap(year)),
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    }
}
impl Date {
    /// `date(year, month, day)`; None where Python raises ValueError.
    pub fn new(year: i64, month: i64, day: i64) -> Option<Date> {
        let ok = (1..=9999).contains(&year) && (1..=12).contains(&month) && day >= 1 && day <= i64::from(month_days(year as i32, month as u32));
        ok.then_some(Date { year: year as i32, month: month as u32, day: day as u32 })
    }
    /// `date.toordinal()`: 1 for 0001-01-01.
    pub fn ordinal(self) -> i64 {
        let y = i64::from(self.year) - 1;
        let before: u32 = (1..self.month).map(|m| month_days(self.year, m)).sum();
        y * 365 + y / 4 - y / 100 + y / 400 + i64::from(before + self.day)
    }
    /// None outside the years 1 to 9999, where Python raises OverflowError.
    pub fn from_ordinal(n: i64) -> Option<Date> {
        if n < 1 {
            return None;
        }
        let mut year = (n - 1) / 366 + 1;
        while (Date { year: year as i32 + 1, month: 1, day: 1 }).ordinal() <= n {
            year += 1;
        }
        let mut day = n - Date { year: year as i32, month: 1, day: 1 }.ordinal() + 1;
        let mut month = 1;
        while day > i64::from(month_days(year as i32, month)) {
            day -= i64::from(month_days(year as i32, month));
            month += 1;
        }
        Date::new(year, i64::from(month), day)
    }
    /// `date + timedelta(days=n)`.
    pub fn plus(self, days: i64) -> Option<Date> {
        Date::from_ordinal(self.ordinal() + days)
    }
    /// Monday is 0.
    pub fn weekday(self) -> u32 {
        ((self.ordinal() + 6) % 7) as u32
    }
    /// `isoformat()`.
    pub fn iso(self) -> String {
        format!("{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }
    /// `date.fromisoformat("2026-12-22")` for this one form; the others go to the caller as None.
    pub fn parse(s: &str) -> Option<Date> {
        let b = s.as_bytes();
        let dash = b.len() == 10 && b[4] == b'-' && b[7] == b'-';
        let digits = b.iter().enumerate().all(|(i, c)| i == 4 || i == 7 || c.is_ascii_digit());
        (dash && digits).then(|| Date::new(py::int(&s[..4])?, py::int(&s[5..7])?, py::int(&s[8..])?))?
    }
}
/// `datetime`: a day, the time in microseconds since midnight, and the offset from UTC in seconds when it has one.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct DateTime {
    pub date: Date,
    pub micros: i64,
    pub offset: Option<i32>,
}
const DAY: i64 = 86_400_000_000;

impl DateTime {
    /// Microseconds since 0001-01-01 in UTC; a time without an offset counts as UTC.
    pub fn instant(self) -> i64 {
        self.date.ordinal() * DAY + self.micros - i64::from(self.offset.unwrap_or(0)) * 1_000_000
    }
    pub fn from_instant(at: i64, offset: i32) -> Option<DateTime> {
        let local = at + i64::from(offset) * 1_000_000;
        Some(DateTime { date: Date::from_ordinal(local.div_euclid(DAY))?, micros: local.rem_euclid(DAY), offset: Some(offset) })
    }
    /// `astimezone(UTC)`.
    pub fn utc(self) -> Option<DateTime> {
        DateTime::from_instant(self.instant(), 0)
    }
    /// `isoformat()`: microseconds only when there are any, the offset when there is one.
    pub fn iso(self) -> String {
        let s = self.micros / 1_000_000;
        let mut out = format!("{}T{:02}:{:02}:{:02}", self.date.iso(), s / 3600, s / 60 % 60, s % 60);
        if self.micros % 1_000_000 != 0 {
            out += &format!(".{:06}", self.micros % 1_000_000);
        }
        if let Some(o) = self.offset {
            let a = o.abs();
            out += &format!("{}{:02}:{:02}", if o < 0 { '-' } else { '+' }, a / 3600, a / 60 % 60);
            if a % 60 != 0 {
                out += &format!(":{:02}", a % 60);
            }
        }
        out
    }
    /// Reads what `iso` writes.
    pub fn parse(s: &str) -> Option<DateTime> {
        let date = Date::parse(s.get(..10)?)?;
        let rest = s.get(11..)?;
        let two = |i: usize| rest.get(i..i + 2).filter(|x| x.bytes().all(|b| b.is_ascii_digit())).and_then(py::int);
        let seconds = two(0)? * 3600 + two(3)? * 60 + two(6)?;
        let (mut micros, mut tail) = (0, &rest[8..]);
        if let Some(part) = tail.strip_prefix('.') {
            micros = py::int(part.get(..6)?)?;
            tail = &part[6..];
        }
        let offset = match tail.as_bytes().first() {
            None => None,
            Some(b'Z') => Some(0),
            Some(sign) => {
                let n = |i: usize| tail.get(i..i + 2).and_then(py::int);
                let size = n(1)? * 3600 + n(4)? * 60 + if tail.len() > 6 { n(7)? } else { 0 };
                Some(if *sign == b'-' { -size } else { size } as i32)
            }
        };
        Some(DateTime { date, micros: seconds * 1_000_000 + micros, offset })
    }
}
impl From<Date> for V {
    fn from(d: Date) -> V {
        V::rec("date", vec![("iso", d.iso().into())])
    }
}
impl From<&V> for Date {
    fn from(v: &V) -> Date {
        Date::parse(v.get("iso").str()).expect("a recorded date")
    }
}
impl From<DateTime> for V {
    fn from(d: DateTime) -> V {
        V::rec("datetime", vec![("iso", d.iso().into())])
    }
}
impl From<&V> for DateTime {
    fn from(v: &V) -> DateTime {
        DateTime::parse(v.get("iso").str()).expect("a recorded time")
    }
}
