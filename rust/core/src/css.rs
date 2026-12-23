//! `CellStyles`: which single classes a page's own style sheets hide at 1280 px.
use crate::py::{chars, space, strip, word};
use std::collections::{HashMap, HashSet};

const WIDTH: f64 = 1280.0;
const MAX_SHEET_CHARS: isize = 2_000_000;

#[derive(Clone, Copy)]
struct Rule {
    important: bool,
    order: u32,
    hidden: bool,
}
pub struct Sheet<'a> {
    table: HashMap<&'a str, Rule>,
    showable: HashSet<&'a str>,
}
fn name_char(c: char) -> bool {
    c == '-' || word(c)
}
fn ci_prefix(s: &str, p: &str) -> bool {
    s.len() >= p.len() && s.as_bytes()[..p.len()].eq_ignore_ascii_case(p.as_bytes())
}
fn trim(s: &str) -> &str {
    s.trim_start_matches(space)
}
/// `\.(-?[_a-zA-Z][\w-]*)` at the start of `s`: the class name.
fn class_at(s: &str) -> Option<&str> {
    let s = s.strip_prefix('.')?;
    let body = s.strip_prefix('-').unwrap_or(s);
    if !body.starts_with(|c: char| c == '_' || c.is_ascii_alphabetic()) {
        return None;
    }
    Some(&s[..s.find(|c: char| !name_char(c)).unwrap_or(s.len())])
}
fn only_media(s: &str) -> bool {
    let rest = if ci_prefix(s, "only") && s[4..].starts_with(space) { trim(&s[4..]) } else { s };
    rest.eq_ignore_ascii_case("screen") || rest.eq_ignore_ascii_case("all")
}
/// One `(min-width: 600px)` comparison at the start of `s`: whether it holds, and its length.
fn compare(s: &str) -> Option<(bool, usize)> {
    let mut r = trim(s.strip_prefix('(')?);
    let min = ci_prefix(r, "min-");
    if min || ci_prefix(r, "max-") {
        r = &r[4..];
    }
    if !ci_prefix(r, "width") {
        return None;
    }
    r = trim(&r[5..]);
    let op = ["<=", ">=", "<", ">", ":"].into_iter().find(|o| r.starts_with(o))?;
    r = trim(&r[op.len()..]);
    let digits = |s: &str| s.bytes().take_while(u8::is_ascii_digit).count();
    let mut n = digits(r);
    if n == 0 {
        return None;
    }
    if r[n..].starts_with('.') && digits(&r[n + 1..]) > 0 {
        n += 1 + digits(&r[n + 1..]);
    }
    let v: f64 = r[..n].parse().ok()?;
    r = &r[n..];
    if !ci_prefix(r, "px") {
        return None;
    }
    r = trim(&r[2..]).strip_prefix(')')?;
    let ok = match op {
        "<=" => WIDTH <= v,
        ">=" => WIDTH >= v,
        "<" => WIDTH < v,
        ">" => WIDTH > v,
        _ if min => WIDTH >= v,
        _ => WIDTH <= v,
    };
    Some((ok, s.len() - r.len()))
}
fn holds(prelude: &str) -> bool {
    let condition = strip(prelude);
    let low = condition.to_ascii_lowercase();
    if low.contains(',') || crate::py::has_word(&low, "or") || crate::py::has_word(&low, "not") {
        return false;
    }
    let at = condition.find('(').unwrap_or(condition.len());
    let (head, body) = (strip(&condition[..at]), &condition[at..]);
    let bare = if head.len() > 3 && head.get(head.len() - 3..).is_some_and(|e| e.eq_ignore_ascii_case("and")) && head[..head.len() - 3].ends_with(space) {
        strip(&head[..head.len() - 3])
    } else {
        head
    };
    if !(only_media(head) || only_media(bare) || head.chars().all(name_char)) {
        return false;
    }
    if strip(body).is_empty() && only_media(head) {
        return true;
    }
    let (mut left, mut any, mut result, mut i) = (String::new(), false, true, 0);
    while i < body.len() {
        if let Some((ok, n)) = compare(&body[i..]) {
            any = true;
            result &= ok;
            i += n;
        } else {
            let c = body[i..].chars().next().unwrap();
            left.push(c);
            i += c.len_utf8();
        }
    }
    // `\s+and\s+` counts as a space.
    let mut rest = String::new();
    let mut s = left.as_str();
    while !s.is_empty() {
        let t = trim(s);
        if t.len() < s.len() && ci_prefix(t, "and") && t[3..].starts_with(space) {
            rest.push(' ');
            s = trim(&t[3..]);
        } else {
            let c = s.chars().next().unwrap();
            rest.push(c);
            s = &s[c.len_utf8()..];
        }
    }
    any && result && rest.chars().all(|c| "() \t\n".contains(c))
}
/// The last `display: value` of a rule body: (hidden, important).
fn display(body: &str) -> Option<(bool, bool)> {
    let b = body.as_bytes();
    let (mut found, mut from, mut i) = (None, 0, 0);
    while i + 7 <= b.len() {
        if !(b[i] | 32 == b'd' && b[i..i + 7].eq_ignore_ascii_case(b"display")) {
            i += 1;
            continue;
        }
        let at = i;
        i += 7;
        let before = body[..at].chars().next_back();
        let free = match before {
            None => true,
            Some(c) => (c == ';' || c == '{' || space(c)) && at - c.len_utf8() >= from,
        };
        let Some(r) = free.then(|| trim(&body[at + 7..])).and_then(|r| r.strip_prefix(':')) else { continue };
        let r = trim(r);
        let n = r.find(|c: char| !name_char(c)).unwrap_or(r.len());
        if n == 0 {
            continue;
        }
        let mut t = trim(&r[n..]);
        let important = ci_prefix(t, "!important");
        if important {
            t = trim(&t[10..]);
        }
        if t.is_empty() || t.starts_with(';') {
            found = Some((r[..n].eq_ignore_ascii_case("none"), important));
            from = body.len() - t.len();
        }
    }
    found
}
impl<'a> Sheet<'a> {
    /// `sheets` without their comments, each with its length in characters before that.
    pub fn new(sheets: &'a [(String, usize)]) -> Self {
        let mut s = Sheet { table: HashMap::new(), showable: HashSet::new() };
        let (mut order, mut budget) = (0, MAX_SHEET_CHARS);
        for (text, size) in sheets {
            budget -= *size as isize;
            if budget < 0 {
                break;
            }
            s.rules(text, &mut order);
        }
        s
    }
    fn rules(&mut self, text: &'a str, order: &mut u32) {
        let b = text.as_bytes();
        let mut position = 0;
        while let Some(brace) = text.get(position..).and_then(|t| t.find('{')).map(|i| i + position) {
            let prelude = strip(&text[position..brace]);
            let mut depth = 0;
            let end = (brace..b.len())
                .find(|&i| {
                    depth += (b[i] == b'{') as i32 - (b[i] == b'}') as i32;
                    b[i] == b'}' && depth == 0
                })
                .unwrap_or(b.len());
            let body = &text[brace + 1..end.max(brace + 1)];
            position = end + 1;
            if let Some(at) = prelude.strip_prefix('@') {
                let (name, condition) = at.split_once(' ').unwrap_or((at, ""));
                if (name.eq_ignore_ascii_case("media") || name.eq_ignore_ascii_case("container")) && holds(condition) {
                    self.rules(body, order);
                }
                continue;
            }
            let Some((hidden, important)) = display(body) else { continue };
            for selector in prelude.split(',') {
                let selector = strip(selector);
                if let Some(name) = single(selector) {
                    *order += 1;
                    let rule = Rule { important, order: *order, hidden };
                    if self.table.get(name).is_none_or(|old| (important, *order) >= (old.important, old.order)) {
                        self.table.insert(name, rule);
                    }
                } else if !hidden {
                    let last = selector.rfind(|c: char| space(c) || ">+~".contains(c)).map_or(0, |i| {
                        i + selector[i..].chars().next().unwrap().len_utf8()
                    });
                    let mut rest = &selector[last..];
                    while let Some(i) = rest.find('.') {
                        rest = &rest[i..];
                        let name = class_at(rest).unwrap_or("");
                        if !name.is_empty() {
                            self.showable.insert(name);
                        }
                        rest = &rest[1 + name.len()..];
                    }
                }
            }
        }
    }
    pub fn hides(&self, class: &str) -> bool {
        let mut any = false;
        let mut best: Option<(u32, bool)> = None;
        for c in crate::py::split(class) {
            any = true;
            if c == "mw-hidden-cats-hidden" || c == "printfooter" {
                return true;
            }
            if let Some((floor, none)) = utility(c)
                && best.is_none_or(|b| floor >= b.0)
            {
                best = Some((floor, none));
            }
        }
        if let Some((_, none)) = best {
            return none;
        }
        if !any || self.table.is_empty() {
            return false;
        }
        crate::py::split(class)
            .filter_map(|c| self.table.get(c).map(|r| (r, c)))
            .max_by_key(|(r, _)| (r.important, r.order))
            .is_some_and(|(r, c)| r.hidden && !self.showable.contains(c))
    }
}
/// `\.(name)(?:\[[^\]]*\])*` as the whole selector.
fn single(selector: &str) -> Option<&str> {
    let name = class_at(selector)?;
    let mut rest = &selector[1 + name.len()..];
    while let Some(r) = rest.strip_prefix('[') {
        rest = &r[r.find(']')? + 1..];
    }
    rest.is_empty().then_some(name)
}
fn utility(token: &str) -> Option<(u32, bool)> {
    let rest = token.strip_prefix("d-")?;
    let plain = |s: &str| !s.is_empty() && s.bytes().all(|b| b == b'-' || b.is_ascii_lowercase());
    for (name, floor) in [("sm-", 576), ("md-", 768), ("lg-", 992), ("xl-", 1200), ("xxl-", 1400)] {
        if let Some(value) = rest.strip_prefix(name).filter(|v| plain(v)) {
            return (floor as f64 <= WIDTH).then_some((floor, value == "none"));
        }
    }
    plain(rest).then_some((0, rest == "none"))
}
pub fn without_comments(s: String) -> (String, usize) {
    let size = chars(&s);
    if !s.contains("/*") {
        return (s, size);
    }
    let (mut out, mut rest) = (String::with_capacity(s.len()), s.as_str());
    while let Some(i) = rest.find("/*") {
        let Some(end) = rest[i + 2..].find("*/") else { break };
        out += &rest[..i];
        rest = &rest[i + 2 + end + 2..];
    }
    out += rest;
    (out, size)
}
