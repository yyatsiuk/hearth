//! `engine.extract.place.own_words`: the reader's own store and place inside one line of text.
//! Positions are bytes here and characters in `Span`, as Python has them.
use super::Span;
use crate::data::place_own_words::{ABBREVIATIONS, BREAKS, DASHES, EDGES, JOINS, LABELS, LINE_LIMIT, MAX_WORDS, OPTIONS, STOP};
use crate::fail::R;
use crate::patterns::place_own_words as p;
use crate::py;
use crate::re::Re;

const STORE: &str = "store";
const PLACE: &str = "place";

/// The lead, the kind it names, and whether the place must hold a postal code.
static LEADS: [(&Re, &str, bool); 8] = [
    (&p::LEADS_1, STORE, false),
    (&p::LEADS_2, STORE, false),
    (&p::LEADS_3, STORE, false),
    (&p::LEADS_4, STORE, false),
    (&p::LEADS_5, STORE, false),
    (&p::LEADS_6, PLACE, false),
    (&p::LEADS_7, PLACE, false),
    (&p::LEADS_8, PLACE, true),
];

struct Run<'a> {
    start: usize,
    end: usize,
    words: Vec<&'a str>,
    coded: bool,
}

fn word(raw: &str) -> &str {
    py::strip_of(raw, EDGES)
}

fn lower_in(word: &str, held: &[&str]) -> bool {
    held.contains(&&*py::lower(word))
}

/// How a word can take part in a place: postal, name, number, join, or not at all.
fn kind(word: &str) -> &'static str {
    if p::POSTAL.whole(word).is_some() {
        return "postal";
    }
    if p::CAP.whole(word).is_some() && !lower_in(word, STOP) {
        return "name";
    }
    if p::NUMBER.whole(word).is_some() {
        return "number";
    }
    if lower_in(word, JOINS) { "join" } else { "" }
}

/// The runs of non-blanks from `start`, each with where it begins.
fn tokens(text: &str, start: usize) -> impl Iterator<Item = (usize, &str)> {
    let mut at = start;
    std::iter::from_fn(move || {
        let rest = &text[at..];
        let from = at + rest.find(|c| !py::space(c))?;
        let end = text[from..].find(py::space).map_or(text.len(), |i| from + i);
        at = end;
        Some((from, &text[from..end]))
    })
}

/// The place that starts at `start`: names, postal codes, numbers and joins between.
fn run(text: &str, start: usize) -> Option<Run<'_>> {
    let mut kept: Vec<(usize, &str, &str)> = vec![];
    for (offset, raw) in tokens(text, start) {
        let w = word(raw);
        // A dash joins two parts of one place: "Jordan - Springfield 00000".
        let k = if DASHES.contains(&raw) {
            "join"
        } else if !w.is_empty() && !raw.starts_with(|c| BREAKS.contains(c)) {
            kind(w)
        } else {
            ""
        };
        if k.is_empty() {
            break;
        }
        kept.push((offset, raw, k));
        if raw.ends_with(['.', ';', ':', '\u{b7}', '\u{2022}', '|']) && !lower_in(w, ABBREVIATIONS) {
            break;
        }
    }
    while kept.last().is_some_and(|x| x.2 == "number" || x.2 == "join") {
        kept.pop();
    }
    let &(offset, raw, _) = kept.last()?;
    let end = offset + raw.trim_end_matches(|c| EDGES.contains(c)).len();
    Some(Run { start: kept[0].0, end, words: kept.iter().map(|x| word(x.1)).collect(), coded: kept.iter().any(|x| x.2 == "postal") })
}

fn named(run: &Run, postal: bool) -> bool {
    if run.words.len() as i64 > MAX_WORDS || lower_in(run.words[0], OPTIONS) {
        return false;
    }
    if run.words.iter().any(|w| p::NAMED_1.is(w)) {
        return false; // "Walmart.com" is the seller, not a place
    }
    if postal || run.coded {
        return run.coded;
    }
    run.words.iter().any(|w| p::CAP.whole(w).is_some() && !lower_in(w, LABELS))
}

/// A span given in bytes, in Python's count of characters.
fn span(text: &str, start: usize, end: usize, kind: &str) -> Span {
    let first = py::chars(&text[..start]);
    Span { start: first, end: first + py::chars(&text[start..end]), kind: kind.to_string() }
}

/// Each place a line states after a lead ("Pickup at", "Ship to"), in order.
pub fn statements(text: &str) -> Vec<Span> {
    if text.is_empty() || py::chars(text) as i64 > LINE_LIMIT {
        return vec![];
    }
    let mut found = vec![];
    for (pattern, kind, postal) in LEADS {
        for m in pattern.each(text) {
            if let Some(r) = run(text, m.end())
                && r.start == m.end()
                && named(&r, postal)
            {
                found.push(span(text, r.start, r.end, kind));
            }
        }
    }
    apart(found)
}

fn apart(mut spans: Vec<Span>) -> Vec<Span> {
    spans.sort_by(|a, b| a.start.cmp(&b.start).then(b.end.cmp(&a.end)));
    let mut kept: Vec<Span> = vec![];
    for s in spans {
        if kept.last().is_none_or(|last| s.start >= last.end) {
            kept.push(s);
        }
    }
    kept
}

fn segments(text: &str) -> Vec<(usize, usize)> {
    let (mut out, mut start) = (vec![], 0);
    for m in p::SEGMENTS.each(text) {
        out.push((start, m.start()));
        start = m.end();
    }
    out.push((start, text.len()));
    out
}

/// The places a store or location widget shows with no lead ("Springfield Mall").
pub fn widget_places(text: &str) -> R<Vec<Span>> {
    let mut found = vec![];
    for (start, end) in segments(text) {
        let piece = &text[start..end];
        let skip = piece.len() - py::lstrip(piece).len();
        let Some(r) = run(&text[..end], start + skip) else { continue };
        if r.start != start + skip || !named(&r, false) {
            continue;
        }
        let rest = py::strip_of(&text[r.end..end], &format!("{EDGES} "));
        if py::split(rest).next().is_none_or(|first| lower_in(word(first), STOP)) {
            found.push(span(text, r.start, r.end, if r.coded { PLACE } else { STORE }));
        }
    }
    Ok(apart(found))
}

/// Every run of names and postal codes that names a place, wherever it stands.
pub fn place_runs(text: &str) -> R<Vec<Span>> {
    let mut found = vec![];
    let mut position = 0;
    for (offset, _) in tokens(text, 0) {
        if offset < position {
            continue;
        }
        if let Some(r) = run(text, offset)
            && r.start == offset
        {
            position = r.end;
            if named(&r, false) {
                found.push(span(text, r.start, r.end, if r.coded { PLACE } else { STORE }));
            }
        }
    }
    Ok(found)
}

/// An aria-label, title or alt that names the reader's place: "Store: Springfield Mall".
pub fn place_label(value: &str) -> R<bool> {
    let text = py::squash(value);
    Ok(p::PLACED.is(&text) || !statements(&text).is_empty() || (p::SELECTED.is(&text) && !place_runs(&text)?.is_empty()))
}
