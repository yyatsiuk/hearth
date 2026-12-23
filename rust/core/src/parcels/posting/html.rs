//! `engine.html`: an HTML fragment as content values. The reader below is the part of Python's `HTMLParser` (3.13)
//! that the handlers of `_Fragment` see. Declarations, processing instructions, CDATA and a construct the text ends
//! inside of are left to Python.
use crate::data::html::{DROP, VOID};
use crate::fail::{Fail, R};
use crate::py::{lower, strip, unescape};
use crate::tables::ENTITIES;
use crate::tree::{set, Id, Kind, Tree};

const OPEN: Fail = Fail::Python("HTML that ends inside a tag or comment");
const DECLARED: Fail = Fail::Python("HTML with a declaration, processing instruction or CDATA");
/// `CDATA_CONTENT_ELEMENTS`, `plaintext` and `RCDATA_CONTENT_ELEMENTS`: true where references are read.
const RAW: &[(&str, bool)] = &[("script", false), ("style", false), ("xmp", false), ("iframe", false), ("noembed", false), ("noframes", false), ("plaintext", false), ("textarea", true), ("title", true)];

type Attrs = Vec<(String, String)>;

fn blank(c: u8) -> bool {
    matches!(c, b'\t' | b'\n' | b'\r' | 12 | b' ')
}
fn run(s: &[u8], mut i: usize, keep: impl Fn(u8) -> bool) -> usize {
    while i < s.len() && keep(s[i]) {
        i += 1;
    }
    i
}
/// `(?:[\t\n\r\f ]|/(?!>))*`
fn gap(s: &[u8], mut i: usize) -> usize {
    while i < s.len() && (blank(s[i]) || (s[i] == b'/' && s.get(i + 1) != Some(&b'>'))) {
        i += 1;
    }
    i
}
/// One attribute of `attrfind_tolerant` or `locatetagend`: the end of the name, the value's span and the end.
struct Attr {
    name_end: usize,
    value: Option<(usize, usize)>,
    end: usize,
}
fn attribute(s: &[u8], i: usize) -> Option<Attr> {
    let after = i.checked_sub(1).map(|p| s[p]).is_some_and(|c| blank(c) || matches!(c, b'\'' | b'"' | b'/'));
    if !after || i >= s.len() || blank(s[i]) || matches!(s[i], b'/' | b'>') {
        return None;
    }
    let name_end = run(s, i + 1, |c| !blank(c) && !matches!(c, b'/' | b'=' | b'>'));
    let mut out = Attr { name_end, value: None, end: name_end };
    let eq = run(s, name_end, blank);
    if s.get(eq) == Some(&b'=') {
        let at = run(s, eq + 1, blank);
        match s.get(at) {
            Some(&q @ (b'\'' | b'"')) => {
                let close = run(s, at + 1, |c| c != q);
                if close < s.len() {
                    out.value = Some((at, close + 1));
                } else if at > eq + 1 {
                    // The pattern gives back one blank and takes an empty bare value.
                    out.value = Some((at - 1, at - 1));
                }
            }
            _ => out.value = Some((at, run(s, at, |c| !blank(c) && c != b'>'))),
        }
        if let Some((_, end)) = out.value {
            out.end = end;
        }
    }
    Some(out)
}
/// `locatetagend.match(text, i)`: where the tag ends, when it ends with ">".
fn tag_end(s: &[u8], i: usize) -> Option<usize> {
    let mut j = run(s, i + 1, |c| !blank(c) && !matches!(c, b'/' | b'>'));
    j = run(s, j, |c| blank(c) || c == b'/');
    while let Some(a) = attribute(s, j) {
        j = run(s, a.end, |c| blank(c) || c == b'/');
    }
    (s.get(j) == Some(&b'>')).then_some(j + 1)
}
/// `tagfind_tolerant.match(text, i)`: the name in lower case and where the attributes begin.
fn tag_name(text: &str, i: usize) -> (String, usize) {
    let s = text.as_bytes();
    let end = run(s, i + 1, |c| !blank(c) && !matches!(c, b'/' | b'>'));
    (lower(&text[i..end]).into_owned(), gap(s, end))
}
/// Is `name` (with its ";" if any) a key of `html.entities.html5`?
fn entity(name: &str) -> bool {
    ENTITIES.binary_search_by_key(&name, |e| e.0).is_ok()
}
/// `_unescape_attrvalue`.
fn attr_value(s: &str) -> String {
    let (mut out, mut rest) = (String::with_capacity(s.len()), s);
    while let Some(i) = rest.find('&') {
        out.push_str(&rest[..i]);
        rest = &rest[i..];
        let b = rest.as_bytes();
        let n = if b.get(1) == Some(&b'#') {
            let hex = matches!(b.get(2), Some(b'x' | b'X'));
            let from = if hex { 3 } else { 2 };
            let end = run(b, from, |c| if hex { c.is_ascii_hexdigit() } else { c.is_ascii_digit() });
            if end > from { end } else { 0 }
        } else if b.get(1).is_some_and(u8::is_ascii_alphabetic) {
            run(b, 2, |c| c.is_ascii_alphanumeric())
        } else {
            0
        };
        if n == 0 {
            out.push('&');
            rest = &rest[1..];
            continue;
        }
        let n = n + usize::from(matches!(b.get(n), Some(b';' | b'=')));
        let found = &rest[..n];
        if found.starts_with("&#") || (!found.ends_with('=') && entity(&found[1..])) {
            out.push_str(&unescape(found));
        } else {
            out.push_str(found);
        }
        rest = &rest[n..];
    }
    out.push_str(rest);
    out
}

/// `_Fragment`.
struct Fragment<'a> {
    tree: &'a mut Tree,
    stack: Vec<(String, Attrs, Vec<Id>)>,
    dropped: usize,
    flattened: Vec<String>,
}
impl Fragment<'_> {
    fn add(&mut self, child: Id) {
        if let Some(top) = self.stack.last_mut() {
            top.2.push(child);
        }
    }
    fn starttag(&mut self, tag: &str, attrs: Attrs) {
        if DROP.contains(tag) {
            self.dropped += 1;
        }
        if self.dropped > 0 {
            return;
        }
        if tag == "p" && self.flattened.is_empty() {
            self.endtag("p");
        }
        if self.stack.len() >= 64 && !VOID.contains(tag) {
            self.flattened.push(tag.to_string());
            if matches!(tag, "p" | "div" | "li") {
                let br = self.tree.element(Kind::Plain, "br", &[]);
                self.add(br);
            }
            return;
        }
        if VOID.contains(tag) {
            let made = self.tree.make(Kind::Plain, tag, "", &attrs, &[]);
            self.add(made);
        } else {
            self.stack.push((tag.to_string(), attrs, vec![]));
        }
    }
    fn endtag(&mut self, tag: &str) {
        if self.dropped > 0 {
            if DROP.contains(tag) {
                self.dropped -= 1;
            }
            return;
        }
        if !self.flattened.is_empty() {
            if self.flattened.iter().any(|t| t == tag) {
                while self.flattened.pop().is_some_and(|t| t != tag) {}
                return;
            }
            self.flattened.clear();
        }
        if self.stack.iter().skip(1).any(|e| e.0 == tag) {
            while self.stack.len() > 1 {
                let Some((name, attrs, children)) = self.stack.pop() else { break };
                let done = name == tag;
                let made = self.tree.make(Kind::Plain, &name, "", &attrs, &children);
                self.add(made);
                if done {
                    break;
                }
            }
        }
    }
    fn data(&mut self, data: &str) {
        if self.dropped == 0 {
            let made = self.tree.text_node(Kind::Plain, data, None);
            self.add(made);
        }
    }
    /// The start tag at `i`; where reading goes on, and the element whose content is read as text.
    fn parse_starttag(&mut self, text: &str, i: usize) -> R<(usize, Option<(String, bool)>)> {
        let s = text.as_bytes();
        let end = tag_end(s, i + 1).ok_or(OPEN)?;
        let (tag, mut k) = tag_name(text, i + 1);
        let mut attrs: Attrs = vec![];
        while k < end {
            let Some(a) = attribute(s, k) else { break };
            let value = a.value.map_or("", |(from, to)| {
                let v = &text[from..to];
                let quoted = |q: char| v.starts_with(q) && v.ends_with(q);
                if quoted('\'') || quoted('"') { v.get(1..v.len() - 1).unwrap_or("") } else { v }
            });
            set(&mut attrs, &lower(&text[k..a.name_end]), &attr_value(value));
            k = gap(s, a.end);
        }
        let rest = strip(text.get(k..end).unwrap_or(""));
        if rest != ">" && rest != "/>" {
            self.data(&text[i..end]);
            return Ok((end, None));
        }
        if rest == "/>" {
            self.starttag(&tag, attrs);
            self.endtag(&tag);
            return Ok((end, None));
        }
        self.starttag(&tag, attrs);
        let raw = RAW.iter().find(|r| r.0 == tag).map(|r| (tag, r.1));
        Ok((end, raw))
    }
    fn parse_endtag(&mut self, text: &str, i: usize) -> R<usize> {
        let s = text.as_bytes();
        let close = |from: usize| text.get(from..).and_then(|r| r.find('>')).map(|p| from + p + 1);
        let after = close(i + 2).ok_or(OPEN)?;
        if !s.get(i + 2).is_some_and(u8::is_ascii_alphabetic) {
            // "</>" is ignored, "</ x>" is a comment.
            return Ok(after);
        }
        let end = tag_end(s, i + 2).ok_or(OPEN)?;
        let (tag, _) = tag_name(text, i + 2);
        self.endtag(&tag);
        Ok(end)
    }
    /// `feed` and `close`.
    fn read(&mut self, text: &str) -> R<()> {
        let s = text.as_bytes();
        let n = s.len();
        let mut i = 0;
        let mut raw: Option<(String, bool)> = None;
        while i < n {
            let j = match &raw {
                None => text[i..].find('<').map_or(n, |p| i + p),
                Some((name, _)) if name == "plaintext" => n,
                Some((name, _)) => {
                    let ends = |at: usize| {
                        let stop = at + 2 + name.len();
                        s.get(at + 1) == Some(&b'/') && s.get(at + 2..stop).is_some_and(|w| w.eq_ignore_ascii_case(name.as_bytes())) && s.get(stop).is_some_and(|c| blank(*c) || matches!(c, b'/' | b'>'))
                    };
                    text[i..].match_indices('<').map(|x| i + x.0).find(|at| ends(*at)).unwrap_or(n)
                }
            };
            if i < j {
                match &raw {
                    Some((_, false)) => self.data(&text[i..j]),
                    _ => self.data(&unescape(&text[i..j])),
                }
            }
            i = j;
            if i >= n {
                break;
            }
            let next = s.get(i + 1).copied();
            let rest = &text[i..];
            if next.is_some_and(|c| c.is_ascii_alphabetic()) {
                let (end, mode) = self.parse_starttag(text, i)?;
                i = end;
                raw = mode;
            } else if rest.starts_with("</") {
                if rest.len() == 2 {
                    self.data("</");
                    break;
                }
                let letter = s.get(i + 2).is_some_and(u8::is_ascii_alphabetic);
                i = self.parse_endtag(text, i)?;
                if letter {
                    raw = None;
                }
            } else if rest.starts_with("<!--") {
                i = comment_end(text, i).ok_or(OPEN)?;
            } else if matches!(next, Some(b'!' | b'?')) {
                return Err(DECLARED);
            } else {
                self.data("<");
                i += 1;
            }
        }
        Ok(())
    }
    fn finish(&mut self) -> Vec<Id> {
        self.dropped = 0;
        while self.stack.len() > 1 {
            let top = self.stack.last().map(|e| e.0.clone()).unwrap_or_default();
            self.endtag(&top);
        }
        self.stack.pop().map(|e| e.2).unwrap_or_default()
    }
}
/// `parse_comment`: `--!?>` anywhere after "<!--", else `-?>` right after it.
fn comment_end(text: &str, i: usize) -> Option<usize> {
    let from = i + 4;
    let body = &text[from..];
    let found = [body.find("-->").map(|p| (p, p + 3)), body.find("--!>").map(|p| (p, p + 4))];
    let closed = found.into_iter().flatten().min().map(|f| f.1);
    let abrupt = || if body.starts_with('>') { Some(1) } else if body.starts_with("->") { Some(2) } else { None };
    closed.or_else(abrupt).map(|p| from + p)
}
fn top_nodes(t: &mut Tree, text: &str) -> R<Vec<Id>> {
    let mut parser = Fragment { tree: t, stack: vec![("div".to_string(), vec![], vec![])], dropped: 0, flattened: vec![] };
    parser.read(text)?;
    Ok(parser.finish())
}
/// The top-level nodes of an HTML fragment, with active content dropped (no heading rewrite).
pub fn html_fragment(t: &mut Tree, text: &str) -> R<Vec<Id>> {
    top_nodes(t, text)
}
/// The root of an HTML fragment as content values.
pub fn html_tree(t: &mut Tree, text: &str, base: &str) -> R<Id> {
    let kids = top_nodes(t, text)?;
    let root = t.element(Kind::Plain, "div", &kids);
    let page = crate::joint::markdown_headings::document_page(base)?;
    crate::parcels::content::heading_fragment(t, root, base, &page)
}
