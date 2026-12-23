//! `engine.extract.hidden_text`
use super::{Fail, Id, Page, R, Tree, py};
use crate::data::hidden_text::{FEW_WORDS, FROM_NOSCRIPT, FROM_SCRIPT, GROWTH, INERT, MAX_MARKUP, MIN_WORDS, NOSCRIPT_WORDS, PROSE_BLOCK, PROSE_SHARE, SOME_GROWTH};
use crate::names::t;
use crate::parcels::posting::html_fragment;
use crate::patterns::content::HIDDEN_STYLE;
use crate::patterns::hidden_text::{STREAM_HOLDER, STREAM_PLACE};
use crate::tree::{Change, Kind, Rect};
use std::collections::{HashMap, HashSet};

const BOX: Rect = Rect { x: 0.0, y: 200.0, w: 1280.0, h: 400.0 };
const IMAGE: Rect = Rect { x: 0.0, y: 200.0, w: 100.0, h: 100.0 };
/// Python stops at its recursion limit where segments hold one another; the port gives the page back.
const MAX_DEPTH: usize = 700;

pub struct HiddenReading {
    pub snapshot: Page,
    pub source: &'static str,
    pub words: usize,
}
/// Both readings at once; the join may ask for `with_noscript` and `with_revealed` one at a time.
pub fn readings(tree: &mut Tree, page: &Page) -> R<Vec<HiddenReading>> {
    let mut out = vec![];
    if let Some((root, words)) = with_noscript(tree, page.root)? {
        out.push(HiddenReading { snapshot: page.with_root(root), source: FROM_NOSCRIPT, words });
    }
    if let Some((root, words)) = with_revealed(tree, page.root)? {
        out.push(HiddenReading { snapshot: page.with_root(root), source: FROM_SCRIPT, words });
    }
    Ok(out)
}
pub fn reveals_enough(few: i64, shown: i64) -> bool {
    few <= FEW_WORDS || few + shown >= MIN_WORDS.max(SOME_GROWTH * few)
}
pub fn enough(few: i64, more: i64, prose: i64) -> bool {
    if few <= FEW_WORDS {
        return more >= MIN_WORDS.max(GROWTH * few);
    }
    let added = MIN_WORDS.max((more - few).div_euclid(PROSE_SHARE));
    more >= MIN_WORDS.max(SOME_GROWTH * few) && prose >= added
}
pub fn prose_units(tree: &Tree, root: Id) -> usize {
    let mut total = 0;
    let mut pending = vec![root];
    let mut text = String::new();
    while let Some(n) = pending.pop() {
        let kids = tree.kids(n);
        pending.extend_from_slice(kids);
        if tree.is_block(n) && !kids.iter().any(|k| tree.is_block(*k)) {
            text.clear();
            tree.text_into(n, &mut text);
            let words = py::units(&text);
            if words >= PROSE_BLOCK as usize {
                total += words;
            }
        }
    }
    total
}
fn units(tree: &Tree, root: Id) -> usize {
    let mut pending = vec![root];
    let mut words = 0;
    while let Some(n) = pending.pop() {
        if INERT.has(tree.tag(n)) {
            continue;
        }
        let text = tree.text(n);
        if !text.is_empty() {
            words += py::units(text);
        }
        pending.extend_from_slice(tree.kids(n));
    }
    words
}
pub fn with_noscript(tree: &mut Tree, root: Id) -> R<Option<(Id, usize)>> {
    if tree.walk(root).all(|n| tree.tag(n) != t::NOSCRIPT) {
        return Ok(None);
    }
    let (made, words) = unwrap(tree, root, true, 0)?;
    Ok((words > 0).then_some((made, words)))
}
fn unwrap(tree: &mut Tree, n: Id, rendered: bool, depth: usize) -> R<(Id, usize)> {
    let noscript = tree.tag(n) == t::NOSCRIPT;
    if INERT.has(tree.tag(n)) || (tree.kids(n).is_empty() && !noscript) {
        return Ok((n, 0));
    }
    if noscript {
        let made = if rendered { shown(tree, n)? } else { None };
        return Ok(made.map_or((n, 0), |s| (s, units(tree, s))));
    }
    if depth > MAX_DEPTH {
        return Err(Fail::Python("a page nested too deep"));
    }
    let below = rendered && tree.boxed(n);
    let mut children = tree.kids(n).to_vec();
    let mut words = 0;
    for child in &mut children {
        let (kept, found) = unwrap(tree, *child, below, depth + 1)?;
        *child = kept;
        words += found;
    }
    if words == 0 {
        return Ok((n, 0));
    }
    Ok((tree.with_kids(n, &children), words))
}
fn shown(tree: &mut Tree, noscript: Id) -> R<Option<Id>> {
    let mut content = noscript;
    if !tree.boxed(noscript) {
        let kids = tree.kids(noscript);
        if !kids.is_empty() && kids.iter().all(|k| tree.tag(*k) == t::TEXT) {
            let markup: String = kids.iter().map(|k| tree.text(*k)).collect();
            if py::chars(&markup) > MAX_MARKUP as usize {
                return Ok(None);
            }
            let fragment = html_fragment(tree, &markup)?;
            let parsed: Vec<Id> = fragment.into_iter().map(|n| converted(tree, n, 0)).collect::<R<_>>()?;
            content = tree.replace(noscript, Change { kids: Some(parsed), ..Change::default() });
        }
        content = laid_out(tree, content, 0)?;
    }
    if units(tree, content) < NOSCRIPT_WORDS as usize {
        return Ok(None);
    }
    Ok(Some(tree.replace(content, Change { tag: Some("div"), attrs: Some(vec![]), styles: Some(vec![]), ..Change::default() })))
}
fn converted(tree: &mut Tree, n: Id, depth: usize) -> R<Id> {
    if depth > MAX_DEPTH {
        return Err(Fail::Python("a page nested too deep"));
    }
    let attrs = tree.attr_pairs(n);
    let styles = if marked_hidden(&attrs) { vec![("display".to_string(), "none".to_string())] } else { vec![] };
    let (tag, text) = (tree.name(n).to_string(), tree.text(n).to_string());
    let children = tree.kids(n).to_vec();
    let children: Vec<Id> = children.into_iter().map(|c| converted(tree, c, depth + 1)).collect::<R<_>>()?;
    let made = tree.make(Kind::Dom, &tag, &text, &attrs, &children);
    if styles.is_empty() {
        return Ok(made);
    }
    Ok(tree.replace(made, Change { styles: Some(styles), ..Change::default() }))
}
fn marked_hidden(attrs: &[(String, String)]) -> bool {
    attrs.iter().any(|a| a.0 == "hidden") || HIDDEN_STYLE.is(attrs.iter().find(|a| a.0 == "style").map_or("", |a| a.1.as_str()))
}
fn laid_out(tree: &mut Tree, n: Id, depth: usize) -> R<Id> {
    if tree.style(n, "display") == Some("none") {
        return Ok(n);
    }
    if depth > MAX_DEPTH {
        return Err(Fail::Python("a page nested too deep"));
    }
    let rect = if tree.tag(n) == t::IMG { IMAGE } else { BOX };
    let mut children = tree.kids(n).to_vec();
    for child in &mut children {
        *child = laid_out(tree, *child, depth + 1)?;
    }
    Ok(tree.replace(n, Change { rect: Some(Some(rect)), kids: Some(children), ..Change::default() }))
}
struct Stream {
    holders: HashMap<String, Id>,
    places: HashSet<String>,
}
pub fn with_revealed(tree: &mut Tree, root: Id) -> R<Option<(Id, usize)>> {
    let stream = stream(tree, root);
    if stream.holders.is_empty() && !tree.walk(root).any(|n| script_hidden(tree, n)) {
        return Ok(None);
    }
    let (made, words) = revealed(tree, root, &stream, 0)?;
    Ok((words > 0).then_some((made, words)))
}
/// `pattern.fullmatch(node.attrs.get("id", ""))[1]`; both patterns start with two fixed letters.
fn numbered<'a>(tree: &'a Tree, n: Id, pattern: &crate::re::Re, start: &str) -> Option<&'a str> {
    let id = tree.at(n, "id");
    if !id.starts_with(start) {
        return None;
    }
    pattern.whole(id).map(|m| m.at(1))
}
fn stream(tree: &Tree, root: Id) -> Stream {
    let mut holders = HashMap::new();
    let mut places = HashSet::new();
    let mut pending = vec![root];
    while let Some(n) = pending.pop() {
        let tag = tree.tag(n);
        let place = if tag == t::TEMPLATE { numbered(tree, n, &STREAM_PLACE, "B:") } else { None };
        if let Some(place) = place {
            places.insert(place.to_string());
        } else if tag == t::DIV && tree.has(n, "hidden") && !tree.boxed(n) {
            if let Some(held) = numbered(tree, n, &STREAM_HOLDER, "S:") {
                if !tree.kids(n).is_empty() {
                    holders.entry(held.to_string()).or_insert(n);
                }
            }
        }
        if !INERT.has(tag) {
            pending.extend_from_slice(tree.kids(n));
        }
    }
    Stream { holders, places }
}
fn revealed(tree: &mut Tree, n: Id, stream: &Stream, depth: usize) -> R<(Id, usize)> {
    let hidden = script_hidden(tree, n);
    if matches!(tree.tag(n), t::SCRIPT | t::STYLE | t::HEAD) || (tree.kids(n).is_empty() && tree.attrs(n).len() == 0 && !hidden) {
        return Ok((n, 0));
    }
    if depth > MAX_DEPTH {
        return Err(Fail::Python("streamed segments or a page nested too deep"));
    }
    if let Some(found) = segment(tree, n, stream, depth)? {
        return Ok(found);
    }
    let mut words = 0;
    let mut styles = None;
    if hidden {
        styles = Some(tree.styles(n).filter(|(k, _)| !matches!(*k, "opacity" | "visibility")).map(|(k, v)| (k.to_string(), v.to_string())).collect());
        words = units(tree, n).max(1);
    }
    let mut children = tree.kids(n).to_vec();
    for child in &mut children {
        let (kept, found) = revealed(tree, *child, stream, depth + 1)?;
        *child = kept;
        words += found;
    }
    if words == 0 {
        return Ok((n, 0));
    }
    Ok((tree.replace(n, Change { styles, kids: Some(children), ..Change::default() }), words))
}
fn segment(tree: &mut Tree, n: Id, stream: &Stream, depth: usize) -> R<Option<(Id, usize)>> {
    let tag = tree.tag(n);
    if tag == t::TEMPLATE {
        if let Some(place) = numbered(tree, n, &STREAM_PLACE, "B:") {
            let Some(&holder) = stream.holders.get(place) else { return Ok(Some((n, 0))) };
            let content = shown_holder(tree, holder, depth)?;
            let (made, found) = revealed(tree, content, stream, depth + 1)?;
            return Ok(Some((made, units(tree, holder) + found)));
        }
    }
    if tag != t::DIV {
        return Ok(None);
    }
    let Some(held) = numbered(tree, n, &STREAM_HOLDER, "S:") else { return Ok(None) };
    if !(tree.has(n, "hidden") && !tree.boxed(n) && stream.holders.contains_key(held)) {
        return Ok(None);
    }
    if stream.places.contains(held) {
        return Ok(Some((tree.replace(n, Change { kids: Some(vec![]), ..Change::default() }), 0)));
    }
    let content = shown_holder(tree, n, depth)?;
    let (made, found) = revealed(tree, content, stream, depth + 1)?;
    Ok(Some((made, units(tree, n) + found)))
}
fn shown_holder(tree: &mut Tree, holder: Id, depth: usize) -> R<Id> {
    let bare = tree.replace(holder, Change { tag: Some("div"), attrs: Some(vec![]), styles: Some(vec![]), ..Change::default() });
    laid_out(tree, bare, depth)
}
fn script_hidden(tree: &Tree, n: Id) -> bool {
    if !tree.boxed(n) {
        return false;
    }
    let (mut visibility, mut opacity) = (None, None);
    for (k, v) in tree.styles(n) {
        match k {
            "visibility" => visibility = Some(v),
            "opacity" => opacity = Some(v),
            _ => {}
        }
    }
    matches!(visibility, Some("hidden" | "collapse")) || (opacity == Some("0") && !tree.seen(n))
}
