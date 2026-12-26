//! `engine.detect.verification_widget`.

/// `engine.detect.verification_widget`
pub mod detect_verification_widget {
    use crate::data::detect_verification_widget::{PHRASES, TIMED};
    use crate::fail::R;
    use crate::page::Page;
    use crate::patterns::detect_verification_widget::{COUNTDOWN, FURNITURE_1, LABEL, SCREEN_LINES_1, WIDGET};
    use crate::py::{chars, fold, squash, strip, units};
    use crate::tree::{Id, Tree};
    use std::collections::HashSet;

    fn shown(tree: &Tree, n: Id) -> String {
        let mut held = String::new();
        for c in tree.walk(n) {
            if tree.boxed(c) && !strip(tree.text(c)).is_empty() {
                if !held.is_empty() {
                    held.push(' ');
                }
                held.push_str(tree.text(c));
            }
        }
        squash(&fold(&held))
    }
    fn without_please(text: &str) -> String {
        let bare = LABEL.put(text, "");
        bare.strip_prefix("please ").unwrap_or(&bare).to_string()
    }
    fn label(text: &str) -> String {
        without_please(&squash(&fold(text)))
    }
    fn known(line: &str) -> bool {
        PHRASES.contains(&line)
    }
    fn holds_phrase(text: &str) -> bool {
        PHRASES.iter().any(|p| text.contains(p))
    }
    fn control(tree: &Tree, n: Id) -> bool {
        tree.attr(n, "role") == Some("slider")
            || tree.attr(n, "draggable") == Some("true")
            || (tree.name(n) == "input" && matches!(tree.attr(n, "type"), Some("range" | "checkbox")))
    }
    fn challenge(tree: &Tree, region: Id) -> bool {
        let held: Vec<Id> = tree.walk(region).filter(|n| tree.boxed(*n)).collect();
        let labels: Vec<String> = held.iter().filter(|n| tree.name(**n) == "#text").map(|n| without_please(&shown(tree, *n))).collect();
        let prompt = labels.iter().any(|l| TIMED.contains(&l.as_str()));
        let named = held.iter().any(|n| WIDGET.is(&format!("{} {}", tree.at(*n, "class"), tree.at(*n, "id"))));
        if !(prompt || named) {
            return false;
        }
        let controlled = held.iter().any(|n| control(tree, *n));
        let timer = held.iter().any(|n| tree.attr(*n, "role") == Some("timer") && !shown(tree, *n).is_empty())
            || labels.iter().any(|l| chars(l) <= 40 && COUNTDOWN.is(l));
        (prompt && (controlled || timer)) || (named && controlled && timer)
    }
    fn body_blocks(tree: &Tree, n: Id, out: &mut Vec<Id>) {
        if matches!(tree.name(n), "nav" | "footer" | "header" | "aside" | "a") || matches!(tree.attr(n, "role"), Some("banner" | "contentinfo" | "navigation" | "menu")) {
            return;
        }
        if tree.boxed(n) && matches!(tree.name(n), "p" | "blockquote" | "pre" | "h1" | "h2") {
            out.push(n);
        }
        for c in tree.kids(n) {
            body_blocks(tree, *c, out);
        }
    }
    fn has_prose(tree: &Tree, root: Id, region: Id) -> bool {
        let written = screen_lines(tree, root, Some(region)).iter().any(|line| {
            let bare = label(line);
            !known(&bare) && !bare.is_empty() && !furniture(line)
        });
        if written {
            return true;
        }
        let inside: HashSet<Id> = tree.walk(region).collect();
        let known_prompt = holds_phrase(&shown(tree, region));
        let mut blocks = vec![];
        body_blocks(tree, root, &mut blocks);
        for block in blocks {
            let text = shown(tree, block);
            if text.is_empty() || holds_phrase(&text) || COUNTDOWN.is(&text) {
                continue;
            }
            if matches!(tree.name(block), "h1" | "h2") {
                if known_prompt || !inside.contains(&block) {
                    return true;
                }
                continue;
            }
            let needed = if inside.contains(&block) { 24 } else { 6 };
            if !tree.walk(block).any(|n| tree.name(n) == "a") && units(&text) >= needed {
                return true;
            }
        }
        false
    }
    /// `detect_verification_widget.timed_check`
    pub fn timed_check(t: &Tree, page: &Page, visible: &str) -> R<bool> {
        let text = squash(&fold(visible));
        if !holds_phrase(&text) && !t.walk(page.root).any(|n| t.boxed(n) && (t.attr(n, "role") == Some("timer") || COUNTDOWN.is(t.text(n)))) {
            return Ok(false);
        }
        let nodes: Vec<Id> = t.walk(page.root).filter(|n| t.boxed(*n)).collect();
        for region in nodes.into_iter().rev() {
            if !matches!(t.name(region), "form" | "section" | "div" | "article" | "main" | "aside" | "body") || !challenge(t, region) {
                continue;
            }
            if t.walk(region).any(|n| t.boxed(n) && control(t, n)) && holds_phrase(&text) {
                return verification_notice(t, page, visible);
            }
            return Ok(!has_prose(t, page.root, region));
        }
        Ok(false)
    }
    pub fn screen_lines(tree: &Tree, root: Id, skip: Option<Id>) -> Vec<String> {
        let (mut parts, mut out) = (vec![], vec![]);
        visit(tree, root, skip, &mut parts, &mut out);
        if !parts.is_empty() {
            out.push(parts.join(" "));
        }
        out
    }
    fn end_line(parts: &mut Vec<&str>, out: &mut Vec<String>) {
        if !parts.is_empty() {
            out.push(parts.join(" "));
            parts.clear();
        }
    }
    fn visit<'t>(tree: &'t Tree, n: Id, skip: Option<Id>, parts: &mut Vec<&'t str>, out: &mut Vec<String>) {
        if Some(n) == skip || matches!(tree.name(n), "head" | "script" | "style" | "template" | "nav" | "footer" | "#comment") {
            return;
        }
        match tree.attr(n, "role") {
            Some("slider") => return,
            Some("timer") if SCREEN_LINES_1.whole(&shown(tree, n)).is_some() => return,
            _ => {}
        }
        let boundary = matches!(
            tree.name(n),
            "p" | "div" | "section" | "article" | "main" | "aside" | "header" | "li" | "td" | "th" | "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "br" | "a" | "button" | "label"
        ) || (tree.name(n) == "#text" && known(&label(tree.text(n))));
        if boundary {
            end_line(parts, out);
        }
        let text = strip(tree.text(n));
        if tree.boxed(n) && !text.is_empty() {
            parts.push(text);
        }
        for c in tree.kids(n) {
            visit(tree, *c, skip, parts, out);
        }
        if boundary {
            end_line(parts, out);
        }
    }
    fn furniture(line: &str) -> bool {
        matches!(label(line).as_str(), "feedback" | "click to feedback") || FURNITURE_1.whole(line).is_some()
    }
    /// `detect_verification_widget.verification_notice`
    pub fn verification_notice(t: &Tree, page: &Page, visible: &str) -> R<bool> {
        let mut prompted = known(&label(&page.title));
        let text = squash(&fold(visible));
        if !prompted && !holds_phrase(&text) {
            return Ok(false);
        }
        for line in screen_lines(t, page.root, None) {
            let bare = label(&line);
            if known(&bare) {
                prompted = true;
            } else if !bare.is_empty() && !furniture(&line) && COUNTDOWN.whole(&bare).is_none() {
                return Ok(false);
            }
        }
        Ok(prompted)
    }
}
