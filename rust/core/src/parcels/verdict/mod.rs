//! Parcel `verdict`: is this page readable: walls, errors, checks.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. Where Python raises on an
//! address it cannot split, this port leaves the page to Python.
use crate::fail::{Fail, R};
use crate::joint::detect_verdict::{Block, Verdict};
use crate::page::Page;
use crate::tree::Tree;
use crate::url::{Split, urlsplit};
use crate::value::V;

/// An argument that a recording may leave out because Python has a default for it.
fn given<'a>(a: &'a V, name: &str) -> Option<&'a V> {
    let held = match a {
        V::Rec(_, held) => held.iter().find(|f| f.0 == name).map(|f| &f.1),
        V::Map(_) => Some(a.key(name)),
        _ => None,
    };
    held.filter(|v| !v.is_none())
}
fn status(v: &V) -> Option<i64> {
    (!v.is_none()).then(|| v.int())
}
fn page_of(v: &V) -> Option<Page> {
    (!v.is_none()).then(|| Page::from(v))
}

/// `urlsplit(url)` where Python does not catch the ValueError.
fn split_url(url: &str) -> R<Split> {
    urlsplit(url)?.ok_or(Fail::Python("an address Python refuses"))
}

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let s = |k: &str| a.get(k).str();
    let n = |k: &str| a.get(k).int();
    let opt = |k: &str| given(a, k).and_then(V::opt_str);
    Some(match name {
        "detect_check_page.check_page" => Ok(detect_check_page::check_page(
            s("heading"), s("text"), s("dom"), s("content"), n("units"), &a.get("headers").pairs(),
        )
        .into()),
        "detect_landing.lost_document" => detect_landing::lost_document(s("requested"), s("final"), s("text"), s("markers")).map(V::from),
        "detect_login_teaser.login_preview" => {
            detect_login_teaser::login_preview(t, &Page::from(a.get("snapshot")), n("read")).map(V::from)
        }
        "detect_refusal.only_asks_proof" => {
            Ok(detect_refusal::only_asks_proof(s("title"), &a.get("names").strs(), s("text")).into())
        }
        "detect_refusal.only_refuses" => Ok(detect_refusal::only_refuses(s("title"), &a.get("names").strs(), s("text")).into()),
        "detect_region_restricted.region_restriction" => {
            detect_region_restricted::region_restriction(s("requested"), s("final"), n("units")).map(V::from)
        }
        "detect_script_required.script_required" => Ok(detect_script_required::script_required(s("text"), n("read")).into()),
        "detect_unauthorized.bare_401" => {
            let page = given(a, "snapshot").and_then(page_of);
            Ok(detect_unauthorized::bare_401(
                t, status(a.get("http_status")), &a.get("headers").pairs(), s("markers"), a.get("sign_in").bool(), a.get("html").bool(), page.as_ref(),
            )
            .into())
        }
        "detect_verdict.detect" => {
            let asked = detect_facts::Asked {
                http_status: status(a.get("http_status")),
                headers: a.get("headers").pairs(),
                final_url: s("final_url"),
                title: s("title"),
                visible_text: s("visible_text"),
                markers: s("markers"),
                content_units_read: given(a, "content_units_read").map(V::int),
                rendered: given(a, "rendered").is_some_and(V::bool),
                content: opt("content").unwrap_or(""),
                button_prompt: opt("button_prompt"),
                consent_only: given(a, "consent_only").map(V::bool),
                requested_url: opt("requested_url").unwrap_or(""),
                snapshot: given(a, "snapshot").and_then(page_of),
            };
            detect_verdict::detect(t, asked).map(V::from)
        }
        "detect_verdict.unreadable_body" => {
            let document = a.get("document");
            let incomplete = document.get("diagnostics").get("warnings").strs().iter().any(|w| w.starts_with("incomplete:"));
            Ok(detect_verdict::unreadable_body(
                document.get("markdown").str(), document.get("title").opt_str(), incomplete, s("visible"), s("retained"),
            )
            .map_or(V::None, V::from))
        }
        "policy_throttle.asks_to_wait" => {
            let held = given(a, "headers").map(V::pairs);
            Ok(policy_throttle::asks_to_wait(status(a.get("http_status")), a.get("retry_after").opt_str(), held.as_deref()).into())
        }
        "policy_throttle.retry_after_seconds" => {
            let now = given(a, "now").and_then(|v| crate::when::DateTime::parse(v.get("iso").str()));
            let seconds = policy_throttle::retry_after_seconds(a.get("value").opt_str(), now);
            // Python's "no wait" is the integer 0.
            Ok(if seconds == 0.0 { V::Int(0) } else { V::Float(seconds) })
        }
        _ => return None,
    })
}

#[path = "check_page.rs"]
pub mod detect_check_page;
#[path = "facts.rs"]
pub mod detect_facts;
#[path = "landing.rs"]
pub mod detect_landing;
#[path = "login_teaser.rs"]
pub mod detect_login_teaser;
#[path = "refusal.rs"]
pub mod detect_refusal;
#[path = "region_restricted.rs"]
pub mod detect_region_restricted;
#[path = "script_required.rs"]
pub mod detect_script_required;
#[path = "unauthorized.rs"]
pub mod detect_unauthorized;
#[path = "rules.rs"]
pub mod detect_verdict;
#[path = "throttle.rs"]
pub mod policy_throttle;
