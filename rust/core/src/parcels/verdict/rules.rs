//! `engine.detect.verdict`
use super::detect_check_page::check_page;
use super::detect_facts::{Asked, Facts};
use super::detect_landing::lost_document;
use super::detect_login_teaser::login_preview;
use super::detect_refusal::{only_asks_proof, only_refuses};
use super::detect_region_restricted::region_restriction;
use super::detect_script_required::script_required;
use super::detect_unauthorized::{bare_401, refusal};
use super::policy_throttle::retry_after_seconds;
use super::{Block, Verdict, split_url};
use crate::data::detect_check_page::SHORT_UNITS;
use crate::data::detect_constants::TEASER_UNITS;
use crate::data::detect_facts::SUBSTANTIAL_UNITS;
use crate::data::detect_verdict as limit;
use crate::data::policy_host_pause::RATE_LIMIT_STEP;
use crate::fail::{Fail, R};
use crate::parcels::signs::{screen_lines, subscription_preview, timed_check, verification_notice as widget_notice};
use crate::patterns::detect_verdict as pat;
use crate::py::{chars, fold, lines, lower, lstrip, rpartition, squash, strip, units, word};
use crate::tree::Tree;
use crate::url::{clean_url, unquote};

fn verdict(status: &str, kind: &str, evidence: impl Into<String>, suggestion: impl Into<String>) -> Verdict {
    Verdict {
        status: status.into(),
        block: Some(Block { kind: kind.into(), evidence: evidence.into(), suggestion: suggestion.into() }),
        warnings: vec![],
    }
}
fn blocked(kind: &str, evidence: impl Into<String>) -> Verdict {
    verdict("blocked", kind, evidence, limit::HUMAN)
}
fn title_parts(title: &str) -> impl Iterator<Item = &str> {
    pat::TITLE_PARTS.split(title).into_iter().flatten()
}
fn first_title_part(title: &str) -> &str {
    title_parts(title).next().unwrap_or("")
}
fn browser_notice(heading: &str, message: &str, rendered: bool) -> bool {
    let Some(notice) = pat::BROWSER_CHECK.starts(message) else { return false };
    let titled = ["checking your browser", "verifying your browser", "please wait", "recaptcha", "hcaptcha"]
        .contains(&heading.trim_end_matches([' ', '.', '…']));
    let tail = lstrip(&message[notice.end()..]);
    if tail.is_empty() {
        return titled || rendered;
    }
    titled
        && ["click here if", "please wait", "this may take", "this process is automatic", "you will be redirected", "protected by", "complete the check"]
            .iter()
            .any(|p| tail.starts_with(p))
}
pub fn standalone_verification(title: &str, text: &str, rendered: bool) -> bool {
    let title = lower(title);
    let heading = first_title_part(strip(&title));
    let message = squash(&lower(text));
    ((["security check", "security verification", "安全验证"].contains(&heading)
        && (message.contains("complete the security check to continue") || message.contains("verify you are human")))
        || (heading == "verifying your browser" && message.contains("complete the check below to continue"))
        || browser_notice(heading, &message, rendered))
        && units(&message) < 80
}
fn error_page(heading: &str, text: &str, read: i64, http_status: Option<i64>, content: &str, short: bool) -> Option<Verdict> {
    let parts: Vec<&str> = title_parts(heading).map(strip).filter(|p| !p.is_empty()).collect();
    for (status, title, body, step) in [
        ("not_found", &pat::NOT_FOUND_TITLE, &pat::NOT_FOUND_TEXT, "Check the URL or use an archive."),
        ("error", &pat::FAILED_TITLE, &pat::FAILED_TEXT, "Try later if the site recovers."),
    ] {
        let titled = if read < limit::ERROR_TITLE_UNITS { parts.iter().copied().find(|p| title.whole(p).is_some()) } else { None };
        let said = if read < limit::ERROR_TEXT_UNITS {
            body.search(content).or_else(|| if short { body.search(text) } else { None })
        } else {
            None
        };
        let phrase = titled.filter(|p| !p.is_empty()).or_else(|| said.map(|m| m.all()));
        if let Some(phrase) = phrase.filter(|p| !p.is_empty()) {
            let served = http_status.map_or("no HTTP status".to_string(), |s| format!("HTTP {s}"));
            return Some(verdict(status, "error_page", format!("The page says \"{}\" ({served})", squash(phrase)), step));
        }
    }
    None
}
fn listing_redirect(requested: &str, end_url: &str, heading: &str) -> R<bool> {
    let (start, end) = (split_url(requested)?, split_url(end_url)?);
    let site = |netloc: &str| {
        let netloc = lower(netloc);
        netloc.strip_prefix("www.").unwrap_or(&netloc).to_string()
    };
    if start.hostname().is_none() || site(&start.netloc) != site(&end.netloc) || !end.fragment.is_empty() {
        return Ok(false);
    }
    if !end.query.is_empty() {
        let clean = clean_url(end_url, "")?;
        if !split_url(clean.as_deref().filter(|c| !c.is_empty()).unwrap_or(end_url))?.query.is_empty() {
            return Ok(false);
        }
    }
    let (first, second) = (lower(&start.path), lower(&end.path));
    let source: Vec<&str> = first.trim_matches('/').split('/').collect();
    let target: Vec<&str> = second.trim_matches('/').split('/').collect();
    if source.len() < 2 || source == target {
        return Ok(false);
    }
    let label = first_title_part(strip(heading));
    let label = label.strip_prefix("all ").unwrap_or(label);
    let (before, last) = (source[source.len() - 2], target[target.len() - 1]);
    if ["p", "product", "products", "item", "items"].contains(&before) {
        let listing = ["products", "catalog", "catalogue"];
        return Ok(listing.contains(&label)
            && (listing.contains(&last) || (target.len() >= 2 && ["cat", "category", "categories", "collections"].contains(&target[target.len() - 2]))));
    }
    Ok(["article", "articles", "post", "posts", "story", "stories"].contains(&before)
        && ["articles", "posts", "stories"].contains(&last)
        && label == last)
}
fn segments(path: &str) -> Vec<String> {
    let path = unquote(path);
    let path = lower(&path);
    path.split('/')
        .map(|part| pat::PAGE_SUFFIX.put(part, ""))
        .filter(|name| !name.is_empty())
        .map(|name| pat::SEGMENTS_1.put(&name, "").into_owned())
        .collect()
}
fn address_words(path: &str) -> Vec<String> {
    let path = unquote(path);
    let path = lower(&path);
    let leaf = pat::PAGE_SUFFIX.put(rpartition(path.trim_end_matches('/'), "/").2, "");
    pat::ADDRESS_WORDS_1
        .all(&leaf)
        .into_iter()
        .filter(|w| chars(w) >= 3 && !limit::ADDRESS_STOPWORDS.contains(w))
        .map(str::to_string)
        .collect()
}
/// `re.search(rf"\b{re.escape(word)}\b", text)` for a word made of letters and digits.
fn holds_word(text: &str, needle: &str) -> bool {
    let mut from = 0;
    while let Some(at) = text[from..].find(needle) {
        let (start, end) = (from + at, from + at + needle.len());
        if !text[..start].chars().next_back().is_some_and(word) && !text[end..].chars().next().is_some_and(word) {
            return true;
        }
        from = start + text[start..].chars().next().map_or(1, char::len_utf8);
    }
    false
}
pub fn error_landing(requested: &str, end_url: &str, heading: &str, text: &str, read: i64) -> R<Option<String>> {
    let (start, end) = (split_url(requested)?, split_url(end_url)?);
    if start.hostname().is_none()
        || end.hostname().is_none()
        || read >= SUBSTANTIAL_UNITS
        || lower(start.path.trim_end_matches('/')) == lower(end.path.trim_end_matches('/'))
    {
        return Ok(None);
    }
    let (asked, landed) = (segments(&start.path), segments(&end.path));
    let missing = |s: &String| pat::MISSING_SEGMENT.whole(s).is_some();
    let failed = |s: &String| pat::ERROR_SEGMENT.whole(s).is_some();
    if asked.iter().any(|s| missing(s) || failed(s)) {
        return Ok(None);
    }
    if landed.iter().any(missing) {
        return Ok(Some("the site's error page".into()));
    }
    let gone = title_parts(heading)
        .map(strip)
        .filter(|p| !p.is_empty())
        .find(|p| pat::GONE_TITLE.whole(p).is_some() || pat::NOT_FOUND_TITLE.whole(p).is_some());
    if gone.is_none() && !landed.iter().any(failed) {
        return Ok(None);
    }
    if address_words(&start.path).iter().any(|w| holds_word(text, w)) {
        return Ok(None);
    }
    Ok(Some(gone.map_or_else(|| "the site's error page".into(), |g| format!("an error page titled \"{g}\""))))
}
fn request_notice(text: &str, read: i64) -> Option<String> {
    if read >= limit::ERROR_TEXT_UNITS {
        return None;
    }
    let message = squash(text);
    (chars(&message) <= 400 && pat::REQUEST_NOTICE.whole(&message).is_some()).then_some(message)
}
fn not_rendered(text: &str, content: &str, read: i64) -> Option<Verdict> {
    let shown = [content, text].into_iter().map(squash).find(|t| pat::LOADING.whole(t).is_some());
    if read > limit::NOT_RENDERED_UNITS {
        return None;
    }
    let shown = shown?;
    let evidence = format!("The page still showed only \"{shown}\" when reading stopped: its content is drawn by a script that had not finished.");
    Some(verdict("error", "not_rendered", evidence, limit::NOT_RENDERED_STEP))
}
fn needs_script(text: &str, read: i64) -> Option<Verdict> {
    let notice = script_required(text, read)?;
    let evidence = format!("The page showed only a notice that it needs JavaScript or another browser: \"{notice}\". Its content was not drawn.");
    Some(verdict("error", "not_rendered", evidence, limit::NOT_RENDERED_STEP))
}
fn readable(text: &str) -> bool {
    pat::READABLE.is(text)
}
/// `incomplete`: whether a warning of the document starts with "incomplete:".
pub fn unreadable_body(markdown: &str, title: Option<&str>, incomplete: bool, visible: &str, retained: &str) -> Option<Block> {
    let not_rendered = |evidence: &str, suggestion: &str| {
        Some(Block { kind: "not_rendered".into(), evidence: evidence.into(), suggestion: suggestion.into() })
    };
    let mut body = strip(markdown).to_string();
    if body.contains("[Image: ") && !retained.contains("[Image: ") {
        let without = pat::UNREADABLE_BODY_1.put(&body, "").into_owned();
        body = strip(&pat::UNREADABLE_BODY_3.put(&without, "")).to_string();
    }
    let gap = if !readable(&body) {
        if !readable(visible) && !readable(markdown) {
            return not_rendered("The page rendered no text: nothing readable was on screen when reading stopped.", limit::NOT_RENDERED_STEP);
        }
        "No body text was read from the page."
    } else {
        let mut held = lines(&body).into_iter().map(strip).filter(|l| !l.is_empty() && *l != "---");
        let heading = held.next().unwrap_or("");
        let titled = pat::UNREADABLE_BODY_4.starts(heading).is_some()
            || title.filter(|t| !t.is_empty()).is_some_and(|t| fold(heading) == fold(strip(t)));
        if !titled || held.any(readable) {
            return None;
        }
        if pat::ACTION_PROMPT.whole(heading).is_some() || pat::UNREADABLE_BODY_2.is(heading) {
            return None;
        }
        if pat::STATUS_BULLETIN.is(heading) && !incomplete {
            return None;
        }
        "Only the page title was read. No body text was available."
    };
    not_rendered(gap, "Open the page in a browser to inspect its contents.")
}

// --- the rules, in the order of `_BLOCKING` -------------------------------------------------
type Rule = fn(&Tree, &Facts) -> R<Option<Verdict>>;

fn rate_limited(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let asked = page.asked.http_status;
    Ok((matches!(asked, Some(403 | 429 | 503)) && !page.rate_headers.is_empty() && page.limited)
        .then(|| verdict("blocked", "rate_limited", limit_evidence(page), limit_step(page))))
}
fn limit_evidence(page: &Facts) -> String {
    let status = match page.asked.http_status {
        Some(503) => "HTTP 503 service unavailable".to_string(),
        other => format!("HTTP {}", other.unwrap_or_default()),
    };
    let held: Vec<String> = page.rate_headers.iter().map(|(k, v)| format!("{k}: {v}")).collect();
    format!("{status}; {}", held.join("; "))
}
fn limit_step(page: &Facts) -> String {
    let named = page.rate_headers.iter().filter(|(k, _)| k == "retry-after" || k.ends_with("reset")).any(|(k, v)| {
        if k == "retry-after" { retry_after_seconds(Some(v), None) > 0.0 } else { !["", "0"].contains(&strip(v)) }
    });
    let wait = "Do not retry before the reported reset or retry-after time.";
    if page.asked.http_status == Some(503) {
        return format!("The service is unavailable. {}", if named { wait } else { "Try again later." });
    }
    if named { wait.into() } else { RATE_LIMIT_STEP.into() }
}
fn cloudflare_challenge(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    if page.header("cf-mitigated") == Some("challenge") {
        return Ok(Some(blocked("cloudflare_challenge", "cf-mitigated: challenge")));
    }
    let missing_doi = page.asked.http_status == Some(404)
        && strip(page.heading()) == "error: doi not found"
        && split_url(page.asked.final_url)?.hostname().as_deref() == Some("doi.org")
        && squash(page.text()).contains("this doi cannot be found in the doi system")
        && !pat::VERIFICATION_TEXT.is(page.text());
    let held = page.short() && (page.heading().starts_with("just a moment") || (page.dom().contains("cf-chl-") && !missing_doi));
    Ok(held.then(|| blocked("cloudflare_challenge", "Cloudflare interstitial did not clear")))
}
fn vendor_challenge(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let vendors: [(&str, &[&str]); 3] = [
        ("datadome", &["captcha-delivery.com", "datadome-captcha"]),
        ("perimeterx", &["px-captcha", "px-block", "perimeterx"]),
        ("akamai", &["errors.edgesuite.net", "akamai-error", "akamai-reference"]),
    ];
    for (kind, signals) in vendors {
        if page.short() && signals.iter().any(|s| page.dom().contains(s)) {
            return Ok(Some(blocked(kind, format!("{kind} challenge marker with withheld content"))));
        }
    }
    Ok(None)
}
fn check_product_page(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    if !matches!(page.asked.http_status, None | Some(200 | 202 | 403 | 503)) {
        return Ok(None);
    }
    let headers: Vec<(&str, &str)> = page.headers.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
    let evidence = check_page(page.heading(), page.text(), page.dom(), &lower(page.asked.content), page.units(), &headers);
    Ok(evidence.map(|e| blocked("waf_generic", e)))
}
fn gone(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    Ok(match page.asked.http_status {
        Some(s @ (404 | 410)) => Some(verdict("not_found", &format!("http_{s}"), format!("HTTP {s}"), "Check the URL or use an archive.")),
        _ => None,
    })
}
const WIDGET: &str = "The page asks the visitor to complete a verification check.";
fn timed_verification(tree: &Tree, page: &Facts) -> R<Option<Verdict>> {
    if page.short()
        && let Some(snapshot) = &page.asked.snapshot
        && matches!(page.asked.http_status, Some(200 | 403))
        && timed_check(tree, snapshot, page.text())?
    {
        return Ok(Some(blocked("verification_widget", WIDGET)));
    }
    Ok(None)
}
fn human_verification(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let verify_yourself = first_title_part(strip(page.heading())) == "security measure" && page.text().contains("please verify yourself");
    let human_title = pat::HUMAN_TITLE.whole(first_title_part(strip(page.heading()))).is_some();
    let prompt = page.asked.button_prompt.filter(|p| !p.is_empty());
    let held = page.short()
        && ((prompt.is_some() && matches!(page.asked.http_status, Some(200 | 403)))
            || page.text().contains("prove your humanity")
            || verify_yourself
            || (human_title && page.units() < 80)
            || (page.security_heading() && page.text().contains("verify you are human"))
            || (page.security_heading() && page.units() < 80 && pat::CHECK_RUNNING.is(page.text()))
            || (page.dom().contains("captcha") && (page.text().contains("verify you are human") || page.heading().contains("security check")))
            || standalone_verification(page.heading(), page.text(), page.asked.rendered));
    Ok(held.then(|| {
        let evidence = prompt.map_or_else(|| "Human verification challenge with withheld content".to_string(), |p| format!("Visitor-check form: \"{p}\""));
        blocked("waf_generic", evidence)
    }))
}
fn verification_notice(tree: &Tree, page: &Facts) -> R<Option<Verdict>> {
    if page.short()
        && let Some(snapshot) = &page.asked.snapshot
        && matches!(page.asked.http_status, Some(200 | 403))
        && widget_notice(tree, snapshot, page.text())?
    {
        return Ok(Some(blocked("verification_widget", WIDGET)));
    }
    Ok(None)
}
fn region_restricted(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let segment = region_restriction(page.asked.requested_url, page.asked.final_url, page.units())?;
    Ok(segment.map(|segment| {
        let evidence = format!("The request was redirected to \"{segment}\", the site's page for regions it refuses.");
        verdict("blocked", "region_restricted", evidence, "The site refuses this region. Do not retry; use another source.")
    }))
}
fn plain_rate_limit(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    Ok((page.asked.http_status == Some(429)).then(|| verdict("blocked", "http_429", "HTTP 429", RATE_LIMIT_STEP)))
}
fn bare_401_rule(tree: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let headers: Vec<(&str, &str)> = page.headers.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
    let sign_in = page.login()?;
    let bare = bare_401(tree, page.asked.http_status, &headers, page.dom(), sign_in, page.html_page, page.asked.snapshot.as_ref());
    Ok(bare.then(|| Verdict { status: "blocked".into(), block: Some(refusal()), warnings: vec![] }))
}
fn login_wall(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let held = matches!(page.asked.http_status, Some(401 | 999)) || (page.short() && page.login()?);
    Ok(held.then(|| verdict("login_wall", "login_required", "Content needs an account", "Use an account-specific tool or your own browser.")))
}
fn consent_wall(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let only = page.asked.consent_only;
    let held = only == Some(true)
        || (only.is_none()
            && page.short()
            && (page.heading().contains("consent required")
                || (page.text().contains("before you continue") && page.text().contains("consent") && page.dom().contains("dialog"))));
    Ok(held.then(|| verdict("consent_wall", "consent_required", "Content is withheld pending consent", limit::CONSENT)))
}
fn forbidden(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    Ok(match page.asked.http_status {
        Some(s @ (403 | 406)) => Some(blocked("http_403", format!("HTTP {s}"))),
        _ => None,
    })
}
fn refusal_page(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let status = page.asked.http_status;
    if !matches!(status, None | Some(200 | 202)) {
        return Ok(None);
    }
    let title = strip(page.asked.title);
    let names: Vec<&str> = title_parts(title).collect();
    let Some(named) = only_refuses(title, &names, page.asked.visible_text) else { return Ok(None) };
    let served = status.map_or_else(|| "no HTTP status".to_string(), |s| format!("HTTP {s}"));
    Ok(Some(blocked("refusal_page", format!("The page says \"{}\" and nothing else ({served})", squash(named)))))
}
fn proof_page(tree: &Tree, page: &Facts) -> R<Option<Verdict>> {
    if !matches!(page.asked.http_status, None | Some(200 | 202 | 403)) || page.units() as i64 >= SHORT_UNITS {
        return Ok(None);
    }
    let text = match &page.asked.snapshot {
        Some(snapshot) => screen_lines(tree, snapshot.root, None).join("\n"),
        None => page.asked.visible_text.to_string(),
    };
    let title = strip(page.asked.title);
    let names: Vec<&str> = title_parts(title).collect();
    let Some(named) = only_asks_proof(title, &names, &text) else { return Ok(None) };
    Ok(Some(blocked("waf_generic", format!("The page asks \"{}\" and only explains the check", squash(named)))))
}
fn home_redirect(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let (requested, end) = (page.asked.requested_url, page.asked.final_url);
    if requested.is_empty() {
        return Ok(None);
    }
    // The joint `home_landing` answers false where Python raises.
    split_url(requested)?;
    split_url(end)?;
    if crate::joint::text_links::home_landing(requested, end)? {
        let evidence = format!("The requested page redirected to the site's home page ({end}).");
        return Ok(Some(verdict("not_found", "home_redirect", evidence, "Check the product or page link.")));
    }
    let lost = if page.html_page { lost_document(requested, end, page.text(), page.dom())? } else { None };
    Ok(lost.map(|block| Verdict { status: "not_found".into(), block: Some(block), warnings: vec![] }))
}
fn error_redirect(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    if page.asked.http_status.is_some_and(|s| s >= 400) {
        return Ok(None);
    }
    let content = lower(page.asked.content);
    let landed = error_landing(
        page.asked.requested_url,
        page.asked.final_url,
        page.heading(),
        if content.is_empty() { page.text() } else { &content },
        page.asked.content_units_read.unwrap_or_else(|| page.units()),
    )?;
    Ok(landed.map(|landed| {
        let evidence = format!("The requested page redirected to {landed} ({}).", page.asked.final_url);
        verdict("not_found", "error_redirect", evidence, "Check the URL or use an archive.")
    }))
}
/// `json.dumps(text, ensure_ascii=False)`.
fn json_text(text: &str) -> String {
    let mut out = String::from('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if c < ' ' => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}
fn http_error(_: &Tree, page: &Facts) -> R<Option<Verdict>> {
    let asked = &page.asked;
    let kind = page.header("content-type").unwrap_or("");
    let html = strip(kind.split(';').next().unwrap_or("")) == "text/html";
    let provisional = matches!(asked.http_status, Some(400 | 405 | 415))
        && asked.content_units_read.is_none()
        && ((!asked.rendered && asked.requested_url.is_empty() && (asked.visible_text.is_empty() || html))
            || (asked.rendered && !asked.requested_url.is_empty() && html && asked.content.is_empty()));
    let Some(status) = asked.http_status.filter(|s| *s >= 400 && !provisional) else { return Ok(None) };
    if status >= 500 && !page.short() && asked.content_units_read.is_none_or(|u| u >= SUBSTANTIAL_UNITS) {
        return Ok(Some(Verdict { status: "ok".into(), block: None, warnings: vec![format!("http_{status}_with_content")] }));
    }
    let shown = squash(if asked.content.is_empty() { asked.visible_text } else { asked.content });
    let mut evidence = format!("HTTP {status}");
    if !shown.is_empty() && chars(&shown) <= 300 && (asked.rendered || kind.starts_with("text/plain")) {
        evidence.push_str(": ");
        evidence.push_str(&json_text(&shown));
    }
    let step = if status >= 500 { "Try later if the site recovers." } else { "Check the site's response and the request." };
    Ok(Some(verdict("error", "http_error", evidence, step)))
}
const BLOCKING: &[Rule] = &[
    rate_limited,
    cloudflare_challenge,
    vendor_challenge,
    check_product_page,
    gone,
    timed_verification,
    human_verification,
    verification_notice,
    proof_page,
    plain_rate_limit,
    region_restricted,
    bare_401_rule,
    login_wall,
    consent_wall,
    forbidden,
    refusal_page,
    home_redirect,
    error_redirect,
    http_error,
];
fn warnings(tree: &Tree, page: &Facts) -> R<Verdict> {
    let asked = &page.asked;
    let mut warnings = vec![];
    let read = asked.content_units_read.unwrap_or_else(|| units(page.text()) as i64);
    let shown = if asked.content.is_empty() { asked.visible_text } else { asked.content };
    if asked.rendered
        && let Some(message) = request_notice(shown, read)
    {
        return Ok(verdict("error", "error_page", message, "Correct the request using the page's instructions."));
    }
    if asked.rendered {
        let failure = error_page(page.heading(), page.text(), read, asked.http_status, &lower(asked.content), page.short())
            .or_else(|| not_rendered(asked.visible_text, asked.content, read))
            .or_else(|| needs_script(shown, read));
        if let Some(failure) = failure {
            return Ok(failure);
        }
    }
    let mut paywall = read < TEASER_UNITS
        && ((asked.snapshot.is_none() && page.dom().contains("paywall"))
            || page.text().contains("subscription to read")
            || pat::WARNINGS_1.is(page.text()));
    if !paywall && let Some(snapshot) = &asked.snapshot {
        let read_units = usize::try_from(read).map_err(|_| Fail::Python("a negative word count"))?;
        paywall = subscription_preview(tree, snapshot, read_units)? || login_preview(tree, snapshot, read)?;
    }
    if paywall {
        warnings.push("possible_paywall".to_string());
    }
    if !asked.requested_url.is_empty() && listing_redirect(asked.requested_url, asked.final_url, page.heading())? {
        warnings.push(limit::LISTING_WARNING.to_string());
    }
    Ok(Verdict { status: "ok".into(), block: None, warnings })
}
pub fn detect(tree: &Tree, asked: Asked) -> R<Verdict> {
    let page = Facts::new(asked);
    for rule in BLOCKING {
        if let Some(found) = rule(tree, &page)? {
            return Ok(found);
        }
    }
    warnings(tree, &page)
}
