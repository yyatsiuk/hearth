//! Runs the recorded cases of one parcel on one page. bench/check.py reads what this writes.
use crate::fail::Fail;
use crate::value::{Compare, V};
use crate::{load, patterns, py};
use std::collections::BTreeMap;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::time::Instant;

#[derive(Default)]
struct Sum {
    same: usize,
    waiting: usize,
    python: usize,
    different: usize,
    missing: usize,
    nanos: u64,
    python_nanos: u64,
}
/// A request: "PARCEL OPEN TIMES NAMES [NUMBER]\n", the nanoseconds Python took for each case, the recording.
struct Asked<'a> {
    call: Call,
    open: bool,
    times: usize,
    names: std::collections::HashSet<&'a str>,
    number: usize,
    python: Vec<u64>,
    recording: &'a [u8],
}
fn asked(data: &[u8]) -> Result<Asked<'_>, String> {
    let end = data.iter().position(|b| *b == b'\n').ok_or("no first line")?;
    let head: Vec<&str> = std::str::from_utf8(&data[..end]).map_err(|e| e.to_string())?.split(' ').collect();
    let call = crate::parcels::find(head[0]).ok_or_else(|| format!("no parcel {}", head[0]))?;
    let rest = &data[end + 1..];
    let (count, rest) = rest.split_at(4);
    let (clock, recording) = rest.split_at(8 * u32::from_le_bytes(count.try_into().unwrap()) as usize);
    let python = clock.chunks_exact(8).map(|c| u64::from_le_bytes(c.try_into().unwrap())).collect();
    let number = head.get(4).and_then(|n| n.parse().ok()).unwrap_or(0);
    Ok(Asked { call, open: head[1] == "1", times: head[2].parse().map_err(|_| "how many times?")?, names: head[3].split(',').collect(), number, python, recording })
}
impl Asked<'_> {
    /// A method counts with its class: "collapsed_panels.Panels" asks for "collapsed_panels.Panels.warning" too.
    fn wants(&self, name: &str) -> bool {
        self.names.contains(name) || name.rsplit_once('.').is_some_and(|x| self.names.contains(x.0))
    }
}
/// One line for each case that is not identical (`case`, name, number, kind, path, Python's, Rust's) and one for each
/// function (`sum`, name, the counts, nanoseconds in Rust and in Python of the identical cases).
pub fn run(data: &[u8]) -> Result<Vec<u8>, String> {
    let a = asked(data)?;
    let (mut tree, cases) = load::page(a.recording)?;
    let start = tree.mark();
    let (mut sums, mut out): (BTreeMap<String, Sum>, Vec<String>) = Default::default();
    for (number, case) in cases.iter().enumerate().filter(|(_, c)| a.wants(&c.name)) {
        let sum = sums.entry(case.name.clone()).or_default();
        let mut line = |kind: &str, path: &str, python: &str, rust: &str| {
            let clean = |s: &str| s.replace(['\t', '\n'], " ");
            out.push(format!("case\t{}\t{number}\t{kind}\t{}\t{}\t{}", case.name, clean(path), clean(python), clean(rust)));
        };
        let mut best = u64::MAX;
        let mut got = None;
        for _ in 0..a.times {
            tree.back_to(start);
            let started = Instant::now();
            got = Some(catch_unwind(AssertUnwindSafe(|| (a.call)(&mut tree, &case.name, &case.given))));
            best = best.min(started.elapsed().as_nanos() as u64);
        }
        match got.expect("run at least once") {
            Err(p) => {
                let why = p.downcast_ref::<String>().cloned().or_else(|| p.downcast_ref::<&str>().map(|s| s.to_string()));
                sum.different += 1;
                line("fault", "", "", &why.unwrap_or_default());
            }
            Ok(None) => sum.missing += 1,
            Ok(Some(Err(Fail::Waiting(who)))) => {
                sum.waiting += 1;
                line("waiting", who, "", "");
            }
            Ok(Some(Err(Fail::Python(why)))) => {
                sum.python += 1;
                line("left", why, "", "");
            }
            Ok(Some(Ok(value))) => {
                let compare = Compare { tree: &tree, open: a.open };
                match compare.values("", &case.answer, &value) {
                    Ok(()) => {
                        sum.same += 1;
                        sum.nanos += best;
                        sum.python_nanos += a.python.get(number).copied().unwrap_or(0);
                    }
                    Err(d) => {
                        sum.different += 1;
                        line("different", &d.path, &d.python, &d.rust);
                    }
                }
            }
        }
    }
    for (name, s) in &sums {
        out.push(format!("sum\t{name}\t{}\t{}\t{}\t{}\t{}\t{}\t{}", s.same, s.waiting, s.python, s.different, s.missing, s.nanos, s.python_nanos));
    }
    Ok(out.join("\n").into_bytes())
}
/// One case in full: what the function was given, Python's answer, Rust's answer.
pub fn show(data: &[u8]) -> Result<Vec<u8>, String> {
    let a = asked(data)?;
    let (mut tree, cases) = load::page(a.recording)?;
    let case = cases.get(a.number).ok_or("no such case")?;
    let got = catch_unwind(AssertUnwindSafe(|| (a.call)(&mut tree, &case.name, &case.given)));
    let show = Compare { tree: &tree, open: a.open };
    let rust = match got {
        Ok(Some(Ok(v))) => show.outline(&v, 1),
        Ok(Some(Err(why))) => format!("  {why:?}\n"),
        Ok(None) => "  not ported\n".into(),
        Err(_) => "  a fault\n".into(),
    };
    Ok(format!("{}\ngiven\n{}Python's answer\n{}Rust's answer\n{rust}", case.name, show.outline(&case.given, 1), show.outline(&case.answer, 1)).into_bytes())
}
/// What a parcel's `call` has the shape of.
pub type Call = fn(&mut crate::tree::Tree, &str, &V) -> Option<crate::fail::R<V>>;

/// For bench/patterns_check.py: texts in, for each pattern the spans of every match, or the time the engines take.
pub fn patterns_check(data: &[u8]) -> Result<Vec<u8>, String> {
    let word = |at: usize| u32::from_le_bytes(data[at..at + 4].try_into().unwrap()) as usize;
    let (which, mode, count) = (word(0), word(4), word(8));
    let mut at = 12;
    let texts: Vec<&str> = (0..count)
        .map(|_| {
            let n = word(at);
            at += 4 + n;
            std::str::from_utf8(&data[at - n..at]).unwrap()
        })
        .collect();
    let re = patterns::ALL[which];
    let mut out: Vec<u8> = vec![];
    if mode > 0 {
        let started = std::time::Instant::now();
        let n: usize = texts.iter().map(|t| re.trial(t, mode == 2)).sum();
        out.extend((started.elapsed().as_nanos() as u64).to_le_bytes());
        out.extend((n as u64).to_le_bytes());
        return Ok(out);
    }
    let mut put = |n: usize| out.extend((n as u32).to_le_bytes());
    for t in texts {
        let found = re.each(t);
        put(found.len());
        for m in &found {
            put(m.len());
            for i in 0..m.len() {
                let (a, b) = m.span(i).map_or((u32::MAX as usize, u32::MAX as usize), |(a, b)| (py::index(t, a), py::index(t, b)));
                put(a);
                put(b);
            }
        }
        for m in [re.starts(t), re.whole(t)] {
            put(m.map_or(0, |m| 1 + py::index(t, m.end())));
        }
    }
    Ok(out)
}

/// For bench/joint_check.py: what this side holds each character to be, one record for every code point.
pub fn letters_check() -> Vec<u8> {
    let class = |t: &str| regex::Regex::new(&format!(r"\A(?:{t})\z")).unwrap();
    let (word, space, digit) = (class(r"[\p{L}\p{N}_]"), class(r"[\s\x1c-\x1f]"), class(r"\p{Nd}"));
    let mut out = vec![];
    for c in (0..0x110000).filter_map(char::from_u32) {
        let s = c.to_string();
        let bits = [py::space(c), py::alpha(c), py::alnum(c), py::decimal(c), py::digit(c), py::is_upper(&s), py::is_lower(&s), py::printable(c),
            word.is_match(&s), space.is_match(&s), digit.is_match(&s), py::unknown(&s), py::word(c)];
        let mut n = bits.iter().enumerate().fold(0u32, |n, (i, b)| n | u32::from(*b) << i);
        n |= py::digit_value(c).filter(|_| py::decimal(c)).map_or(0, |d| d + 1) << 16;
        out.extend(n.to_le_bytes());
        out.extend(format!("{}\0{}\0{}\0", py::fold(&s), py::lower(&s), py::upper(&s)).as_bytes());
    }
    out
}
