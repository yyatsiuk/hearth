//! `engine.extract.product.options`
use crate::data::product_options::{
    COMPLEX, FULLWIDTH_COLON, GROUP_ROLES, HEADINGS, IGNORED_SIBLINGS, LABEL_TAGS, MAX_LABEL_CHARS, MAX_LABEL_WORDS,
    MAX_OPTION_CHARS, MAX_OPTION_WORDS, OPTION_ROLES, SKIP_CONTAINERS, SKIP_ROLES, SWATCH_MAX_PX,
};
use crate::joint::page_completeness::visible;
use crate::joint::selection_controls::hidden;
use crate::names::t;
use crate::patterns::product_options::{ACTION_LABEL, PICK_PREFIX};
use crate::py::{alnum, alpha, chars, fold, partition, split, squash, strip, strip_of};
use crate::tree::{Change, Id, Kind, Rect, Tree};
use std::collections::{HashMap, HashSet};

fn role(tree: &Tree, n: Id) -> &str {
    tree.at(n, "role")
}
fn blank(tree: &Tree, n: Id) -> bool {
    tree.tag(n) == t::TEXT && strip(tree.text(n)).is_empty()
}
fn visible_text(tree: &Tree, n: Id) -> String {
    let parts: Vec<&str> = visible(tree, n)
        .into_iter()
        .filter(|k| tree.tag(*k) == t::TEXT)
        .map(|k| strip(tree.text(k)))
        .filter(|s| !s.is_empty())
        .collect();
    parts.join(" ")
}
pub fn plain_text(tree: &Tree, n: Id) -> String {
    if tree.boxed(n) {
        return visible_text(tree, n);
    }
    let mut parts = vec![];
    let mut pending = vec![n];
    while let Some(cur) = pending.pop() {
        if matches!(tree.tag(cur), t::SCRIPT | t::STYLE | t::TEMPLATE | t::NOSCRIPT | t::SVG)
            || tree.name(cur) == "#comment"
            || hidden(tree, cur)
        {
            continue;
        }
        if tree.tag(cur) == t::TEXT && !strip(tree.text(cur)).is_empty() {
            parts.push(strip(tree.text(cur)));
        }
        pending.extend(tree.kids(cur).iter().rev());
    }
    parts.join(" ")
}
pub fn valid_option_name(raw: &str) -> String {
    let joined = squash(raw);
    let name = strip_of(&joined, " \t\r\n\u{b7}|/");
    if name.is_empty()
        || chars(name) as i64 > MAX_OPTION_CHARS
        || split(name).count() as i64 > MAX_OPTION_WORDS
        || !name.chars().any(alnum)
        || name.ends_with(['.', '?', '!'])
        || ACTION_LABEL.whole(name).is_some()
    {
        return String::new();
    }
    name.to_string()
}
pub fn image_name(tree: &Tree, n: Id) -> String {
    let imgs: Vec<Id> = visible(tree, n).into_iter().filter(|k| tree.tag(*k) == t::IMG).collect();
    let [img] = imgs[..] else { return String::new() };
    if tree.rect(img).is_some_and(|r| r.w >= SWATCH_MAX_PX || r.h >= SWATCH_MAX_PX) {
        return String::new();
    }
    let alt = strip(tree.at(img, "alt"));
    if alt.is_empty() { strip(tree.at(img, "title")).to_string() } else { alt.to_string() }
}
pub fn has_link(tree: &Tree, n: Id) -> bool {
    tree.walk(n).any(|c| tree.tag(c) == t::A && !strip(tree.at(c, "href")).is_empty())
}
fn picked_label(tree: &Tree, n: Id) -> String {
    PICK_PREFIX.put(strip(tree.at(n, "aria-label")), "").into_owned()
}
fn option_or_button(role: &str) -> bool {
    OPTION_ROLES.contains(&role) || role == "button"
}
pub fn swatch_raw_name(tree: &Tree, n: Id, role_name: &str) -> String {
    if tree.tag(n) == t::IMG {
        return image_name(tree, n);
    }
    if !matches!(tree.tag(n), t::DIV | t::LI | t::SPAN | t::A | t::LABEL) && !option_or_button(role_name) {
        return String::new();
    }
    if has_link(tree, n) || !plain_text(tree, n).is_empty() {
        return String::new();
    }
    if tree.walk(n).any(|c| {
        c != n && (matches!(tree.tag(c), t::BUTTON | t::INPUT) || tree.attr(c, "role").is_some_and(option_or_button))
    }) {
        return String::new();
    }
    let label = picked_label(tree, n);
    if !label.is_empty() {
        return label;
    }
    let title = strip(tree.at(n, "title"));
    if title.is_empty() { image_name(tree, n) } else { title.to_string() }
}
pub fn option_name(tree: &Tree, n: Id, allow_swatch: bool) -> Option<(String, bool)> {
    if tree.tag(n) == t::TEXT
        || hidden(tree, n)
        || tree.walk(n).any(|c| COMPLEX.has(tree.tag(c)))
        || tree.attr(n, "aria-haspopup").unwrap_or("false") != "false"
        || tree.has(n, "aria-expanded")
        || matches!(&*crate::py::lower(tree.at(n, "type")), "submit" | "reset")
    {
        return None;
    }
    let has_state = ["aria-pressed", "aria-checked", "aria-selected", "aria-current"].iter().any(|k| tree.has(n, k));
    let is_button = tree.tag(n) == t::BUTTON || tree.attr(n, "role") == Some("button");
    let raw = if is_button {
        if has_link(tree, n) {
            return None;
        }
        let mut raw = plain_text(tree, n);
        if raw.is_empty() {
            raw = picked_label(tree, n);
        }
        if raw.is_empty() {
            raw = strip(tree.at(n, "title")).to_string();
        }
        if raw.is_empty() {
            raw = image_name(tree, n);
        }
        raw
    } else if allow_swatch {
        swatch_raw_name(tree, n, role(tree, n))
    } else {
        return None;
    };
    let name = valid_option_name(&raw);
    (!name.is_empty()).then_some((name, is_button || has_state))
}
/// If `n` holds only option controls and swatches, their names.
pub fn group_values(tree: &Tree, n: Id, allow_swatch: bool) -> Option<(Vec<String>, bool)> {
    if hidden(tree, n) || blank(tree, n) {
        return Some((vec![], false));
    }
    if tree.tag(n) == t::TEXT || tree.attr(n, "role").is_some_and(|r| SKIP_ROLES.contains(&r)) {
        return None;
    }
    if let Some((name, control)) = option_name(tree, n, allow_swatch) {
        return Some((vec![name], control));
    }
    let tag = tree.tag(n);
    if SKIP_CONTAINERS.has(tag) || COMPLEX.has(tag) || matches!(tag, t::IMG | t::INPUT | t::TEXTAREA | t::SELECT) {
        return None;
    }
    let mut values = vec![];
    let mut has_control = false;
    for &child in tree.kids(n) {
        if tree.name(child) == "#comment" || blank(tree, child) {
            continue;
        }
        if tree.tag(child) == t::SVG && tree.rect(child).is_none_or(|r| r.w < SWATCH_MAX_PX || r.h < SWATCH_MAX_PX) {
            continue;
        }
        let sub = group_values(tree, child, allow_swatch)?;
        values.extend(sub.0);
        has_control = has_control || sub.1;
    }
    (!values.is_empty()).then_some((values, has_control))
}
pub fn label_text(tree: &Tree, n: Id) -> String {
    if !LABEL_TAGS.has(tree.tag(n)) || hidden(tree, n) {
        return String::new();
    }
    if tree.walk(n).any(|c| COMPLEX.has(tree.tag(c)) || matches!(tree.tag(c), t::A | t::BUTTON | t::INPUT)) {
        return String::new();
    }
    let text = plain_text(tree, n);
    if text.is_empty()
        || chars(&text) as i64 > MAX_LABEL_CHARS
        || split(&text).count() as i64 > MAX_LABEL_WORDS
        || text.ends_with(['.', '?', '!'])
        || !text.chars().any(alpha)
    {
        return String::new();
    }
    text
}
pub fn merged_options(label: &str, values: &[String]) -> (String, Vec<String>) {
    let mut seen: Vec<String> = vec![];
    let mut folded = HashSet::new();
    let mut head = strip(label);
    if head.contains(':') || head.contains(FULLWIDTH_COLON) {
        let sep = if head.contains(':') { ":" } else { FULLWIDTH_COLON };
        let (key, _, selected) = partition(head, sep);
        head = strip(key);
        let sel = strip(selected);
        if !sel.is_empty() {
            let low = fold(sel);
            if !values.iter().any(|v| fold(v) == low) {
                seen.push(sel.to_string());
                folded.insert(low);
            }
        }
    }
    for value in values {
        if folded.insert(fold(value)) {
            seen.push(value.clone());
        }
    }
    (head.to_string(), seen)
}
pub fn format_options(label: &str, values: &[String]) -> String {
    let (head, seen) = merged_options(label, values);
    let shown = seen.join(", ");
    if head.is_empty() { shown } else { format!("{head}: {shown}") }
}
fn boxed(tree: &mut Tree, n: Id, rect: Option<Rect>) -> Id {
    match rect {
        Some(_) => tree.replace(n, Change { rect: Some(rect), ..Change::default() }),
        None => n,
    }
}
fn option_paragraph(tree: &mut Tree, text: &str, rect: Option<Rect>, options: &[Id], include_images: bool) -> Id {
    let text = tree.text_node(Kind::Dom, text, rect);
    let paragraph = tree.element(Kind::Dom, "p", &[text]);
    let paragraph = boxed(tree, paragraph, rect);
    if !include_images {
        return paragraph;
    }
    let images: Vec<Id> = options.iter().flat_map(|o| visible(tree, *o)).filter(|k| tree.tag(*k) == t::IMG).collect();
    if images.is_empty() {
        return paragraph;
    }
    let kids: Vec<Id> = std::iter::once(paragraph).chain(images).collect();
    let div = tree.element(Kind::Dom, "div", &kids);
    boxed(tree, div, rect)
}
/// A labelled `role="radiogroup"` or `<fieldset>` holding only options.
pub fn explicit_option_group(tree: &mut Tree, n: Id, caption: &str, include_images: bool) -> Option<Id> {
    if !(tree.tag(n) == t::FIELDSET || tree.attr(n, "role").is_some_and(|r| GROUP_ROLES.contains(&r))) {
        return None;
    }
    if tree.attr(n, "aria-multiselectable") == Some("true") {
        return None;
    }
    let legend = tree.kids(n).iter().copied().find(|c| tree.tag(*c) == t::LEGEND);
    let mut label = match legend {
        Some(l) => label_text(tree, l),
        None => strip(tree.at(n, "aria-label")).to_string(),
    };
    if label.is_empty() {
        label = caption.to_string();
    }
    if label.is_empty() {
        return None;
    }
    let rest: Vec<Id> = tree.kids(n).iter().copied().filter(|c| Some(*c) != legend).collect();
    let mut values = vec![];
    for &child in &rest {
        if tree.name(child) == "#comment" || blank(tree, child) {
            continue;
        }
        values.extend(group_values(tree, child, true)?.0);
    }
    if merged_options(&label, &values).1.is_empty() {
        return None;
    }
    let text = format_options(&label, &values);
    let rect = tree.rect(n);
    Some(option_paragraph(tree, &text, rect, &rest, include_images))
}
/// A direct run of options, or one option-group container, starting at `idx`.
pub fn match_options(tree: &Tree, significant: &[(usize, Id)], idx: usize) -> Option<(Vec<String>, bool, usize)> {
    let next = significant[idx].1;
    if option_name(tree, next, true).is_some() {
        let mut end = idx;
        let mut values = vec![];
        let mut has_control = false;
        while end < significant.len() {
            let Some((name, control)) = option_name(tree, significant[end].1, true) else { break };
            values.push(name);
            has_control = has_control || control;
            end += 1;
        }
        return Some((values, has_control, end));
    }
    group_values(tree, next, true).map(|g| (g.0, g.1, idx + 1))
}
/// A heading and filter pills followed by the section's body.
pub fn heading_has_body_after(tree: &Tree, significant: &[(usize, Id)], after: usize) -> bool {
    let Some(&(_, next)) = significant.get(after) else { return false };
    if HEADINGS.has(tree.tag(next)) || !label_text(tree, next).is_empty() {
        return false;
    }
    !plain_text(tree, next).is_empty() || matches!(tree.tag(next), t::UL | t::OL | t::TABLE)
}
/// Replace `label + option controls` sibling patterns inside one container.
pub fn labeled_children(tree: &mut Tree, children: &[Id], include_images: bool) -> Option<Vec<Id>> {
    let significant: Vec<(usize, Id)> = children
        .iter()
        .copied()
        .enumerate()
        .filter(|&(_, c)| !IGNORED_SIBLINGS.has(tree.tag(c)) && !blank(tree, c))
        .collect();
    if significant.len() < 2 {
        return None;
    }
    let mut replaced: HashMap<usize, Option<Id>> = HashMap::new();
    let mut idx = 0;
    while idx < significant.len() {
        let (pos, child) = significant[idx];
        let label = label_text(tree, child);
        let matched = if !label.is_empty() && idx + 1 < significant.len() {
            match_options(tree, &significant, idx + 1)
        } else {
            None
        };
        if let Some((values, has_control, end)) = matched {
            let seen = merged_options(&label, &values).1;
            let is_heading = HEADINGS.has(tree.tag(child)) || tree.walk(child).any(|c| HEADINGS.has(tree.tag(c)));
            let bare_colon = label.ends_with(':') || label.ends_with(FULLWIDTH_COLON) || is_heading;
            let selected = seen.len() == 1
                && significant[idx + 1..end].iter().any(|&(_, group)| {
                    tree.walk(group).any(|n| matches!(tree.attr(n, "aria-pressed"), Some("true" | "false")))
                });
            let enough = seen.len() >= 2 || (seen.len() == 1 && has_control && (bare_colon || selected));
            if enough && !(is_heading && heading_has_body_after(tree, &significant, end)) {
                let text = format_options(&label, &values);
                let options: Vec<Id> = significant[idx + 1..end].iter().map(|s| s.1).collect();
                let rect = tree.rect(child).or_else(|| tree.rect(options[0]));
                let made = option_paragraph(tree, &text, rect, &options, include_images);
                replaced.insert(pos, Some(made));
                for part in &significant[idx + 1..end] {
                    replaced.insert(part.0, None);
                }
                idx = end;
                continue;
            }
        }
        idx += 1;
    }
    if replaced.is_empty() {
        return None;
    }
    Some(children.iter().enumerate().filter_map(|(i, c)| replaced.get(&i).copied().unwrap_or(Some(*c))).collect())
}
/// Labelled option-button and swatch groups among the node's direct children.
pub fn with_option_groups(tree: &mut Tree, n: Id, include_images: bool) -> Id {
    if SKIP_CONTAINERS.has(tree.tag(n)) || tree.attr(n, "role").is_some_and(|r| SKIP_ROLES.contains(&r)) {
        return n;
    }
    if tree.tag(n) == t::FORM && tree.walk(n).any(|c| tree.tag(c) == t::TEXTAREA) {
        return n;
    }
    let children = tree.kids(n).to_vec();
    match labeled_children(tree, &children, include_images) {
        Some(updated) => tree.replace(n, Change { kids: Some(updated), ..Change::default() }),
        None => n,
    }
}
