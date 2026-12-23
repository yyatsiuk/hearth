//! `engine.extract.place.own`: the page with the reader's own store and place replaced by markers.
use super::Span;
use super::own_words::{place_label, statements, widget_places};
use super::text::DEEPEST;
use crate::data::place_own::{NEVER, SKIPPED};
use crate::data::place_own_words::{OWN_PLACE, OWN_STORE, SAVED_PLACE};
use crate::data::shops;
use crate::data::widgets::{HEADINGS, LABELS, REGIONS};
use crate::fail::{Fail, R};
use crate::joint::config_connected_browser_catalog::{place_listing, place_markers, public_listing, public_product, public_shop};
use crate::joint::widgets::{Index, Texts, clean, index, marked, worded};
use crate::names::t;
use crate::py;
use crate::tree::{Change, Id, Tree};

struct Rules {
    shop: Index,
    generic: Index,
    /// The marker for a delivery place.
    place: &'static str,
}
#[derive(Clone, Copy, Default)]
struct Where {
    widget: bool, // inside a store or location widget
    heading: bool,
}

/// A catalog shop's product, listing or search page: where a page states the reader's place.
pub fn own_place_page(url: &str) -> R<bool> {
    let Some(layout) = public_shop(url)? else { return Ok(false) };
    Ok(public_product(url, layout)? || public_listing(url, layout)? || place_listing(url, layout)?)
}

fn rules(layout: Option<&str>, saved: bool) -> Rules {
    Rules {
        shop: index(layout.map_or(&[][..], place_markers).iter().copied()),
        generic: index(shops::PLACES.iter().copied()),
        place: if saved { SAVED_PLACE } else { OWN_PLACE },
    }
}

fn option(word: &str) -> bool {
    shops::OPTIONS.contains(&word)
}

fn marker(span: &Span, rules: &Rules) -> &'static str {
    if span.kind == "store" { OWN_STORE } else { rules.place }
}

/// `text`, which starts at `start` in its line, with each place inside it replaced.
fn edited(text: &str, start: usize, spans: &[Span], rules: &Rules) -> String {
    let (mut out, mut at) = (String::new(), 0);
    let end = start + py::chars(text);
    for span in spans {
        if span.end <= start || span.start >= end {
            continue;
        }
        let local_start = span.start.saturating_sub(start);
        let local_end = span.end.min(end) - start;
        out.push_str(py::cut(text, at, local_start));
        if span.start >= start {
            out.push_str(marker(span, rules));
        }
        at = local_end;
    }
    out.push_str(py::from(text, at));
    out
}

// Keep the spaces around a text node: inline neighbours rely on them.
fn padded(raw: &str, text: &str) -> String {
    if py::strip(raw).is_empty() {
        return raw.to_string();
    }
    let before = &raw[..raw.len() - py::lstrip(raw).len()];
    let after = &raw[py::rstrip(raw).len()..];
    format!("{before}{text}{after}")
}

/// The line with each place replaced; text nodes keep their places and boxes.
fn rewrite(tree: &mut Tree, n: Id, spans: &[Span], rules: &Rules, cursor: &mut usize, depth: usize) -> R<Id> {
    if depth > DEEPEST {
        return Err(Fail::Python("a page nested deeper than Python's stack"));
    }
    if tree.tag(n) == t::TEXT {
        let text = clean(tree.text(n));
        if text.is_empty() {
            return Ok(n);
        }
        let start = *cursor; // offset in the line's text: its text nodes joined by single spaces
        *cursor = start + py::chars(&text) + 1;
        let new = edited(&text, start, spans, rules);
        if new == text {
            return Ok(n);
        }
        let held = padded(tree.text(n), &new);
        return Ok(tree.replace(n, Change { text: Some(held), ..Default::default() }));
    }
    let mut kids = tree.kids(n).to_vec();
    for kid in &mut kids {
        *kid = rewrite(tree, *kid, spans, rules, cursor, depth + 1)?;
    }
    Ok(tree.with_kids(n, &kids))
}

fn unlabelled(tree: &mut Tree, n: Id) -> R<(Id, usize)> {
    let mut named = vec![];
    for key in LABELS {
        if let Some(value) = tree.attr(n, key)
            && place_label(value)?
        {
            named.push(*key);
        }
    }
    if named.is_empty() {
        return Ok((n, 0));
    }
    let attrs = tree.attr_pairs(n).into_iter().filter(|a| !named.contains(&a.0.as_str())).collect();
    Ok((tree.replace(n, Change { attrs: Some(attrs), ..Default::default() }), named.len()))
}

fn without_labels(tree: &mut Tree, n: Id, depth: usize) -> R<(Id, usize)> {
    if depth > DEEPEST {
        return Err(Fail::Python("a page nested deeper than Python's stack"));
    }
    if tree.tag(n) == t::TEXT {
        return Ok((n, 0));
    }
    let mut kids = tree.kids(n).to_vec();
    let mut count = 0;
    for kid in &mut kids {
        let (new, found) = without_labels(tree, *kid, depth + 1)?;
        (*kid, count) = (new, count + found);
    }
    let (labelled, named) = unlabelled(tree, n)?;
    if count == 0 && labelled == n {
        return Ok((n, 0));
    }
    Ok((tree.with_kids(labelled, &kids), count + named))
}

/// A line stating a place, rewritten; (node, 0) for a sentence; None to read its parts.
fn line(tree: &mut Tree, n: Id, place: Where, rules: &Rules, texts: &mut Texts, depth: usize) -> R<Option<(Id, usize)>> {
    let text = texts.text(tree, n).unwrap_or_default();
    let mut spans = statements(&text);
    if spans.is_empty() && place.widget {
        spans = widget_places(&text)?;
    }
    if !spans.is_empty() {
        let new = rewrite(tree, n, &spans, rules, &mut 0, depth)?;
        let (rewritten, labels) = without_labels(tree, new, depth)?;
        return Ok(Some((rewritten, spans.len() + labels)));
    }
    if tree.tag(n) == t::TEXT || (worded(tree, n) && !place.widget) {
        return without_labels(tree, n, depth).map(Some); // a sentence, read whole
    }
    Ok(None)
}

fn widget(tree: &Tree, n: Id, place: Where, rules: &Rules, texts: &mut Texts) -> bool {
    if place.widget || place.heading || NEVER.has(tree.tag(n)) {
        return place.widget;
    }
    if marked(tree, n, &rules.shop, option) {
        return true;
    }
    !REGIONS.has(tree.tag(n)) && texts.text(tree, n).is_some() && marked(tree, n, &rules.generic, option)
}

fn visit(tree: &mut Tree, n: Id, place: Where, rules: &Rules, texts: &mut Texts, depth: usize) -> R<(Id, usize)> {
    if depth > DEEPEST {
        return Err(Fail::Python("a page nested deeper than Python's stack"));
    }
    if SKIPPED.has(tree.tag(n)) {
        return Ok((n, 0));
    }
    let inner = Where { widget: widget(tree, n, place, rules, texts), heading: place.heading || HEADINGS.has(tree.tag(n)) };
    if !inner.heading
        && texts.line(tree, n)
        && let Some(found) = line(tree, n, inner, rules, texts, depth)?
    {
        return Ok(found);
    }
    if tree.tag(n) == t::TEXT {
        return Ok((n, 0));
    }
    let mut kids = tree.kids(n).to_vec();
    let mut count = 0;
    for kid in &mut kids {
        let (new, found) = visit(tree, *kid, inner, rules, texts, depth + 1)?;
        (*kid, count) = (new, count + found);
    }
    let (labelled, named) = unlabelled(tree, n)?;
    if count == 0 && labelled == n {
        return Ok((n, 0));
    }
    Ok((tree.with_kids(labelled, &kids), count + named))
}

/// The page with the reader's own store and place replaced by markers, and how many.
///
/// `saved`: the page was read through the user's browser, so a delivery place is the account's saved one.
pub fn withhold_own_place(tree: &mut Tree, root: Id, url: &str, saved: bool) -> R<(Id, usize)> {
    if !own_place_page(url)? {
        return Ok((root, 0));
    }
    let rules = rules(public_shop(url)?, saved);
    visit(tree, root, Where::default(), &rules, &mut Texts::default(), 0)
}

/// A short field's text ("Pickup at Springfield Mall") with its place replaced.
pub fn withhold_text(text: &str) -> R<String> {
    Ok(edited(text, 0, &statements(text), &rules(None, false)))
}
