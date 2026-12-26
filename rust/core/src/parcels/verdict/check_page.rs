//! `engine.detect.check_page`
use crate::data::detect_check_page::{HOLDING_UNITS, PRODUCT_HEADERS, SHORT_UNITS};
use crate::patterns::detect_check_page::{CHECK_MECHANISM, CHECK_SENTENCE, FIRST_PART_1, GUARD, POW_TEXT, TICK, WAITING};
use crate::py::{lines, lower, strip};

/// `PRODUCTS`: nested tuples, which `data.rs` does not carry.
const PRODUCTS: &[(&str, &[&str])] = &[("Anubis", &["anubis_challenge", "/cmd/anubis/"]), ("Cerberus", &["/.cerberus/"])];

fn first_part(title: &str) -> &str {
    FIRST_PART_1.split(title).first().copied().flatten().unwrap_or("")
}
fn product(dom: &str, headers: &[(&str, &str)]) -> Option<&'static str> {
    for (name, markers) in PRODUCTS {
        if markers.iter().any(|m| dom.contains(m)) {
            return Some(name);
        }
    }
    for row in PRODUCT_HEADERS {
        let (header, value, name) = (row[0], row[1], row[2]);
        if lower(headers.iter().find(|h| h.0 == header).map_or("", |h| h.1)) == value {
            return Some(name);
        }
    }
    None
}
fn says_check(heading: &str, content: &str) -> bool {
    let first = lines(content).into_iter().find(|line| !strip(line).is_empty()).unwrap_or("");
    let names = [first_part(strip(heading)), strip(first).trim_start_matches(['#', ' '])];
    names.iter().any(|name| CHECK_SENTENCE.whole(name).is_some())
}
fn waits(text: &str, dom: &str, headers: &[(&str, &str)]) -> bool {
    WAITING.is(text) || CHECK_MECHANISM.is(dom) || headers.iter().any(|h| h.0 == "refresh")
}
fn asks_for_a_tick(text: &str) -> bool {
    text.contains("human verification") && TICK.is(text) && GUARD.is(text)
}
pub fn check_page(heading: &str, text: &str, dom: &str, content: &str, units: i64, headers: &[(&str, &str)]) -> Option<String> {
    if let Some(product) = product(dom, headers)
        && units < SHORT_UNITS
        && (POW_TEXT.is(heading) || POW_TEXT.is(text) || heading.contains("challenge"))
    {
        return Some(format!("{product} proof-of-work check page with withheld content"));
    }
    if units < HOLDING_UNITS && says_check(heading, content) && waits(text, dom, headers) {
        return Some("Visitor-check page with withheld content".into());
    }
    if units < HOLDING_UNITS && dom.contains("captcha") && asks_for_a_tick(text) {
        return Some("Human verification challenge with withheld content".into());
    }
    None
}
