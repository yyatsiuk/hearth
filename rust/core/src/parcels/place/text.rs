//! `engine.extract.place.text`: the page's drawn text as lines, and what is read from them.
use super::Line;
use crate::data::place_text::{BREAKS, HEADINGS, LINE_CHARS, SKIP};
use crate::fail::{Fail, R};
use crate::names::t;
use crate::page::Page;
use crate::patterns::place_text::{FIGURE, HOURS_LABEL, HOURS_LINE, SITE, STATUS, TEL_DIGITS};
use crate::py;
use crate::tree::{Id, Tree};

/// Python's stack gives out on a page nested about this deep.
pub(super) const DEEPEST: usize = 600;

fn drawn(t: &Tree, root: Id) -> bool {
    t.walk(root).any(|n| t.boxed(n))
}

struct Lines<'a> {
    t: &'a Tree,
    drawn: bool,
    lines: Vec<Line>,
    parts: Vec<&'a str>,
    in_heading: usize,
    section: String,
}

impl<'a> Lines<'a> {
    fn flush(&mut self) {
        let text = py::squash(&self.parts.join(" "));
        self.parts.clear();
        if text.is_empty() {
            return;
        }
        let heading = self.in_heading > 0;
        if heading {
            self.section = text.clone();
        }
        self.lines.push(Line { text, heading, section: self.section.clone() });
    }

    fn visit(&mut self, n: Id, depth: usize) -> R<()> {
        let tree = self.t;
        if depth > DEEPEST {
            return Err(Fail::Python("a page nested deeper than Python's stack"));
        }
        if tree.tag(n) == t::TEXT {
            if !self.drawn || tree.boxed(n) {
                self.parts.push(tree.text(n));
            }
            return Ok(());
        }
        let hidden = tree.style(n, "display") == Some("none") || tree.style(n, "visibility") == Some("hidden");
        if SKIP.has(tree.tag(n)) || hidden || tree.frame_url(n).is_some_and(|u| !u.is_empty()) {
            return Ok(());
        }
        let block = BREAKS.has(tree.tag(n));
        if block {
            self.flush();
        }
        let heading = usize::from(HEADINGS.has(tree.tag(n)));
        self.in_heading += heading;
        for child in tree.kids(n) {
            self.visit(*child, depth + 1)?;
        }
        if block {
            self.flush(); // before leaving a heading, so its line is marked as one
        }
        self.in_heading -= heading;
        Ok(())
    }
}

/// The page's drawn text, one entry per line, each with its heading.
pub fn page_lines(t: &Tree, page: &Page) -> R<Vec<Line>> {
    let mut reader = Lines { t, drawn: drawn(t, page.root), lines: vec![], parts: vec![], in_heading: 0, section: String::new() };
    reader.visit(page.root, 0)?;
    reader.flush();
    Ok(reader.lines.into_iter().filter(|line| py::chars(&line.text) <= 2000).collect())
}

fn short(text: &str) -> bool {
    py::chars(text) as i64 <= LINE_CHARS
}

/// `dict.fromkeys`: each once, in the order of first appearance.
pub(super) fn unique<'a>(found: impl IntoIterator<Item = &'a str>) -> Vec<&'a str> {
    let mut seen = std::collections::HashSet::new();
    found.into_iter().filter(|x| seen.insert(*x)).collect()
}

/// The lines under the page's own "Hours" heading, as written, joined.
pub fn written_hours(lines: &[Line]) -> String {
    for (i, line) in lines.iter().enumerate() {
        if !(line.heading && HOURS_LABEL.starts(&line.text).is_some()) {
            continue;
        }
        let mut found = vec![];
        for later in lines.iter().skip(i + 1).take(11) {
            if later.heading {
                break;
            }
            if short(&later.text) && HOURS_LINE.is(&later.text) {
                found.push(later.text.as_str());
            }
        }
        if !found.is_empty() {
            return unique(found).join(" \u{b7} ");
        }
    }
    String::new()
}

fn digits(text: &str) -> String {
    TEL_DIGITS.all(text).concat()
}

/// The number of the page's tel: links when they all name one number, else "".
pub fn link_phone(t: &Tree, page: &Page) -> String {
    let mut numbers: Vec<(String, String)> = vec![];
    let drawn = drawn(t, page.root);
    for n in t.walk(page.root) {
        let href = t.at(n, "href");
        if t.name(n) != "a" || py::lower(py::head(href, 4)) != "tel:" || (drawn && !t.boxed(n)) {
            continue;
        }
        let all = digits(href);
        let number = py::tail(&all, 10);
        let texts: String = t.walk(n).filter(|k| t.tag(*k) == t::TEXT).map(|k| t.text(k)).collect();
        let label = py::squash(&texts);
        let shown = if !number.is_empty() && digits(&label).contains(number) { label } else { py::from(href, 4).to_string() };
        if py::chars(number) >= 7 && !numbers.iter().any(|x| x.0 == number) {
            numbers.push((number.to_string(), shown));
        }
    }
    if numbers.len() == 1 { numbers.remove(0).1 } else { String::new() }
}

/// A line saying the place is temporarily or permanently closed, as the page writes it.
pub fn stated_status(lines: &[Line]) -> String {
    lines.iter().find(|l| STATUS.starts(&l.text).is_some()).map_or_else(String::new, |l| l.text.clone())
}

/// Whether the page's text gives a rating figure for a named review site.
pub fn per_site_ratings(lines: &[Line]) -> bool {
    for (i, line) in lines.iter().enumerate() {
        if !SITE.is(&line.text) || !short(&line.text) {
            continue;
        }
        let near: Vec<&str> = lines.iter().skip(i).take(3).map(|l| l.text.as_str()).collect();
        if FIGURE.is(&near.join(" ")) {
            return true;
        }
    }
    false
}
