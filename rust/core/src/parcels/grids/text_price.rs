//! `engine.extract.product.text_price`
//!
//! `_pieces` is a generator in Python; here it hands each piece to the caller and stops when the caller says so.
use crate::data::product_text_price::{BLOCK_CHARS, INLINE, SKIP, STOP};
use crate::fail::R;
use crate::joint::product_price::Decimal;
use crate::joint::product_text_price::amounts;
use crate::names::t;
use crate::patterns::product_text_price::{FROM, MONEY, SECONDARY, SHIPPING, VALUE_1, VALUE_2};
use crate::py::{chars, lower, squash, strip};
use crate::tree::{Id, Tree};
use std::collections::HashSet;

fn hidden(tree: &Tree, n: Id) -> bool {
    SKIP.has(tree.tag(n))
        || tree.frame_url(n).is_some()
        || lower(tree.at(n, "aria-hidden")) == "true"
        || tree.style(n, "visibility") == Some("hidden")
        || tree.style(n, "opacity") == Some("0")
        || {
            let (class, id) = (tree.at(n, "class"), tree.at(n, "id"));
            (!class.is_empty() || !id.is_empty()) && SECONDARY.is(&format!("{class} {id}"))
        }
}

fn inline(tree: &Tree, n: Id) -> bool {
    tree.walk(n).all(|k| INLINE.has(tree.tag(k)))
}

/// Every piece after the heading with something printed in it, until `take` says stop or 600 characters are passed.
fn pieces(tree: &Tree, root: Id, heading: Id, mut take: impl FnMut(&str)) {
    let mut read = 0;
    let mut piece = |raw: &str| {
        let text = squash(raw);
        if text.is_empty() {
            return true;
        }
        read += chars(&text);
        if read as i64 > BLOCK_CHARS {
            return false;
        }
        if !SHIPPING.is(&text) {
            take(&text);
        }
        true
    };
    let mut started = false;
    let mut stack = vec![root];
    while let Some(n) = stack.pop() {
        if n == heading {
            started = true;
            continue;
        }
        if hidden(tree, n) {
            continue;
        }
        if started && STOP.has(tree.tag(n)) && tree.boxed(n) {
            return;
        }
        let text = tree.tag(n) == t::TEXT;
        if !text && tree.boxed(n) && inline(tree, n) {
            if started {
                let whole: String = tree.walk(n).filter(|&k| tree.tag(k) == t::TEXT && tree.boxed(k)).map(|k| tree.text(k)).collect();
                if !piece(&whole) {
                    return;
                }
            }
            continue;
        }
        if text {
            if started && tree.boxed(n) && !piece(tree.text(n)) {
                return;
            }
            continue;
        }
        stack.extend(tree.kids(n).iter().rev());
    }
}

/// The one amount shown in the item's own block, as printed; None when not exactly one.
pub fn item_price(tree: &Tree, root: Id, heading: Option<Id>) -> R<Option<String>> {
    let Some(heading) = heading else { return Ok(None) };
    let mut keys: HashSet<String> = HashSet::new();
    let mut first = None;
    pieces(tree, root, heading, |text| {
        for amount in amounts(text) {
            keys.insert(amount.key);
            first.get_or_insert(amount.shown);
        }
    });
    Ok(first.filter(|_| keys.len() == 1))
}

fn value(number: &str) -> Option<Decimal> {
    let cents = VALUE_1.search(number);
    let digits = VALUE_2.put(&number[..cents.as_ref().map_or(number.len(), |c| c.start())], "");
    if digits.is_empty() {
        return None;
    }
    Some(match cents {
        Some(c) => Decimal::new(&format!("{digits}.{}", c.at(1))),
        None => Decimal::new(&digits),
    })
}

/// The word before and the unit after the declared amount in the item's own block.
pub fn declared_unit(tree: &Tree, root: Id, heading: Option<Id>, number: &Decimal) -> R<Option<(String, String)>> {
    let Some(heading) = heading else { return Ok(None) };
    let mut found: HashSet<(String, String)> = HashSet::new();
    pieces(tree, root, heading, |text| {
        for m in MONEY.each(text) {
            let stated = m.name("a").filter(|a| !a.is_empty()).or(m.name("b")).unwrap_or("");
            if value(stated).as_ref() != Some(number) {
                continue;
            }
            let before = strip(&text[..m.start()]);
            let before = if FROM.whole(before).is_some() { before } else { "" };
            found.insert((before.to_string(), strip(m.name("unit").unwrap_or("")).to_string()));
        }
    });
    let one = found.len() == 1;
    Ok(found.into_iter().next().filter(|f| one && !(f.0.is_empty() && f.1.is_empty())))
}
