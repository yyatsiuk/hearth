//! Python's `re` over the generated patterns: the same matches, chosen between two engines for each text.
//!
//! `regex` runs almost everything. `fancy-regex` runs the patterns with look-around inside or back-references, and any
//! pattern whose `\b` or `$` would read this one text differently from Python (see bench/gen_patterns.py).
use std::borrow::Cow;
use std::sync::{LazyLock, OnceLock};

const BOUNDARY: u8 = 1;
const DOLLAR: u8 = 2;
const EMPTY: u8 = 4;

/// One pattern. Take it from `patterns.rs`: `use crate::patterns::markdown as pat; pat::SPECIAL.sub(..)`.
pub struct Re {
    pub name: &'static str,
    fast: &'static str,
    before: &'static str,
    tail: bool,
    exact: &'static str,
    marks: u8,
    groups: &'static [(&'static str, usize)],
    engines: [OnceLock<Engine>; 5],
    /// The exact engine for a match that is not empty, right where the last one ended (`after`).
    longer: OnceLock<Option<fancy_regex::Regex>>,
}
enum Engine {
    Fast(regex::Regex),
    Exact(fancy_regex::Regex),
}
use Engine::{Exact, Fast};

/// Where the engine looks: anywhere, only at the start, or over the whole text.
#[derive(Clone, Copy, PartialEq)]
enum Place {
    Any = 0,
    Start = 1,
    Whole = 2,
}
type Span = Option<(usize, usize)>;

/// A match. Offsets are bytes; `py::index` turns one into Python's count of characters.
#[derive(Clone, Debug)]
pub struct Match<'t> {
    pub text: &'t str,
    spans: Vec<Span>,
    groups: &'static [(&'static str, usize)],
}
impl<'t> Match<'t> {
    pub fn start(&self) -> usize {
        self.spans[0].map_or(0, |s| s.0)
    }
    pub fn end(&self) -> usize {
        self.spans[0].map_or(0, |s| s.1)
    }
    pub fn all(&self) -> &'t str {
        &self.text[self.start()..self.end()]
    }
    /// `m[i]`: None when the group took no part.
    pub fn get(&self, i: usize) -> Option<&'t str> {
        self.spans[i].map(|(a, b)| &self.text[a..b])
    }
    /// `m[i] or ""`.
    pub fn at(&self, i: usize) -> &'t str {
        self.get(i).unwrap_or("")
    }
    pub fn name(&self, name: &str) -> Option<&'t str> {
        self.get(self.number(name))
    }
    pub fn number(&self, name: &str) -> usize {
        self.groups.iter().find(|g| g.0 == name).expect("a group of this pattern").1
    }
    pub fn span(&self, i: usize) -> Span {
        self.spans[i]
    }
    pub fn len(&self) -> usize {
        self.spans.len()
    }
    pub fn is_empty(&self) -> bool {
        self.start() == self.end()
    }
}

/// Characters that the engine's own `\w`, and so its `\b`, sorts differently from Python's.
static ODD: LazyLock<regex::Regex> = LazyLock::new(|| regex::Regex::new(r"[\w&&[^\p{L}\p{N}_]]|[[\p{L}\p{N}_]&&[^\w]]").unwrap());

impl Re {
    pub const fn new(name: &'static str, fast: &'static str, before: &'static str, tail: bool, exact: &'static str, marks: u8, groups: &'static [(&'static str, usize)]) -> Re {
        Re { name, fast, before, tail, exact, marks, groups, engines: [const { OnceLock::new() }; 5], longer: OnceLock::new() }
    }
    fn is_fast(&self, text: &str, place: Place) -> bool {
        !self.fast.is_empty()
            && !(place == Place::Whole && self.tail)
            && !(self.marks & DOLLAR != 0 && text.ends_with('\n'))
            && (self.marks & BOUNDARY == 0 || text.is_ascii() || !ODD.is_match(text))
    }
    fn engine(&self, text: &str, place: Place) -> &Engine {
        let fast = self.is_fast(text, place);
        let slot = match (fast, place) {
            (true, p) => p as usize,
            (false, Place::Any) => 3,
            // Rarely both: a whole match in the exact form is built each time it is first needed for the pattern.
            (false, _) => 4,
        };
        if !fast && place != Place::Any {
            return self.anchored(place);
        }
        self.engines[slot].get_or_init(|| if fast { Fast(self.fast_engine(place)) } else { Exact(self.exact_engine("", "")) })
    }
    fn anchored(&self, place: Place) -> &Engine {
        // `match` with the exact engine is a search that must start at 0; only a whole match needs its own program.
        if place == Place::Start {
            return self.engines[3].get_or_init(|| Exact(self.exact_engine("", "")));
        }
        self.engines[4].get_or_init(|| Exact(self.exact_engine(r"\A(?:", r")\z")))
    }
    fn fast_engine(&self, place: Place) -> regex::Regex {
        let text = match place {
            Place::Any => self.fast.to_string(),
            Place::Start => format!(r"\A(?:{})", self.fast),
            Place::Whole => format!(r"\A(?:{})\z", self.fast),
        };
        regex::RegexBuilder::new(&text).size_limit(64 << 20).build().unwrap_or_else(|e| panic!("{}: {e}", self.name))
    }
    fn exact_engine(&self, before: &str, after: &str) -> fancy_regex::Regex {
        fancy_regex::RegexBuilder::new(&format!("{before}{}{after}", self.exact))
            .backtrack_limit(50_000_000)
            .build()
            .unwrap_or_else(|e| panic!("{}: {e}", self.name))
    }
    fn stands(&self, text: &str, at: usize) -> bool {
        let Some(class) = self.before.get(1..) else { return true };
        static CLASSES: LazyLock<std::sync::Mutex<std::collections::HashMap<&'static str, &'static regex::Regex>>> = LazyLock::new(Default::default);
        let Some(c) = text[..at].chars().next_back() else { return self.before.starts_with('-') };
        let known = *CLASSES.lock().unwrap().entry(class).or_insert_with(|| Box::leak(Box::new(regex::Regex::new(&format!(r"\A(?:{class})\z")).unwrap())));
        known.is_match(c.encode_utf8(&mut [0; 4])) == self.before.starts_with('+')
    }
    fn spans(&self, text: &str, from: usize, place: Place) -> Option<Vec<Span>> {
        match self.engine(text, place) {
            Fast(r) => {
                let mut from = from;
                loop {
                    let c = r.captures_at(text, from)?;
                    let whole = c.get(0)?;
                    if self.stands(text, whole.start()) {
                        let skip = usize::from(self.tail);
                        return Some((skip..c.len()).map(|i| c.get(i).map(|m| (m.start(), m.end()))).collect());
                    }
                    if place != Place::Any {
                        return None;
                    }
                    from = whole.start() + text[whole.start()..].chars().next()?.len_utf8();
                }
            }
            Exact(r) => {
                let c = r.captures_from_pos(text, from).unwrap_or_else(|e| panic!("{}: {e}", self.name))?;
                let whole = c.get(0)?;
                (place == Place::Any || whole.start() == from).then(|| (0..c.len()).map(|i| c.get(i).map(|m| (m.start(), m.end()))).collect())
            }
        }
    }
    fn found<'t>(&self, text: &'t str, spans: Option<Vec<Span>>) -> Option<Match<'t>> {
        spans.map(|spans| Match { text, spans, groups: self.groups })
    }
    /// `bool(pattern.search(text))`.
    pub fn is(&self, text: &str) -> bool {
        match self.engine(text, Place::Any) {
            Fast(r) if self.before.is_empty() => r.is_match(text),
            _ => self.spans(text, 0, Place::Any).is_some(),
        }
    }
    pub fn search<'t>(&self, text: &'t str) -> Option<Match<'t>> {
        self.found(text, self.spans(text, 0, Place::Any))
    }
    /// `pattern.search(text, pos)`: what stands before `from` is still seen by `^`, `\b` and look-behind.
    pub fn search_from<'t>(&self, text: &'t str, from: usize) -> Option<Match<'t>> {
        self.found(text, self.spans(text, from, Place::Any))
    }
    /// `pattern.match(text)`.
    pub fn starts<'t>(&self, text: &'t str) -> Option<Match<'t>> {
        if self.is_fast(text, Place::Start) {
            return self.found(text, self.spans(text, 0, Place::Start));
        }
        self.found(text, self.spans(text, 0, Place::Start))
    }
    /// `pattern.fullmatch(text)`.
    pub fn whole<'t>(&self, text: &'t str) -> Option<Match<'t>> {
        self.found(text, self.spans(text, 0, Place::Whole))
    }
    /// `pattern.finditer(text)`.
    pub fn each<'t>(&self, text: &'t str) -> Vec<Match<'t>> {
        let (mut out, mut at, mut last_empty) = (vec![], 0, false);
        while at <= text.len() {
            let Some(found) = self.after(text, at, last_empty) else { break };
            let (start, end) = found[0].unwrap();
            last_empty = start == end;
            at = end;
            out.push(Match { text, spans: found, groups: self.groups });
        }
        out
    }
    /// The next match from `at`, which after an empty match there must not be empty again.
    fn after(&self, text: &str, at: usize, last_empty: bool) -> Option<Vec<Span>> {
        let found = self.spans(text, at, Place::Any)?;
        if !last_empty || found[0] != Some((at, at)) {
            return Some(found);
        }
        debug_assert!(self.marks & EMPTY != 0);
        // A pattern of look-around alone never matches more than nothing: it does not build in this form.
        // `\G` holds it at `at`: without it the engine looks through the rest of the text after every empty match.
        let longer = self.longer.get_or_init(|| {
            fancy_regex::RegexBuilder::new(&format!(r"\G(?:{})", self.exact)).find_not_empty(true).backtrack_limit(50_000_000).build().ok()
        });
        if let Some(c) = longer.as_ref().and_then(|r| r.captures_from_pos(text, at).ok().flatten()) {
            return Some((0..c.len()).map(|i| c.get(i).map(|m| (m.start(), m.end()))).collect());
        }
        let next = at + text[at..].chars().next()?.len_utf8();
        self.spans(text, next, Place::Any)
    }
    /// `pattern.findall(text)` for a pattern without groups or with one: the text of the match or of its group.
    pub fn all<'t>(&self, text: &'t str) -> Vec<&'t str> {
        self.each(text).iter().map(|m| if m.len() > 1 { m.at(1) } else { m.all() }).collect()
    }
    /// `pattern.sub(f, text)`.
    pub fn sub<'t>(&self, text: &'t str, mut f: impl FnMut(&Match<'t>, &mut String)) -> Cow<'t, str> {
        self.subn(text, usize::MAX, &mut f).0
    }
    /// `pattern.sub(literal, text)`; no `\1` in it.
    pub fn put<'t>(&self, text: &'t str, with: &str) -> Cow<'t, str> {
        self.sub(text, |_, out| out.push_str(with))
    }
    /// `pattern.subn(f, text, count)`.
    pub fn subn<'t>(&self, text: &'t str, count: usize, f: &mut dyn FnMut(&Match<'t>, &mut String)) -> (Cow<'t, str>, usize) {
        let (mut out, mut at, mut n) = (String::new(), 0, 0);
        for m in self.each(text).iter().take(count) {
            out.push_str(&text[at..m.start()]);
            f(m, &mut out);
            at = m.end();
            n += 1;
        }
        if n == 0 {
            return (Cow::Borrowed(text), 0);
        }
        out.push_str(&text[at..]);
        (Cow::Owned(out), n)
    }
    /// `pattern.split(text)`, the groups between the pieces as in Python.
    pub fn split<'t>(&self, text: &'t str) -> Vec<Option<&'t str>> {
        let (mut out, mut at) = (vec![], 0);
        for m in self.each(text) {
            out.push(Some(&text[at..m.start()]));
            out.extend((1..m.len()).map(|i| m.get(i)));
            at = m.end();
        }
        out.push(Some(&text[at..]));
        out
    }
    /// For the bench: every match with one engine only.
    pub fn trial(&self, text: &str, exact: bool) -> usize {
        if exact {
            return self.engines[3].get_or_init(|| Exact(self.exact_engine("", ""))).count(text);
        }
        self.each(text).len()
    }
}
impl Engine {
    fn count(&self, text: &str) -> usize {
        match self {
            Fast(r) => r.find_iter(text).count(),
            Exact(r) => r.find_iter(text).count(),
        }
    }
}
/// `re.escape`, for a pattern made while running (`dynamic`).
pub fn escape(text: &str) -> String {
    regex::escape(text)
}
/// A pattern made while running, in Rust's syntax. Write `[\p{L}\p{N}_]` for Python's `\w` and `[\s\x1c-\x1f]` for its `\s`.
pub fn dynamic(pattern: &str) -> fancy_regex::Regex {
    fancy_regex::Regex::new(pattern).unwrap_or_else(|e| panic!("{pattern}: {e}"))
}
