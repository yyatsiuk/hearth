//! `engine.extract.product.price`
use crate::data::product_price::SKIP;
use crate::joint::product_price::{different, money, Price};
use crate::names::t;
use crate::patterns::product_price::{
    BUY_BOX, CURRENT, LABEL, LABELLED_AMOUNT, MODULE_PRICE_1, OTHER_OFFERS, PRICE_MODULE, PRICE_PART, SECONDARY,
    SPLIT_PRICE_1, SPLIT_PRICE_2,
};
use crate::py::{chars, lower, rpartition, split, strip};
use crate::tree::{Id, Tree};
use std::collections::{HashMap, HashSet};

fn aria_hidden(tree: &Tree, n: Id) -> bool {
    lower(tree.at(n, "aria-hidden")) == "true"
}
fn blank(tree: &Tree, n: Id) -> bool {
    tree.tag(n) == t::TEXT && strip(tree.text(n)).is_empty()
}
pub fn price_fragments(tree: &Tree, nodes: &[Id], accessible: bool) -> Vec<String> {
    let mut parts = vec![];
    let mut size = 0;
    for &node in nodes {
        for child in tree.walk(node) {
            let tag = tree.tag(child);
            let inline = matches!(tag, t::TEXT | t::SPAN | t::DIV | t::BDI | t::B | t::I | t::EM | t::STRONG | t::SMALL | t::SUP);
            if !inline || (accessible && aria_hidden(tree, child)) {
                return vec![];
            }
            let text = strip(tree.text(child));
            if !text.is_empty() {
                size += chars(text);
                if size > 80 {
                    return vec![];
                }
                parts.push(text.to_string());
            }
        }
    }
    parts
}
pub fn repeats_price(tree: &Tree, neighbor: Id, fragments: &[String]) -> bool {
    let label = price_fragments(tree, &[neighbor], true).concat();
    if money(&label).is_none() {
        return false;
    }
    if label == fragments.concat() {
        return true;
    }
    let (major, dot, minor) = rpartition(&label, ".");
    let Some((last, before)) = fragments.split_last() else { return false };
    dot && last == minor && before.concat() == major
}
/// The accessible amount where adjacent aria-hidden siblings draw the same price.
pub fn without_duplicate_prices(tree: &Tree, children: &[Id]) -> Vec<Id> {
    if !children.iter().any(|c| aria_hidden(tree, *c)) {
        return children.to_vec();
    }
    let siblings: Vec<(usize, Id)> = children.iter().copied().enumerate().filter(|&(_, c)| !blank(tree, c)).collect();
    let mut drop = HashSet::new();
    let mut start = 0;
    while start < siblings.len() {
        let mut end = start;
        while end < siblings.len() && aria_hidden(tree, siblings[end].1) {
            end += 1;
        }
        if end > start {
            let run = &siblings[start..end];
            let nodes: Vec<Id> = run.iter().map(|s| s.1).collect();
            let parts = price_fragments(tree, &nodes, false);
            let beside = [start.checked_sub(1), Some(end)];
            if !parts.is_empty()
                && beside.into_iter().flatten().filter_map(|n| siblings.get(n)).any(|s| repeats_price(tree, s.1, &parts))
            {
                drop.extend(run.iter().map(|s| s.0));
            }
        }
        start = end + 1;
    }
    children.iter().enumerate().filter(|(i, _)| !drop.contains(i)).map(|(_, c)| *c).collect()
}
/// Explicitly marked currency, major and minor units of one displayed amount.
pub fn split_price(tree: &Tree, n: Id) -> Option<Price> {
    if !(tree.boxed(n) && matches!(tree.tag(n), t::SPAN | t::DIV) && SPLIT_PRICE_1.is(tree.at(n, "class"))) {
        return None;
    }
    let mut parts: HashMap<&str, String> = HashMap::new();
    for child in shown_text_elements(tree, n) {
        for name in split(tree.at(child, "class")) {
            if let Some(found) = PRICE_PART.search(name) {
                if parts.contains_key(found.at(1)) {
                    return None;
                }
                parts.insert(found.at(1), strip(&tree.text_content(child)).to_string());
            }
        }
    }
    let part = |k: &str| parts.get(k).map_or("", String::as_str);
    let whole = part("whole").trim_end_matches(['.', ',']);
    let cents = part("fraction");
    let symbol = part("symbol");
    if !(SPLIT_PRICE_2.whole(cents).is_some() && matches!(symbol, "$" | "\u{a3}") && !whole.is_empty()) {
        return None;
    }
    let inferred = money(&format!("{symbol}{whole}.{cents}"));
    if let Some(inferred) = &inferred {
        for child in tree.walk(n) {
            let text = if tree.tag(child) == t::TEXT { tree.text(child) } else { tree.at(child, "aria-label") };
            if let Some(label) = money(text)
                && !different(inferred, &label)
            {
                return Some(label);
            }
        }
    }
    inferred
}
fn joined(tree: &Tree, nodes: &[Id]) -> String {
    nodes.iter().map(|k| tree.text(*k)).collect()
}
pub fn module_price(tree: &Tree, n: Id) -> Option<Price> {
    let marked = |key: &&str| PRICE_MODULE.is(tree.at(n, key));
    if !tree.boxed(n) || !["data-module-type", "data-test", "data-testid"].iter().any(marked) {
        return None;
    }
    let parts: Vec<&str> = shown_text(tree, n).into_iter().map(|k| strip(tree.text(k))).collect();
    let displayed = parts.join(" ");
    if let Some(amount) = money(&displayed) {
        return Some(amount);
    }
    MODULE_PRICE_1.starts(&displayed).and_then(|m| money(m.at(1)))
}
/// The card's accessible amount when it agrees with its split visible digits.
pub fn labelled_price(tree: &Tree, n: Id) -> String {
    let priced = |key: &&str| matches!(tree.attr(n, key), Some("product-price" | "current-price" | "price"));
    if !["data-automation-id", "data-testid", "data-test", "itemprop"].iter().any(priced) {
        return String::new();
    }
    let parts: Vec<&str> = shown_text(tree, n).into_iter().map(|k| strip(tree.text(k))).filter(|s| !s.is_empty()).collect();
    let witnesses: Vec<_> = parts.iter().filter_map(|p| LABELLED_AMOUNT.whole(p).map(|m| (*p, m))).collect();
    let [(text, found)] = &witnesses[..] else { return String::new() };
    let shown: String = parts.iter().filter(|p| *p != text).copied().collect();
    let current = found.at(1);
    if !shown.contains(&current.replace('.', "")) {
        return String::new();
    }
    match found.get(2).filter(|p| !p.is_empty()) {
        Some(prior) => format!("{current} \u{b7} Was {prior}"),
        None => current.to_string(),
    }
}
fn unseen(tree: &Tree, n: Id) -> bool {
    tree.style(n, "visibility") == Some("hidden") || tree.style(n, "opacity") == Some("0")
}
fn framed(tree: &Tree, n: Id) -> bool {
    tree.frame_url(n).is_some_and(|u| !u.is_empty())
}
fn add(found: &mut Vec<Price>, price: Price) {
    if !found.contains(&price) {
        found.push(price);
    }
}
fn only(mut found: Vec<Price>) -> Option<Price> {
    if found.len() == 1 { found.pop() } else { None }
}
/// Only a labelled price beside the item, before recommendations or another heading.
pub fn visible_price(tree: &Tree, root: Id, headings: &[Id]) -> Option<Price> {
    if headings.is_empty() {
        return None;
    }
    let mut result = vec![];
    let (mut active, mut labelled) = (false, false);
    let mut stack = vec![(root, false)];
    while let Some((n, mut in_price)) = stack.pop() {
        if SKIP.has(tree.tag(n)) || framed(tree, n) || unseen(tree, n) {
            continue;
        }
        if active && SECONDARY.is(&["class", "id", "data-testid"].map(|k| tree.at(n, k)).join(" ")) {
            continue;
        }
        if matches!(tree.tag(n), t::H1 | t::H2 | t::H3 | t::H4 | t::H5 | t::H6) && tree.boxed(n) {
            (active, labelled) = (headings.contains(&n), false);
        }
        if active {
            if let Some(price) = module_price(tree, n) {
                add(&mut result, price);
            }
            let price_tag = tree.attr(n, "itemprop") == Some("price") || split(&lower(tree.at(n, "class"))).any(|c| c == "price");
            if price_tag && tree.boxed(n) {
                // WooCommerce splits the currency and amount across inline nodes.
                let shown = joined(tree, &shown_text(tree, n));
                if let Some(found) = split_price(tree, n).or_else(|| money(&shown)) {
                    add(&mut result, found);
                }
            }
            in_price |= price_tag;
            if tree.tag(n) == t::TEXT && tree.boxed(n) {
                let text = strip(tree.text(n));
                if !text.is_empty() {
                    if (labelled || in_price)
                        && let Some(found) = money(text)
                    {
                        add(&mut result, found);
                    }
                    labelled = LABEL.whole(text.trim_end_matches(':')).is_some();
                }
            }
        }
        stack.extend(tree.kids(n).iter().rev().map(|c| (*c, in_price)));
    }
    only(result)
}
pub fn marks(tree: &Tree, n: Id) -> String {
    ["class", "id", "data-testid"].map(|k| tree.at(n, k)).join(" ")
}
/// The one current price shown in the page's product price or buy box.
pub fn buy_box_price(tree: &Tree, root: Id) -> Option<Price> {
    let mut found = vec![];
    let mut stack = vec![(root, false)];
    while let Some((n, mut boxed)) = stack.pop() {
        let marks = marks(tree, n);
        if SKIP.has(tree.tag(n))
            || framed(tree, n)
            || unseen(tree, n)
            || SECONDARY.is(&marks)
            || (boxed && OTHER_OFFERS.is(&marks))
        {
            continue;
        }
        if boxed && tree.boxed(n) && CURRENT.is(tree.at(n, "class")) {
            let shown = joined(tree, &shown_text(tree, n));
            if let Some(price) = money(strip(&shown)) {
                add(&mut found, price);
                continue;
            }
        }
        boxed = boxed || BUY_BOX.is(&marks);
        stack.extend(tree.kids(n).iter().rev().map(|c| (*c, boxed)));
    }
    only(found)
}
pub fn shown_text_elements(tree: &Tree, n: Id) -> Vec<Id> {
    let mut result = vec![];
    let mut stack = vec![n];
    while let Some(child) = stack.pop() {
        if SKIP.has(tree.tag(child)) || !tree.boxed(child) || unseen(tree, child) {
            continue;
        }
        result.push(child);
        stack.extend(tree.kids(child).iter().rev());
    }
    result
}
pub fn shown_text(tree: &Tree, n: Id) -> Vec<Id> {
    shown_text_elements(tree, n).into_iter().filter(|c| tree.tag(*c) == t::TEXT).collect()
}
