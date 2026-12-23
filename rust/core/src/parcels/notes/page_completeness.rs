//! `engine.extract.page_completeness`; `visible` is in `joint`.
use super::{Id, Tree, py};
use crate::data::page_completeness::SLOT_ATTRS;
use crate::joint::page_completeness::visible;
use crate::names::t;
use crate::patterns::page_completeness::{
    MISSING_CONTENT_1 as EMPTY, MISSING_CONTENT_2 as RESULT_LOADING, MISSING_CONTENT_3 as LOADING_TEXT, MISSING_CONTENT_4 as PRICE_TEXT,
    MISSING_CONTENT_5 as TIME_TEXT, MISSING_CONTENT_6 as SKELETON, SLOT_1 as PRICE, SLOT_2 as LIST,
};

const PRICES: &str = "prices absent";
const TIMES: &str = "times absent";
const NOT_LOADED: &str = "the list has not loaded";

fn slot(tree: &Tree, n: Id, marker: &mut String) -> Option<&'static str> {
    if tree.attrs(n).len() == 0 {
        return (tree.tag(n) == t::TIME).then_some(TIMES);
    }
    let item = py::lower(tree.at(n, "itemprop"));
    let item_has = |names: &[&str]| py::split(&item).any(|w| names.contains(&w));
    marker.clear();
    for (i, key) in SLOT_ATTRS.iter().enumerate() {
        if i > 0 {
            marker.push(' ');
        }
        marker.push_str(tree.at(n, key));
    }
    // Every match of PRICE holds "ce" in either case: no need to run it on the rest.
    if item_has(&["price"]) || (marker.as_bytes().windows(2).any(|w| w.eq_ignore_ascii_case(b"ce")) && PRICE.is(marker)) {
        return Some(PRICES);
    }
    if tree.tag(n) == t::TIME || item_has(&["openinghours", "opens", "closes", "startdate", "departuretime"]) {
        return Some(TIMES);
    }
    if (matches!(tree.tag(n), t::UL | t::OL) || matches!(tree.attr(n, "role"), Some("list" | "grid" | "feed")))
        && (!tree.at(n, "aria-live").is_empty() || tree.attr(n, "aria-busy") == Some("true"))
        && LIST.is(tree.at(n, "aria-label"))
    {
        return Some(NOT_LOADED);
    }
    None
}
pub fn missing_content(tree: &Tree, root: Id, reading: &str) -> Option<&'static str> {
    let mut nodes = visible(tree, root);
    let main = nodes.iter().copied().find(|n| tree.tag(*n) == t::MAIN || tree.attr(*n, "role") == Some("main"));
    if let Some(main) = main {
        nodes = visible(tree, main);
    }
    let text = py::squash(reading);
    let short = py::chars(&text) < 500;
    for &n in &nodes {
        if tree.tag(n) != t::TEXT {
            continue;
        }
        let value = py::squash(tree.text(n));
        if py::chars(&value) <= 130 && RESULT_LOADING.starts(&value).is_some() {
            return Some("results are still loading");
        }
        if short && LOADING_TEXT.whole(&value).is_some() {
            return Some("main content is still loading");
        }
    }
    // What the reading shows is looked for when a slot first asks.
    let (mut empty, mut prices, mut times) = (None, None, None);
    let mut marker = String::new();
    for &n in &nodes {
        if short
            && tree.attrs(n).len() > 0
            && (SKELETON.is(tree.at(n, "class")) || (Some(n) == main && tree.attr(n, "aria-busy") == Some("true")))
        {
            return Some("main content is still loading");
        }
        let Some(reason) = slot(tree, n, &mut marker) else { continue };
        let present = match reason {
            NOT_LOADED => *empty.get_or_insert_with(|| EMPTY.is(&text)),
            PRICES => *prices.get_or_insert_with(|| PRICE_TEXT.is(&text)),
            _ => *times.get_or_insert_with(|| TIME_TEXT.is(&text)),
        };
        if !present
            && !visible(tree, n).iter().any(|k| !py::strip(tree.text(*k)).is_empty())
            && tree.at(n, "content").is_empty()
            && tree.at(n, "datetime").is_empty()
        {
            return Some(reason);
        }
    }
    None
}
