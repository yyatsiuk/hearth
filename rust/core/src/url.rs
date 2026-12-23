//! Python's urllib.parse, and `text.links` and `text.urls` over it.
//!
//! `Fail::Python` where an address has `[..]` around its host: Python checks those with its own IP rules.
use crate::fail::{Fail, R};
use crate::py::{lower, strip};
use crate::tables::BAD_IN_HOST;

/// Why an address has no parts: Python raises ValueError, or this port leaves it to Python.
enum Bad {
    Value,
    Odd,
}
const ODD: Fail = Fail::Python("an address with brackets");
#[derive(Clone, Default)]
struct Parts {
    scheme: String,
    netloc: String,
    path: String,
    params: String,
    query: String,
    fragment: String,
}
const NETLOC: &[&str] = &[
    "", "ftp", "http", "gopher", "nntp", "telnet", "imap", "wais", "file", "mms", "https", "shttp", "snews", "prospero",
    "rtsp", "rtsps", "rtspu", "rsync", "svn", "svn+ssh", "sftp", "nfs", "git", "git+ssh", "ws", "wss", "itms-services",
];
const RELATIVE: &[&str] = &[
    "", "ftp", "http", "gopher", "nntp", "imap", "wais", "file", "https", "shttp", "mms", "prospero", "rtsp", "rtsps",
    "rtspu", "sftp", "svn", "svn+ssh", "ws", "wss",
];
const PARAMS: &[&str] = &[
    "", "ftp", "hdl", "prospero", "http", "imap", "https", "shttp", "rtsp", "rtsps", "rtspu", "sip", "sips", "mms", "sftp",
    "tel",
];

fn cut(s: &str, c: char) -> (&str, &str) {
    s.split_once(c).unwrap_or((s, ""))
}
fn split(url: &str, scheme: &str) -> Result<Parts, Bad> {
    let clean: String;
    let mut url = url.trim_start_matches(|c: char| c <= ' ');
    if url.contains(['\t', '\r', '\n']) {
        clean = url.replace(['\t', '\r', '\n'], "");
        url = &clean;
    }
    let mut p = Parts { scheme: scheme.into(), ..Parts::default() };
    if let Some(i) = url.find(':') {
        let head = &url[..i];
        if head.starts_with(|c: char| c.is_ascii_alphabetic())
            && head.bytes().all(|b| b.is_ascii_alphanumeric() || b"+-.".contains(&b))
        {
            p.scheme = head.to_ascii_lowercase();
            url = &url[i + 1..];
        }
    }
    if let Some(rest) = url.strip_prefix("//") {
        let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
        p.netloc = rest[..end].into();
        url = &rest[end..];
        match (p.netloc.contains('['), p.netloc.contains(']')) {
            (true, true) => return Err(Bad::Odd),
            (false, false) => {}
            _ => return Err(Bad::Value),
        }
        // `_checknetloc`: a letter that Unicode normalisation turns into one of "/?#@:".
        if !p.netloc.is_ascii() && p.netloc.chars().any(|c| BAD_IN_HOST.contains(&c)) {
            return Err(Bad::Value);
        }
    }
    let (rest, fragment) = cut(url, '#');
    let (path, query) = cut(rest, '?');
    p.path = path.into();
    p.query = query.into();
    p.fragment = fragment.into();
    Ok(p)
}
fn urlparse(url: &str, scheme: &str) -> Result<Parts, Bad> {
    let mut p = split(url, scheme)?;
    if p.path.contains(';') && PARAMS.contains(&p.scheme.as_str()) {
        let from = p.path.rfind('/').unwrap_or(0);
        if let Some(i) = p.path[from..].find(';') {
            p.params = p.path[from + i + 1..].into();
            p.path.truncate(from + i);
        }
    }
    Ok(p)
}
fn unsplit(p: &Parts) -> String {
    let mut path = if p.params.is_empty() { p.path.clone() } else { format!("{};{}", p.path, p.params) };
    if !p.netloc.is_empty() {
        let slash = if path.is_empty() || path.starts_with('/') { "" } else { "/" };
        path = format!("//{}{slash}{path}", p.netloc);
    } else if path.starts_with("//")
        || (!p.scheme.is_empty() && NETLOC.contains(&p.scheme.as_str()) && (path.is_empty() || path.starts_with('/')))
    {
        path = format!("//{path}");
    }
    let mut out = String::with_capacity(path.len() + p.scheme.len() + p.query.len() + p.fragment.len() + 3);
    if !p.scheme.is_empty() {
        out += &p.scheme;
        out.push(':');
    }
    out += &path;
    if !p.query.is_empty() {
        out.push('?');
        out += &p.query;
    }
    if !p.fragment.is_empty() {
        out.push('#');
        out += &p.fragment;
    }
    out
}
fn join(base: &str, url: &str) -> Result<String, Bad> {
    if base.is_empty() {
        return Ok(url.into());
    }
    if url.is_empty() {
        return Ok(base.into());
    }
    let b = urlparse(base, "")?;
    let mut p = urlparse(url, &b.scheme)?;
    if p.scheme != b.scheme || !RELATIVE.contains(&p.scheme.as_str()) {
        return Ok(url.into());
    }
    if NETLOC.contains(&p.scheme.as_str()) {
        if !p.netloc.is_empty() {
            return Ok(unsplit(&p));
        }
        p.netloc = b.netloc;
    }
    if p.path.is_empty() && p.params.is_empty() {
        p.path = b.path;
        p.params = b.params;
        if p.query.is_empty() {
            p.query = b.query;
        }
        return Ok(unsplit(&p));
    }
    let mut segments: Vec<&str>;
    if p.path.starts_with('/') {
        segments = p.path.split('/').collect();
    } else {
        segments = b.path.split('/').collect();
        if segments.last() != Some(&"") {
            segments.pop();
        }
        segments.extend(p.path.split('/'));
        let last = segments.len() - 1;
        let mut i = 0;
        segments.retain(|s| {
            i += 1;
            i == 1 || i == last + 1 || !s.is_empty()
        });
    }
    let mut done: Vec<&str> = vec![];
    for s in &segments {
        match *s {
            ".." => drop(done.pop()),
            "." => {}
            s => done.push(s),
        }
    }
    if matches!(segments.last(), Some(&"." | &"..")) {
        done.push("");
    }
    let path = done.join("/");
    p.path = if path.is_empty() { "/".into() } else { path };
    Ok(unsplit(&p))
}
pub fn is_tracking(part: &str) -> bool {
    let raw = part.split_once('=').map_or(part, |x| x.0).as_bytes();
    let mut key = Vec::with_capacity(raw.len());
    let mut i = 0;
    let hex = |b: u8| (b as char).to_digit(16);
    while i < raw.len() {
        if raw[i] == b'%' && i + 2 < raw.len() && let (Some(a), Some(b)) = (hex(raw[i + 1]), hex(raw[i + 2])) {
            key.push((a * 16 + b) as u8);
            i += 3;
        } else {
            key.push(raw[i].to_ascii_lowercase());
            i += 1;
        }
    }
    key.make_ascii_lowercase();
    key.starts_with(b"utm_") || [&b"fbclid"[..], b"gclid", b"mc_cid", b"mc_eid"].contains(&key.as_slice())
}
fn clean(value: &str, base: &str) -> Result<Option<String>, Bad> {
    let mut p = split(&join(base, value)?, "")?;
    if !matches!(p.scheme.as_str(), "http" | "https" | "mailto") || (p.path.is_empty() && p.netloc.is_empty()) {
        return Ok(None);
    }
    if p.scheme != "mailto" {
        let (user, host) = p.netloc.rsplit_once('@').unwrap_or(("", &p.netloc));
        if cut(host, ':').0.is_empty() || !matches!(user, "" | ":") {
            return Ok(None);
        }
    }
    p.netloc = lower(&p.netloc).into_owned();
    if p.query.split('&').any(is_tracking) {
        p.query = p.query.split('&').filter(|q| !is_tracking(q)).collect::<Vec<_>>().join("&");
    }
    Ok(Some(unsplit(&p)))
}
/// `text.links.clean_url`: the address a link leads to, or None when it is none to follow.
pub fn clean_url(value: &str, base: &str) -> R<Option<String>> {
    let value = strip(value);
    if value.is_empty() {
        return Ok(None);
    }
    match clean(value, base) {
        Ok(x) => Ok(x),
        Err(Bad::Value) => Ok(None),
        Err(Bad::Odd) => Err(ODD),
    }
}
/// `text.links.link_cleaner()`: `clean_url` that remembers its answers for one page.
#[derive(Default)]
pub struct Cleaner {
    known: std::collections::HashMap<(String, String), Option<String>>,
}
impl Cleaner {
    pub fn clean(&mut self, value: &str, base: &str) -> R<Option<&str>> {
        let key = (value.to_string(), base.to_string());
        if !self.known.contains_key(&key) {
            let made = clean_url(value, base)?;
            self.known.insert(key.clone(), made);
        }
        Ok(self.known[&key].as_deref())
    }
}
/// `urlsplit(url)`.
#[derive(Clone, Default, Debug, PartialEq)]
pub struct Split {
    pub scheme: String,
    pub netloc: String,
    pub path: String,
    pub query: String,
    pub fragment: String,
}
/// `urlsplit(url)`: None where Python raises ValueError.
pub fn urlsplit(url: &str) -> R<Option<Split>> {
    match split(url, "") {
        Ok(p) => Ok(Some(Split { scheme: p.scheme, netloc: p.netloc, path: p.path, query: p.query, fragment: p.fragment })),
        Err(Bad::Value) => Ok(None),
        Err(Bad::Odd) => Err(ODD),
    }
}
impl Split {
    /// `.hostname`: lower case, None when empty.
    pub fn hostname(&self) -> Option<String> {
        let host = self.netloc.rsplit_once('@').map_or(self.netloc.as_str(), |x| x.1);
        let host = cut(host, ':').0;
        // Python lowers the name but not what follows a "%", a zone.
        let (name, zone) = host.split_at(host.find('%').unwrap_or(host.len()));
        (!host.is_empty()).then(|| lower(name).into_owned() + zone)
    }
    /// `.port`: `Err(())` where Python raises ValueError.
    pub fn port(&self) -> Result<Option<u32>, ()> {
        let host = self.netloc.rsplit_once('@').map_or(self.netloc.as_str(), |x| x.1);
        match cut(host, ':').1 {
            "" => Ok(None),
            p if p.bytes().all(|b| b.is_ascii_digit()) => p.parse().ok().filter(|n| *n <= 65535).map(Some).ok_or(()),
            _ => Err(()),
        }
    }
    /// `.username`: None when there is no "@".
    pub fn username(&self) -> Option<&str> {
        self.netloc.rsplit_once('@').map(|x| cut(x.0, ':').0)
    }
    /// `urlunsplit(parts)`.
    pub fn join(&self) -> String {
        let p = self.clone();
        unsplit(&Parts { scheme: p.scheme, netloc: p.netloc, path: p.path, params: String::new(), query: p.query, fragment: p.fragment })
    }
}
/// `urljoin(base, url)`: None where Python raises ValueError.
pub fn urljoin(base: &str, url: &str) -> R<Option<String>> {
    match join(base, url) {
        Ok(x) => Ok(Some(x)),
        Err(Bad::Value) => Ok(None),
        Err(Bad::Odd) => Err(ODD),
    }
}
/// `unquote(text)`: bytes that are no UTF-8 become U+FFFD, as in Python.
pub fn unquote(text: &str) -> String {
    if !text.contains('%') {
        return text.into();
    }
    // Python decodes each run of ASCII on its own and leaves the letters between alone.
    let (mut out, mut run) = (String::with_capacity(text.len()), Vec::new());
    for piece in text.split_inclusive(|c: char| !c.is_ascii()) {
        let (ascii, other) = piece.char_indices().next_back().filter(|(_, c)| !c.is_ascii()).map_or((piece, ""), |(i, _)| piece.split_at(i));
        unquote_bytes(ascii, &mut run);
        out.push_str(&String::from_utf8_lossy(&run));
        out.push_str(other);
        run.clear();
    }
    out
}
fn unquote_bytes(text: &str, out: &mut Vec<u8>) {
    let (raw, mut i) = (text.as_bytes(), 0);
    while i < raw.len() {
        let hex = |b: Option<&u8>| b.and_then(|b| (*b as char).to_digit(16));
        if raw[i] == b'%' && let (Some(a), Some(b)) = (hex(raw.get(i + 1)), hex(raw.get(i + 2))) {
            out.push((a * 16 + b) as u8);
            i += 3;
        } else {
            out.push(raw[i]);
            i += 1;
        }
    }
}
/// `unquote_plus(text)`.
pub fn unquote_plus(text: &str) -> String {
    unquote(&text.replace('+', " "))
}
/// `parse_qsl(query, keep_blank_values=keep)`.
pub fn parse_qsl(query: &str, keep: bool) -> Vec<(String, String)> {
    query
        .split('&')
        .filter(|f| !f.is_empty())
        .filter_map(|field| {
            let (name, value) = cut(field, '=');
            (keep || !value.is_empty()).then(|| (unquote_plus(name), unquote_plus(value)))
        })
        .collect()
}
