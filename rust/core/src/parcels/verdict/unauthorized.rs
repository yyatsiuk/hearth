//! `engine.detect.unauthorized`
use crate::joint::detect_verdict::Block;
use crate::names::t;
use crate::page::Page;
use crate::patterns::detect_unauthorized::PASSWORD;
use crate::py::{lower, strip};
use crate::tree::Tree;

/// `REFUSAL`
pub fn refusal() -> Block {
    Block {
        kind: "http_401".into(),
        evidence: "HTTP 401 with no sign-in form and no authentication scheme named: a refusal from the site's edge, not an account page".into(),
        suggestion: "The site refused this reader at its edge. The page's full address, the one the site itself links to (an event or product address with its name in it), may read: try that once.".into(),
    }
}
pub fn bare_401(tree: &Tree, http_status: Option<i64>, headers: &[(&str, &str)], markers: &str, sign_in: bool, html: bool, snapshot: Option<&Page>) -> bool {
    let scheme = headers.iter().find(|h| h.0 == "www-authenticate").map_or("", |h| h.1);
    if http_status != Some(401) || !html || sign_in || !strip(scheme).is_empty() {
        return false;
    }
    !password_field(tree, markers, snapshot)
}
fn password_field(tree: &Tree, markers: &str, snapshot: Option<&Page>) -> bool {
    let Some(snapshot) = snapshot else { return PASSWORD.is(markers) };
    tree.walk(snapshot.root).any(|n| tree.tag(n) == t::INPUT && lower(tree.at(n, "type")) == "password")
}
