//! Python's string and number rules, one function for each method hearth's page read uses.
//!
//! Lengths and positions in hearth count characters; a Rust `&str` counts bytes. `chars`, `head`, `from`, `cut` and
//! `index` count characters. Never slice a `&str` by a number that came from the Python source.
use crate::tables::{
    ALNUM, ALPHA, CLASSES, DECIMAL, DIGIT, ENTITIES, FOLDED, FORMAT, HIDDEN, LOWER, LOWERED, NFKD, NO_CHARACTER, PAIRS, UNKNOWN, UPPER, UPPERED, WRONG_NUMBERS, ZEROS,
};
use std::borrow::Cow;

/// `str.isspace` and `\s`.
pub fn space(c: char) -> bool {
    matches!(c, '\t'..='\r' | '\x1c'..='\x20' | '\u{85}' | '\u{a0}' | '\u{1680}' | '\u{2000}'..='\u{200a}'
        | '\u{2028}' | '\u{2029}' | '\u{202f}' | '\u{205f}' | '\u{3000}')
}
fn within(table: &[(u32, u32)], c: char) -> bool {
    let c = c as u32;
    let i = table.partition_point(|r| r.1 < c);
    i < table.len() && table[i].0 <= c
}
/// `str.isalpha` of one character: `[^\W\d_]`, the letters.
pub fn alpha(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_alphabetic() } else { within(ALPHA, c) }
}
/// `str.isalnum` of one character: `[^\W_]`.
pub fn alnum(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_alphanumeric() } else { within(ALNUM, c) }
}
/// `\w`.
pub fn word(c: char) -> bool {
    c == '_' || alnum(c)
}
/// `str.isdecimal` of one character: `\d`.
pub fn decimal(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_digit() } else { within(DECIMAL, c) }
}
/// `str.isdigit` of one character: `²` too, which `int()` refuses.
pub fn digit(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_digit() } else { within(DIGIT, c) }
}
pub fn upper_letter(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_uppercase() } else { within(UPPER, c) }
}
pub fn lower_letter(c: char) -> bool {
    if c.is_ascii() { c.is_ascii_lowercase() } else { within(LOWER, c) }
}
/// `str.isprintable` of one character.
pub fn printable(c: char) -> bool {
    if c.is_ascii() { (' '..='~').contains(&c) } else { !within(HIDDEN, c) }
}
/// A character that this Python's tables do not know: its class may differ here, so Python reads the page.
pub fn unknown(s: &str) -> bool {
    !s.is_ascii() && s.chars().any(|c| c >= '\u{378}' && within(UNKNOWN, c))
}
/// `text != "" and all(kind(c) for c in text)`: `isdecimal(t)` is `every(t, decimal)`.
pub fn every(s: &str, kind: impl Fn(char) -> bool) -> bool {
    !s.is_empty() && s.chars().all(kind)
}
/// `str.isupper`: a cased letter, and none in lower case.
pub fn is_upper(s: &str) -> bool {
    s.chars().any(upper_letter) && !s.chars().any(|c| lower_letter(c) || title_letter(c))
}
pub fn is_lower(s: &str) -> bool {
    s.chars().any(lower_letter) && !s.chars().any(|c| upper_letter(c) || title_letter(c))
}
fn title_letter(c: char) -> bool {
    matches!(c as u32, 0x1c5 | 0x1c8 | 0x1cb | 0x1f2 | 0x1f88..=0x1f8f | 0x1f98..=0x1f9f | 0x1fa8..=0x1faf | 0x1fbc | 0x1fcc | 0x1ffc)
}

/// `s.split()`.
pub fn split(s: &str) -> impl Iterator<Item = &str> {
    s.split(space).filter(|w| !w.is_empty())
}
/// `" ".join(s.split())`.
pub fn squash(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for w in split(s) {
        if !out.is_empty() {
            out.push(' ');
        }
        out.push_str(w);
    }
    out
}
pub fn strip(s: &str) -> &str {
    s.trim_matches(space)
}
pub fn lstrip(s: &str) -> &str {
    s.trim_start_matches(space)
}
pub fn rstrip(s: &str) -> &str {
    s.trim_end_matches(space)
}
/// `s.strip(" ¶#")`.
pub fn strip_of<'a>(s: &'a str, set: &str) -> &'a str {
    s.trim_matches(|c| set.contains(c))
}
/// `s.splitlines()`: also breaks at U+000B, U+000C, U+001C to U+001E, U+0085, U+2028 and U+2029.
pub fn lines(s: &str) -> Vec<&str> {
    let (mut out, mut at) = (vec![], 0);
    let mut it = s.char_indices().peekable();
    while let Some((i, c)) = it.next() {
        if matches!(c, '\n' | '\r' | '\x0b' | '\x0c' | '\x1c'..='\x1e' | '\u{85}' | '\u{2028}' | '\u{2029}') {
            out.push(&s[at..i]);
            at = i + c.len_utf8();
            if c == '\r' && it.next_if(|n| n.1 == '\n').is_some() {
                at += 1;
            }
        }
    }
    if at < s.len() {
        out.push(&s[at..]);
    }
    out
}
/// `a, mark, b = s.partition(mark)`: the third is "" when the mark is missing, and the flag false.
pub fn partition<'a>(s: &'a str, mark: &str) -> (&'a str, bool, &'a str) {
    s.split_once(mark).map_or((s, false, ""), |(a, b)| (a, true, b))
}
pub fn rpartition<'a>(s: &'a str, mark: &str) -> (&'a str, bool, &'a str) {
    s.rsplit_once(mark).map_or(("", false, s), |(a, b)| (a, true, b))
}

/// `len(s)`.
pub fn chars(s: &str) -> usize {
    if s.is_ascii() { s.len() } else { s.chars().count() }
}
/// The byte where character `n` starts, or the end.
fn byte(s: &str, n: usize) -> usize {
    if s.is_ascii() { n.min(s.len()) } else { s.char_indices().nth(n).map_or(s.len(), |x| x.0) }
}
/// `s[:n]`.
pub fn head(s: &str, n: usize) -> &str {
    &s[..byte(s, n)]
}
/// `s[n:]`.
pub fn from(s: &str, n: usize) -> &str {
    &s[byte(s, n)..]
}
/// `s[a:b]`.
pub fn cut(s: &str, a: usize, b: usize) -> &str {
    if b <= a { "" } else { head(from(s, a), b - a) }
}
/// `s[-n:]`.
pub fn tail(s: &str, n: usize) -> &str {
    from(s, chars(s).saturating_sub(n))
}
/// The number of characters before byte `at`: a match offset as Python counts it.
pub fn index(s: &str, at: usize) -> usize {
    chars(&s[..at])
}

fn change(s: &str, table: &[(u32, &str)], ascii: impl Fn(char) -> char, out: &mut String) {
    for c in s.chars() {
        if c.is_ascii() {
            out.push(ascii(c));
        } else if let Ok(i) = table.binary_search_by_key(&(c as u32), |f| f.0) {
            out.push_str(table[i].1);
        } else {
            out.push(c);
        }
    }
}
/// Append `s.casefold()`.
pub fn fold_into(s: &str, out: &mut String) {
    change(s, FOLDED, |c| c.to_ascii_lowercase(), out);
}
pub fn fold(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    fold_into(s, &mut out);
    out
}
/// `s.lower()`. A capital sigma that ends a word becomes a final sigma, as in Python.
pub fn lower(s: &str) -> Cow<'_, str> {
    if s.is_ascii() {
        return if s.bytes().any(|b| b.is_ascii_uppercase()) { Cow::Owned(s.to_ascii_lowercase()) } else { Cow::Borrowed(s) };
    }
    if s.contains('Σ') {
        return Cow::Owned(s.to_lowercase());
    }
    let mut out = String::with_capacity(s.len());
    change(s, LOWERED, |c| c.to_ascii_lowercase(), &mut out);
    Cow::Owned(out)
}
pub fn upper(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    change(s, UPPERED, |c| c.to_ascii_uppercase(), &mut out);
    out
}
/// `s.capitalize()` for text whose first letter has no special title form (ASCII, Cyrillic, most Latin).
pub fn capitalize(s: &str) -> String {
    let first = head(s, 1);
    upper(first) + &lower(from(s, 1))
}

/// `int(s)` for text that holds only decimal digits, of any script; None when it does not or is too long.
pub fn int(s: &str) -> Option<i64> {
    let mut n = 0i64;
    for c in s.chars() {
        n = n.checked_mul(10)?.checked_add(i64::from(digit_value(c)?))?;
    }
    (!s.is_empty()).then_some(n)
}
pub fn digit_value(c: char) -> Option<u32> {
    if c.is_ascii() {
        return c.to_digit(10);
    }
    let code = c as u32;
    let i = ZEROS.partition_point(|z| *z <= code);
    (i > 0 && code - ZEROS[i - 1] < 10).then(|| code - ZEROS[i - 1])
}
/// `str(x)` of a float: "1280.0", "1e+16", "nan".
pub fn float_text(x: f64) -> String {
    if !x.is_finite() {
        return if x.is_nan() { "nan".into() } else if x > 0.0 { "inf".into() } else { "-inf".into() };
    }
    let short = format!("{x:e}");
    let size = short.split('e').next().unwrap_or("").bytes().filter(u8::is_ascii_digit).count();
    // Of two equally short texts Python takes the nearer one, and the even one of two equally near.
    let near = format!("{x:.*e}", size - 1);
    let best = if near.parse() == Ok(x) { near } else { short };
    let (digits, power) = best.split_once('e').expect("an exponent");
    let power: i32 = power.parse().expect("a number");
    if !(-4..16).contains(&power) {
        return format!("{digits}e{}{:02}", if power < 0 { '-' } else { '+' }, power.abs());
    }
    let after = (size as i32 - 1 - power).max(1) as usize;
    format!("{x:.after$}")
}
/// `f"{n:,}"`.
pub fn thousands(n: i64) -> String {
    let digits = n.unsigned_abs().to_string();
    let mut out = String::from(if n < 0 { "-" } else { "" });
    for (i, d) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i).is_multiple_of(3) {
            out.push(',');
        }
        out.push(d);
    }
    out
}

fn cjk(c: char) -> bool {
    matches!(c as u32, 0x1100..=0x11ff | 0x3041..=0x3096 | 0x309d..=0x309f | 0x30a1..=0x30fa | 0x30fc..=0x30ff
        | 0x3131..=0x318e | 0x31f0..=0x31ff | 0x3400..=0x4dbf | 0x4e00..=0x9fff | 0xa960..=0xa97f | 0xac00..=0xd7a3
        | 0xd7b0..=0xd7ff | 0xf900..=0xfaff | 0xff66..=0xff9d | 0x1b000..=0x1b16f | 0x20000..=0x2fa1f | 0x30000..=0x323af)
}
/// `engine.content.has_cjk`.
pub fn has_cjk(s: &str) -> bool {
    !s.is_ascii() && s.chars().any(cjk)
}
/// `engine.content.content_units`: CJK characters one by one, plus whitespace-separated words that hold a letter or digit.
pub fn units(s: &str) -> usize {
    let (mut n, mut open) = (0, false);
    for c in s.chars() {
        if !c.is_ascii() && cjk(c) {
            n += 1;
            open = false;
        } else if space(c) {
            open = false;
        } else if !open && alnum(c) {
            n += 1;
            open = true;
        }
    }
    n
}
/// `engine.content.token_count`: whitespace-separated tokens, each CJK character one.
pub fn tokens(s: &str) -> usize {
    if s.is_ascii() || !has_cjk(s) {
        return split(s).count();
    }
    let rest: String = s.chars().map(|c| if cjk(c) { ' ' } else { c }).collect();
    s.chars().filter(|c| cjk(*c)).count() + split(&rest).count()
}
/// `\bneedle\b` anywhere in `s`, for a needle that starts and ends with a word character.
pub fn has_word(s: &str, needle: &str) -> bool {
    s.match_indices(needle).any(|(i, _)| {
        !s[..i].chars().next_back().is_some_and(word) && !s[i + needle.len()..].chars().next().is_some_and(word)
    })
}
/// `html.unescape(s)`.
pub fn unescape(s: &str) -> Cow<'_, str> {
    if !s.contains('&') {
        return Cow::Borrowed(s);
    }
    let (mut out, mut rest) = (String::with_capacity(s.len()), s);
    while let Some(i) = rest.find('&') {
        out.push_str(&rest[..i]);
        rest = &rest[i + 1..];
        let used = reference(rest, &mut out);
        if used == 0 {
            out.push('&');
        }
        rest = &rest[used..];
    }
    out.push_str(rest);
    Cow::Owned(out)
}
/// Reads the reference after an "&" into `out`; how many bytes it took, 0 when it is none.
fn reference(s: &str, out: &mut String) -> usize {
    let closed = |n: usize| n + usize::from(s[n..].starts_with(';'));
    if let Some(number) = s.strip_prefix('#') {
        let hex = number.starts_with(['x', 'X']);
        let digits = &number[usize::from(hex)..];
        let n = digits.bytes().take_while(|b| if hex { b.is_ascii_hexdigit() } else { b.is_ascii_digit() }).count();
        if n == 0 {
            return 0;
        }
        let code = u32::from_str_radix(&digits[..n], if hex { 16 } else { 10 }).unwrap_or(u32::MAX);
        if let Ok(i) = WRONG_NUMBERS.binary_search_by_key(&code, |w| w.0) {
            out.push(WRONG_NUMBERS[i].1);
        } else if NO_CHARACTER.binary_search(&code).is_err() {
            out.push(char::from_u32(code).unwrap_or('\u{fffd}'));
        }
        return closed(1 + usize::from(hex) + n);
    }
    // Python takes up to 32 characters that are none of these, then an optional ";".
    let n = s.char_indices().take(32).find(|(_, c)| matches!(c, '\t' | '\n' | '\x0c' | ' ' | '<' | '&' | '#' | ';')).map_or_else(|| head(s, 32).len(), |x| x.0);
    if n == 0 {
        return 0;
    }
    let whole = &s[..closed(n)];
    let find = |name: &str| ENTITIES.binary_search_by_key(&name, |e| e.0).ok().map(|i| ENTITIES[i].1);
    if let Some(x) = find(whole) {
        out.push_str(x);
        return whole.len();
    }
    // The longest name that starts it, at least two characters long.
    let ends: Vec<usize> = whole.char_indices().map(|x| x.0).skip(2).collect();
    if let Some((end, x)) = ends.into_iter().rev().find_map(|e| Some((e, find(&whole[..e])?))) {
        out.push_str(x);
        out.push_str(&whole[end..]);
    } else {
        out.push('&');
        out.push_str(whole);
    }
    whole.len()
}
/// Letters of the Unicode category Cf: joiners, marks of direction, the soft hyphen.
pub fn format_letter(c: char) -> bool {
    !c.is_ascii() && within(FORMAT, c)
}
fn combining(c: char) -> u8 {
    CLASSES.binary_search_by_key(&(c as u32), |x| x.0).map_or(0, |i| CLASSES[i].1)
}
/// `unicodedata.normalize("NFKC", s)`.
pub fn nfkc(s: &str) -> Cow<'_, str> {
    let mut parts: Vec<char> = vec![];
    if s.chars().all(|c| (c as u32) < 0xa0) {
        return Cow::Borrowed(s);
    }
    for c in s.chars() {
        let code = c as u32;
        if (0xac00..0xd7a4).contains(&code) {
            let i = code - 0xac00;
            let tail = i % 28;
            parts.extend([0x1100 + i / 588, 0x1161 + i % 588 / 28].into_iter().chain((tail > 0).then_some(0x11a7 + tail)).filter_map(char::from_u32));
        } else if let Some(i) = (code >= 0xa0).then(|| NFKD.binary_search_by_key(&code, |x| x.0).ok()).flatten() {
            parts.extend(NFKD[i].1.chars());
        } else {
            parts.push(c);
        }
    }
    let classes: Vec<u8> = parts.iter().map(|c| if c.is_ascii() { 0 } else { combining(*c) }).collect();
    let mut at = 0;
    while at < parts.len() {
        let end = at + classes[at..].iter().take_while(|k| **k > 0).count();
        if end > at + 1 {
            let mut marks: Vec<(u8, char)> = (at..end).map(|i| (classes[i], parts[i])).collect();
            marks.sort_by_key(|m| m.0);
            marks.into_iter().enumerate().for_each(|(i, m)| parts[at + i] = m.1);
        }
        at = end.max(at + 1);
    }
    Cow::Owned(compose(&parts))
}
fn compose(parts: &[char]) -> String {
    let mut out: Vec<char> = Vec::with_capacity(parts.len());
    // The last character that others may join, and the class of what stands between it and the next one.
    let (mut start, mut between): (Option<usize>, u8) = (None, 0);
    for c in parts.iter().copied() {
        let class = if c.is_ascii() { 0 } else { combining(c) };
        if let Some(i) = start {
            let adjacent = i + 1 == out.len();
            if (adjacent || (between < class && between > 0)) && let Some(one) = joined(out[i], c) {
                out[i] = one;
                continue;
            }
        }
        if class == 0 {
            start = Some(out.len());
        }
        between = class;
        out.push(c);
    }
    out.into_iter().collect()
}
fn joined(a: char, b: char) -> Option<char> {
    let (x, y) = (a as u32, b as u32);
    if (0x1100..0x1113).contains(&x) && (0x1161..0x1176).contains(&y) {
        return char::from_u32(0xac00 + (x - 0x1100) * 588 + (y - 0x1161) * 28);
    }
    if (0xac00..0xd7a4).contains(&x) && (x - 0xac00).is_multiple_of(28) && (0x11a8..0x11c3).contains(&y) {
        return char::from_u32(x + y - 0x11a7);
    }
    PAIRS.binary_search_by_key(&(x, y), |p| (p.0, p.1)).ok().and_then(|i| char::from_u32(PAIRS[i].2))
}
