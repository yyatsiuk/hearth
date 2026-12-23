//! `engine.detect.consent_dialog`, `form_checks` and `subscription`.

/// `engine.detect.consent_dialog`
pub mod detect_consent_dialog {
    use crate::joint::content::readable_text;
    use crate::page::Page;
    use crate::patterns::detect_consent_dialog::{CHOICE, LOADING, PRIVACY};
    use crate::py::{alnum, fold, strip};
    use crate::tree::{Id, Tree};
    use std::collections::HashSet;

    fn consent(tree: &Tree, n: Id) -> bool {
        if (tree.name(n) != "dialog" && tree.attrs(n).len() == 0) || matches!(tree.style(n, "visibility"), Some("hidden" | "collapse")) {
            return false;
        }
        let Some(rect) = tree.rect(n) else { return false };
        if tree.style(n, "opacity") == Some("0")
            || tree.style(n, "display") == Some("none")
            || (tree.attr(n, "aria-hidden") == Some("true") && (rect.w <= 0.0 || rect.h <= 0.0))
        {
            return false;
        }
        if !(tree.name(n) == "dialog" || matches!(tree.attr(n, "role"), Some("dialog" | "alertdialog")) || tree.attr(n, "aria-modal") == Some("true")) {
            return false;
        }
        let shown: Vec<Id> = tree.walk(n).filter(|k| tree.boxed(*k)).collect();
        let message = fold(&shown.iter().map(|k| tree.text(*k)).collect::<Vec<_>>().join(" "));
        if !message.contains("cookie") {
            return false;
        }
        shown.iter().any(|&c| {
            let pressed = matches!(tree.name(c), "a" | "button")
                || tree.attr(c, "role") == Some("button")
                || (tree.name(c) == "input" && matches!(tree.attr(c, "type"), Some("button" | "submit")));
            if !pressed {
                return false;
            }
            let mut label = tree.walk(c).filter(|k| tree.boxed(*k)).map(|k| tree.text(k)).collect::<Vec<_>>().join(" ");
            for part in [tree.at(c, "aria-label"), tree.at(c, "value")] {
                label.push(' ');
                label.push_str(part);
            }
            CHOICE.is(&label) && (fold(&label).contains("cookie") || PRIVACY.is(&message))
        })
    }
    pub fn without_consent(tree: &mut Tree, page: &Page, nodes: &[Id]) -> Page {
        let dialogs: HashSet<Id> = nodes.iter().copied().filter(|n| consent(tree, *n)).collect();
        if dialogs.is_empty() {
            return page.clone();
        }
        page.with_root(without(tree, page.root, &dialogs))
    }
    fn without(tree: &mut Tree, n: Id, dialogs: &HashSet<Id>) -> Id {
        let kids = tree.kids(n).to_vec();
        let kept: Vec<Id> = kids.into_iter().filter(|c| !dialogs.contains(c)).map(|c| without(tree, c, dialogs)).collect();
        tree.with_kids(n, &kept)
    }
    pub fn has_page_body(tree: &Tree, n: Id, in_main: bool) -> bool {
        if matches!(tree.name(n), "header" | "nav" | "footer" | "aside") || matches!(tree.attr(n, "role"), Some("banner" | "navigation" | "contentinfo" | "menu")) {
            return false;
        }
        let in_main = in_main || matches!(tree.name(n), "main" | "article" | "td" | "th") || tree.attr(n, "role") == Some("main");
        let is_heading = |k: Id| matches!(tree.name(k), "h1" | "h2" | "h3" | "h4" | "h5" | "h6");
        if tree.name(n) == "a" {
            return in_main && tree.kids(n).iter().any(|c| is_heading(*c) && !strip(&readable_text(tree, *c)).is_empty());
        }
        if !in_main && is_heading(n) {
            return false;
        }
        if matches!(tree.name(n), "main" | "article") && LOADING.whole(strip(&readable_text(tree, n))).is_some() {
            return false;
        }
        (tree.text(n).chars().any(alnum) && LOADING.whole(strip(tree.text(n))).is_none())
            || tree.kids(n).iter().any(|c| has_page_body(tree, *c, in_main))
    }
}

/// `engine.detect.form_checks`
pub mod detect_form_checks {
    use crate::data::detect_form_checks::SUBMIT_LABELS;
    use crate::fail::R;
    use crate::page::Page;
    use crate::parcels::shop::normalize_origin;
    use crate::patterns::detect_form_checks::{CHECK_PATH, PRESS, ROBOT_QUESTION, SIGN_IN};
    use crate::py::{chars, fold, lower, squash, strip, units};
    use crate::tree::{Id, Tree};
    use crate::url::{urljoin, urlsplit};

    fn hidden(tree: &Tree, n: Id) -> bool {
        ["hidden", "inert", "disabled"].iter().any(|a| tree.has(n, a))
            || lower(tree.at(n, "aria-hidden")) == "true"
            || tree.style(n, "display") == Some("none")
            || matches!(tree.style(n, "visibility"), Some("hidden" | "collapse"))
            || tree.style(n, "opacity") == Some("0")
    }
    fn elements(tree: &Tree, root: Id, visible: bool) -> impl Iterator<Item = Id> + '_ {
        let mut pending = vec![root];
        std::iter::from_fn(move || {
            while let Some(n) = pending.pop() {
                let apart = tree.frame_url(n).is_some_and(|u| !u.is_empty()) || tree.shadow(n) || matches!(tree.name(n), "iframe" | "template");
                if apart || (visible && hidden(tree, n)) {
                    continue;
                }
                pending.extend(tree.kids(n).iter().rev());
                return Some(n);
            }
            None
        })
    }
    fn sized(tree: &Tree, n: Id) -> bool {
        tree.rect(n).is_some_and(|r| r.w.min(r.h) > 0.0)
    }
    fn input_type(tree: &Tree, n: Id, otherwise: &str) -> String {
        let default = if tree.name(n) == "button" { "submit" } else { otherwise };
        lower(tree.attr(n, "type").unwrap_or(default)).into_owned()
    }
    fn email_and_submit(tree: &Tree, form: Id) -> bool {
        let (mut email, mut submit) = (false, false);
        for n in elements(tree, form, true) {
            if tree.name(n) == "form" && n != form {
                return false;
            }
            if !matches!(tree.name(n), "input" | "button") || tree.has(n, "form") || !sized(tree, n) {
                continue;
            }
            let kind = input_type(tree, n, "text");
            if tree.name(n) == "input" && kind == "email" && !tree.has(n, "readonly") {
                email = true;
            }
            if kind != "submit" || tree.has(n, "formaction") || tree.has(n, "formmethod") {
                continue;
            }
            let label = if tree.name(n) == "input" {
                tree.at(n, "value").to_string()
            } else {
                elements(tree, n, true).filter(|k| tree.name(*k) == "#text").map(|k| tree.text(k)).collect()
            };
            submit |= SUBMIT_LABELS.contains(&squash(&lower(&label)).as_str());
        }
        email && submit
    }
    pub fn has_email_code_form(tree: &Tree, page: &Page) -> R<bool> {
        if SIGN_IN.whole(strip(&page.title)).is_none() {
            return Ok(false);
        }
        let Some(origin) = normalize_origin(&page.final_url)? else { return Ok(false) };
        let base = elements(tree, page.root, false)
            .filter(|n| tree.name(*n) == "base")
            .find_map(|n| tree.attr(n, "href"))
            .unwrap_or("");
        for form in elements(tree, page.root, true) {
            if tree.name(form) != "form" || lower(tree.at(form, "method")) != "post" {
                continue;
            }
            let action = tree.at(form, "action");
            let target = if action.is_empty() {
                page.final_url.clone()
            } else {
                let Some(from) = urljoin(&page.final_url, base)? else { return Ok(false) };
                let Some(target) = urljoin(&from, action)? else { return Ok(false) };
                target
            };
            let Some(other) = normalize_origin(&target)? else { return Ok(false) };
            if other == origin && email_and_submit(tree, form) {
                return Ok(true);
            }
        }
        Ok(false)
    }
    fn controls(tree: &Tree, root: Id) -> Vec<Id> {
        elements(tree, root, true).filter(|n| matches!(tree.name(*n), "input" | "button" | "select" | "textarea") && sized(tree, *n)).collect()
    }
    fn robot_controls(tree: &Tree, root: Id) -> bool {
        let kinds: Vec<String> = controls(tree, root).into_iter().map(|n| input_type(tree, n, "text")).collect();
        let kinds: Vec<&str> = kinds.iter().map(String::as_str).collect();
        matches!(kinds.as_slice(), ["checkbox"] | ["radio", "radio"] | ["submit", "submit"] | ["button", "button"])
    }
    pub fn visitor_check_prompt(tree: &Tree, page: &Page, visible: &str) -> R<Option<String>> {
        if !matches!(page.status, Some(200 | 403)) || chars(visible) > 2000 {
            return Ok(None);
        }
        let text = squash(visible);
        let robot = ROBOT_QUESTION.whole(&text);
        let instruction = PRESS.search(&text);
        if (robot.is_none() && instruction.is_none()) || units(&text) > 60 {
            return Ok(None);
        }
        let nodes: Vec<Id> = elements(tree, page.root, true).collect();
        if nodes.iter().any(|n| tree.name(*n) == "article") {
            return Ok(None);
        }
        if let Some(robot) = robot {
            return Ok(robot_controls(tree, page.root).then(|| robot.at(1).to_string()));
        }
        let forms: Vec<Id> = nodes.into_iter().filter(|n| tree.name(*n) == "form").collect();
        let [form] = forms.as_slice() else { return Ok(None) };
        let checks = check_submit(tree, *form, &page.title)?;
        Ok(instruction.filter(|_| checks).map(|m| m.all().to_string()))
    }
    fn check_submit(tree: &Tree, form: Id, title: &str) -> R<bool> {
        let held = controls(tree, form);
        let [button] = held.as_slice() else { return Ok(false) };
        if input_type(tree, *button, "") != "submit" {
            return Ok(false);
        }
        let action = tree.attr(*button, "formaction").unwrap_or_else(|| tree.at(form, "action"));
        let Some(parts) = urlsplit(action)? else { return Ok(false) };
        Ok(CHECK_PATH.is(&parts.path) || matches!(fold(title).as_str(), "security check" | "human verification"))
    }
}

/// `engine.detect.subscription`
pub mod detect_subscription {
    use crate::data::detect_constants::TEASER_UNITS;
    use crate::data::detect_subscription::{SKIP_TAGS, TIER};
    use crate::fail::R;
    use crate::joint::article_body::is_article_body;
    use crate::joint::detect_subscription::skipped;
    use crate::joint::json::J;
    use crate::joint::structured_data::{ld_documents, ld_items, schema_types};
    use crate::page::Page;
    use crate::patterns::detect_subscription::{CLIPPED, CUTOFF, GATE, MISSING_PUBLISHED_WORDS_1, OFFER, PREVIEW_NOTICE, RESTRICTION};
    use crate::py::{chars, lower, partition, split, squash, strip};
    use crate::tree::{Id, Tree};
    use crate::url::clean_url;
    use std::collections::HashSet;

    fn page_nodes(tree: &Tree, root: Id) -> impl Iterator<Item = Id> + '_ {
        let mut pending = vec![root];
        std::iter::from_fn(move || {
            while let Some(n) = pending.pop() {
                if tree.frame_url(n).is_some_and(|u| !u.is_empty()) || matches!(tree.name(n), "iframe" | "template" | "noscript") {
                    continue;
                }
                if !matches!(tree.name(n), "style" | "script") {
                    pending.extend(tree.kids(n).iter().rev());
                }
                return Some(n);
            }
            None
        })
    }
    fn paid(value: Option<&J>) -> bool {
        match value {
            Some(J::Bool(b)) => !b,
            Some(J::Str(s)) => lower(s) == "false",
            _ => false,
        }
    }
    fn own_article(item: &J, url: &str) -> R<bool> {
        let kinds = schema_types(item.get("@type").unwrap_or(&J::Null));
        if !kinds.iter().any(|t| t.ends_with("Article") || matches!(*t, "BlogPosting" | "LiveBlogPosting")) {
            return Ok(false);
        }
        for key in ["url", "mainEntityOfPage", "@id"] {
            let mut value = item.get(key);
            if let Some(held) = value.filter(|v| v.is_map()) {
                value = held.get("@id").filter(|v| v.truth()).or_else(|| held.get("url"));
            }
            if let Some(named) = value.and_then(J::str).filter(|s| !s.is_empty()) {
                let base = |u: &str| partition(u, "#").0.trim_end_matches('/').to_string();
                return Ok(clean_url(named, url)?.is_some_and(|target| !target.is_empty() && base(&target) == base(url)));
            }
        }
        Ok(true)
    }
    fn declares_paid(tree: &Tree, page: &Page, clipped: Option<Id>) -> R<bool> {
        let mut selectors: HashSet<String> = HashSet::new();
        if let Some(c) = clipped {
            selectors.extend(split(tree.at(c, "class")).map(|name| format!(".{name}")));
            if let Some(id) = tree.attr(c, "id").filter(|s| !s.is_empty()) {
                selectors.insert(format!("#{id}"));
            }
        }
        for n in page_nodes(tree, page.root) {
            if tree.name(n) == "meta" {
                let name = tree.attr(n, "property").filter(|s| !s.is_empty()).unwrap_or_else(|| tree.at(n, "name"));
                if TIER.contains(&lower(name).as_ref()) && matches!(lower(tree.at(n, "content")).as_ref(), "metered" | "paid" | "premium" | "locked") {
                    return Ok(true);
                }
            }
            if tree.name(n) != "script" || lower(strip(partition(tree.at(n, "type"), ";").0)) != "application/ld+json" {
                continue;
            }
            let script = tree.text_content(n);
            if !script.contains("isAccessibleForFree") {
                continue;
            }
            for data in ld_documents([script.as_str()])? {
                for item in ld_items(&data) {
                    if !own_article(item, &page.final_url)? {
                        continue;
                    }
                    if paid(item.get("isAccessibleForFree")) {
                        return Ok(true);
                    }
                    let held = item.get("hasPart").map_or(&[][..], J::each);
                    let shut = held.iter().any(|part| {
                        part.get("cssSelector").and_then(J::str).is_some_and(|s| selectors.contains(s)) && paid(part.get("isAccessibleForFree"))
                    });
                    if shut {
                        return Ok(true);
                    }
                }
            }
        }
        Ok(false)
    }
    fn walk_surface(tree: &Tree, root: Id) -> impl Iterator<Item = (Id, bool)> + '_ {
        let mut pending = vec![(root, false)];
        std::iter::from_fn(move || {
            while let Some((n, article)) = pending.pop() {
                if skipped(tree, n, |t| SKIP_TAGS.has(t)) {
                    continue;
                }
                let article = article || tree.name(n) == "article" || is_article_body(tree, n);
                pending.extend(tree.kids(n).iter().rev().map(|c| (*c, article)));
                return Some((n, article));
            }
            None
        })
    }
    /// `detect_subscription.surface`
    pub fn surface(t: &Tree, root: Id) -> R<Vec<(Id, bool)>> {
        Ok(walk_surface(t, root).collect())
    }
    fn visible_text(tree: &Tree, n: Id) -> String {
        let held: Vec<&str> = walk_surface(tree, n).filter(|(k, _)| tree.boxed(*k)).map(|(k, _)| tree.text(k)).collect();
        squash(&held.join(" "))
    }
    fn missing_published_words(tree: &Tree, page: &Page, read: i64) -> bool {
        for n in page_nodes(tree, page.root) {
            if tree.name(n) == "body" {
                break;
            }
            if tree.name(n) != "meta" {
                continue;
            }
            let name = tree.attr(n, "property").filter(|s| !s.is_empty()).unwrap_or_else(|| tree.at(n, "name"));
            let count = strip(tree.at(n, "content"));
            if lower(name) == "article:word_count" && MISSING_PUBLISHED_WORDS_1.whole(count).is_some() {
                // The pattern takes every decimal digit, as `int` does.
                let total = count.chars().filter_map(crate::py::digit_value).fold(0i64, |sum, d| sum * 10 + i64::from(d));
                return total - read >= 100 && 3 * read <= 2 * total;
            }
        }
        false
    }
    /// `detect_subscription.subscription_preview`
    pub fn subscription_preview(t: &Tree, page: &Page, read: usize) -> R<bool> {
        let teaser = (read as i64) < TEASER_UNITS;
        let mut clipped = None;
        let mut last_paragraph = String::new();
        let mut ends_at_gate = false;
        let titled_gate = lower(strip(&page.title)) == "subscribe to read";
        for (n, article) in walk_surface(t, page.root) {
            let names = format!("{} {}", t.at(n, "class"), t.at(n, "id"));
            if (article || !last_paragraph.is_empty()) && RESTRICTION.is(&names) {
                let offer = visible_text(t, n);
                if OFFER.is(&offer) || GATE.starts(&offer).is_some() {
                    return Ok(true);
                }
            }
            if !t.boxed(n) {
                continue;
            }
            if t.name(n) == "#text" {
                let text = t.text(n);
                let length = chars(text);
                if length < 220 && PREVIEW_NOTICE.whole(&squash(text)).is_some() {
                    return Ok(true);
                }
                if (article || titled_gate) && length < 160 && GATE.whole(&squash(text)).is_some() {
                    ends_at_gate = true;
                }
                continue;
            }
            if teaser && matches!(t.name(n), "div" | "section" | "aside" | "article" | "body") {
                let held = lower(&names);
                if held.contains("paywall") && !held.contains("comment") {
                    return Ok(true);
                }
            }
            if article && t.name(n) == "p" {
                let paragraph = visible_text(t, n);
                if !paragraph.is_empty() {
                    if chars(&paragraph) < 220 && PREVIEW_NOTICE.whole(&paragraph).is_some() {
                        return Ok(true);
                    }
                    last_paragraph = paragraph;
                    ends_at_gate = false;
                }
            }
            if article && matches!(t.name(n), "article" | "section" | "div" | "p") && CLIPPED.is(&names) {
                clipped = Some(n);
            }
        }
        if ends_at_gate {
            return Ok(true);
        }
        if !(teaser && (clipped.is_some() || CUTOFF.is(&last_paragraph) || missing_published_words(t, page, read as i64))) {
            return Ok(false);
        }
        declares_paid(t, page, clipped)
    }
}
