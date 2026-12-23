//! `engine.extract.visible_dates`
use std::collections::HashSet;
use std::rc::Rc;

use super::article_time::{clock_kind, clock_label, event_clock, inline_label, label_kind, split_clock_text};
use super::temporal::stated_period;
use super::text_dates::{parse_when, plausible};
use crate::data::visible_dates::{HEADINGS, SKIP};
use crate::fail::{Fail, R};
use crate::page::Page;
use crate::patterns::visible_dates::*;
use crate::py;
use crate::tree::{Id, Tree};
use crate::url::urlsplit;
use crate::value::V;
use crate::when::{Date, DateTime};

type Found = Vec<(&'static str, String)>;
/// A node with those above it, outermost first.
type Placed = (Id, Rc<Vec<Id>>);

pub fn call(t: &mut Tree, function: &str, a: &V) -> Option<R<V>> {
    if function != "visible_dates" {
        return None;
    }
    let page = Page::from(a.get("snapshot"));
    Some(visible_dates(t, &page).map(|d| V::Map(d.into_iter().map(|(k, v)| (V::Str(k), V::Str(v))).collect())))
}

fn names(tree: &Tree, n: Id) -> String {
    format!("{} {}", tree.at(n, "class"), tree.at(n, "id"))
}

fn skip(tree: &Tree, n: Id) -> bool {
    if tree.frame_url(n).is_some_and(|u| !u.is_empty()) || SKIP.names.contains(&tree.name(n)) {
        return true;
    }
    if tree.styles(n).len() > 0
        && (tree.style(n, "display") == Some("none")
            || tree.style(n, "opacity") == Some("0")
            || matches!(tree.style(n, "visibility"), Some("hidden" | "collapse")))
    {
        return true;
    }
    if tree.attrs(n).len() == 0 {
        return false;
    }
    tree.has(n, "hidden")
        || tree.attr(n, "aria-hidden") == Some("true")
        || matches!(tree.attr(n, "role"), Some("navigation" | "complementary" | "comment"))
        || FOREIGN.is(&names(tree, n))
}

fn elements(tree: &Tree, root: Id) -> Vec<Placed> {
    let mut out: Vec<Placed> = vec![];
    let mut pending: Vec<Placed> = vec![(root, Rc::new(vec![]))];
    while let Some((node, parents)) = pending.pop() {
        if tree.name(node) == "#text" || (!parents.is_empty() && skip(tree, node)) {
            continue;
        }
        if tree.kids(node).iter().any(|c| tree.name(*c) != "#text") {
            let mut path = (*parents).clone();
            path.push(node);
            let path = Rc::new(path);
            pending.extend(tree.kids(node).iter().rev().filter(|c| tree.name(**c) != "#text").map(|c| (*c, path.clone())));
        }
        out.push((node, parents));
    }
    out
}

fn text(tree: &Tree, n: Id) -> String {
    py::squash(&tree.text_content(n))
}

fn shown_parts(tree: &Tree, node: Id, skip_links: bool, out: &mut Vec<String>) {
    if !skip(tree, node) && !(skip_links && tree.name(node) == "a") {
        if tree.boxed(node) {
            let shown = py::squash(tree.text(node));
            if !shown.is_empty() {
                out.push(shown);
            }
        }
        for child in tree.kids(node) {
            shown_parts(tree, *child, skip_links, out);
        }
    }
}

fn shown(tree: &Tree, node: Id) -> Vec<String> {
    let mut out = vec![];
    shown_parts(tree, node, false, &mut out);
    out
}

fn day(text: &str, lang: &str) -> R<String> {
    // A localized numeric clock states the viewer's day, which can precede its UTC date.
    if py::chars(text) > 80 {
        return Ok(String::new());
    }
    let numeric;
    let mut text = text;
    if let Some(num) = DAY_1.whole(text) {
        if py::fold(lang) != "en-us" {
            return Ok(String::new());
        }
        let n = |i: usize| py::int(num.at(i)).unwrap_or(0);
        numeric = format!("{}-{:02}-{:02}", num.at(3), n(1), n(2));
        text = &numeric;
    }
    let text = match WEEKDAY.starts(text) {
        Some(m) => &text[m.end()..],
        None => text,
    };
    Ok(stated_period(text)?.filter(|p| p.label.len() >= 7).map_or_else(String::new, |p| p.label))
}

fn has_time(tree: &Tree, n: Id) -> bool {
    elements(tree, n).iter().any(|(x, _)| tree.name(*x) == "time")
}

fn near_heading(tree: &Tree, heading: Id, parents: &[Id]) -> Vec<(Id, Id)> {
    let mut out = vec![];
    // Cross a wrapper only while its last/first rendered child is still the title.
    for offset in [-1i64, 1] {
        let mut item = heading;
        for &parent in parents.iter().rev() {
            let siblings: Vec<Id> = tree
                .kids(parent)
                .iter()
                .copied()
                .filter(|c| tree.boxed(*c) && (tree.name(*c) != "#text" || !py::strip(tree.text(*c)).is_empty()))
                .collect();
            let Some(index) = siblings.iter().position(|c| *c == item) else { break };
            let adjacent = index as i64 + offset;
            if adjacent >= 0 && (adjacent as usize) < siblings.len() {
                let adjacent = adjacent as usize;
                let mut block = siblings[adjacent];
                let article_header = tree.name(parent) == "header" && parents.iter().any(|a| tree.name(*a) == "article");
                if article_header && offset == 1 {
                    // Inline label fragments can stand between the heading and its clock.
                    for &sibling in &siblings[adjacent..] {
                        if tree.name(sibling) == "time" {
                            if !label_kind(&clock_label(tree, sibling, Some(parent), None)).is_empty() {
                                block = sibling;
                            }
                            break;
                        }
                        if !inline_label(tree, sibling) || has_time(tree, sibling) {
                            break;
                        }
                    }
                }
                if !skip(tree, block) && (BYLINE.is(&names(tree, block)) || tree.name(parent) == "hgroup" || (article_header && has_time(tree, block))) {
                    out.push((block, parent));
                }
                break;
            }
            if matches!(tree.name(parent), "article" | "section" | "main" | "body") {
                break;
            }
            item = parent;
        }
    }
    out
}

fn writer_credit(text: &str) -> bool {
    let name: Vec<&str> = py::split(py::partition(text, ",").0).collect();
    if !(1..=6).contains(&name.len()) {
        return false;
    }
    (py::fold(name[0]) == "by" && name.len() > 1)
        || matches!(py::fold(name[name.len() - 1]).as_str(), "team" | "staff" | "editors")
        || name.iter().all(|w| w.chars().next().is_some_and(py::upper_letter))
}

fn time_field(tree: &Tree, node: Id, parent: Id, lang: &str, out: &mut Found) -> R<()> {
    let text = shown(tree, node).join(" ");
    let (inside, value) = split_clock_text(&text);
    let before = clock_label(tree, node, Some(parent), None);
    let label = if inside.is_empty() { before.as_str() } else { inside };
    let day = clock_day(tree, node, lang, Some(value))?;
    if day.is_empty() {
        return Ok(());
    }
    if event_clock(tree, node, Some(parent), &format!("{before} {text}")) {
        // Markdown loses the event marker. Remember just the conflicting labelled line.
        if !label_kind(label).is_empty() {
            let line: Vec<&str> = [before.as_str(), text.as_str()].into_iter().filter(|s| !s.is_empty()).collect();
            out.push(("event_datelines", line.join(" ")));
        }
    } else {
        match clock_kind(tree, node, parent, label) {
            "" => {}
            kind => out.push((kind, day)),
        }
    }
    Ok(())
}

fn byline(tree: &Tree, block: Id, parent: Id, lang: &str, out: &mut Found) -> R<()> {
    let parts = shown(tree, block);
    if parts.iter().map(|p| py::chars(p)).sum::<usize>() > 300 {
        return Ok(());
    }
    let inside = elements(tree, block);
    // A headline or a nested story starts a new record even inside an apparent byline.
    if inside.iter().any(|(n, _)| HEADINGS.names.contains(&tree.name(*n)) || matches!(tree.name(*n), "article" | "section")) {
        return Ok(());
    }
    for (node, parents) in &inside {
        let node = *node;
        if parents.iter().chain([&node]).any(|n| tree.name(*n) == "a" || tree.has(*n, "itemscope")) {
            continue;
        }
        let mut path = (**parents).clone();
        path.push(node);
        if tree.name(node) == "time" {
            let container = parents.last().copied().unwrap_or(parent);
            time_field(tree, node, container, language(tree, &path, lang), out)?;
            continue;
        }
        let kind = match tree.at(node, "itemprop") {
            "datePublished" => "published",
            "dateModified" => "updated",
            _ => "",
        };
        if !kind.is_empty() && has_time(tree, node) {
            continue; // The enclosed clock's own event markers must be checked first.
        }
        if !kind.is_empty() {
            let day = clock_day(tree, node, language(tree, &path, lang), None)?;
            if !day.is_empty() {
                out.push((kind, day));
            }
        }
    }
    // An unlabelled day belongs to the article only in the writer credit, not in
    // a generic post header that might give the dates of the subject or an event.
    if !BYLINE_1.is(&names(tree, block)) {
        return Ok(());
    }
    if inside.iter().any(|(n, _)| tree.name(*n) == "time" || !tree.at(*n, "itemprop").is_empty() || tree.has(*n, "itemscope")) {
        return Ok(());
    }
    if parts.len() == 2 && writer_credit(&parts[0]) && !inside.iter().any(|(n, _)| tree.name(*n) == "a") {
        let day = day(&parts[1], lang)?;
        if !day.is_empty() {
            out.push(("published", day));
            return Ok(());
        }
    }
    if parts.first().is_some_and(|p| py::fold(p) == "written by") {
        let mut pieces = vec![];
        shown_parts(tree, block, true, &mut pieces);
        for part in &pieces {
            if let Some(m) = CLOCK.whole(part) {
                let day = day(m.at(1), lang)?;
                if !day.is_empty() {
                    out.push(("published", day));
                }
            }
        }
    }
    Ok(())
}

fn clock_day(tree: &Tree, node: Id, lang: &str, text: Option<&str>) -> R<String> {
    let day = match text {
        Some(t) => day(t, lang)?,
        None => day(&shown(tree, node).join(" "), lang)?,
    };
    // Timestamps in UTC and visible local days may straddle midnight. A larger
    // difference is evidence against the numeric interpretation.
    if !day.is_empty() {
        if let Some(stamp) = parse_when(tree.at(node, "datetime"))? {
            if py::chars(&day) == 10 && py::chars(stamp.day()) == 10 {
                let odd = || Fail::Python("a clock whose day is no date");
                let (a, b) = (Date::parse(&day).ok_or_else(odd)?, Date::parse(stamp.day()).ok_or_else(odd)?);
                if (a.ordinal() - b.ordinal()).abs() > 1 {
                    return Ok(String::new());
                }
            }
        }
    }
    Ok(day)
}

fn language<'a>(tree: &'a Tree, parents: &[Id], default: &'a str) -> &'a str {
    parents.iter().rev().find_map(|n| tree.attr(*n, "lang")).unwrap_or(default)
}

fn footer_times(tree: &Tree, block: Id, lang: &str, out: &mut Found) -> R<()> {
    for (node, parents) in elements(tree, block) {
        if !matches!(tree.name(node), "time" | "local-time") || parents.is_empty() || !tree.boxed(node) {
            continue;
        }
        if parents[1..].iter().any(|n| matches!(tree.name(*n), "article" | "section" | "a") || tree.has(*n, "itemscope")) {
            continue;
        }
        let parent = parents[parents.len() - 1];
        let mut before = vec![];
        for &child in tree.kids(parent) {
            if child == node {
                break;
            }
            shown_parts(tree, child, false, &mut before);
        }
        if FOOTER_TIMES_1.whole(&before.join(" ")).is_some() {
            let mut path = (*parents).clone();
            path.push(node);
            let day = clock_day(tree, node, language(tree, &path, lang), None)?;
            if !day.is_empty() {
                out.push(("updated", day));
            }
        }
    }
    Ok(())
}

fn document_fields(tree: &Tree, block: Id, title: &str, out: &mut Found) -> R<()> {
    // Bind the definition list to the identifier in the document title before reading its date.
    for (listing, _) in elements(tree, block) {
        if tree.name(listing) != "dl" {
            continue;
        }
        let terms: Vec<Id> = tree.kids(listing).iter().copied().filter(|c| matches!(tree.name(*c), "dt" | "dd")).collect();
        let fields: Vec<(String, Id)> = terms
            .windows(2)
            .filter(|w| tree.name(w[0]) == "dt" && tree.name(w[1]) == "dd")
            .map(|w| (text(tree, w[0]).trim_end_matches(':').to_string(), w[1]))
            .collect();
        let named = fields.iter().any(|(k, n)| {
            if DOCUMENT_FIELDS_1.whole(k).is_none() {
                return false;
            }
            let v = text(tree, *n);
            DOCUMENT_FIELDS_2.whole(&v).is_some() && py::has_word(title, &py::fold(&format!("{k} {v}")))
        });
        if !named {
            continue;
        }
        for (key, value) in &fields {
            if py::fold(key) != "published" {
                continue;
            }
            for (time, _) in elements(tree, *value) {
                if tree.name(time) == "time" && tree.boxed(time) {
                    let day = day(&shown(tree, time).join(" "), "")?;
                    if !day.is_empty() {
                        out.push(("published", day));
                    }
                }
            }
        }
    }
    Ok(())
}

fn linked_fields(tree: &Tree, panel: Id, entry: Id, title: &str, lang: &str, out: &mut Found) -> R<()> {
    // A record can put its identifier and attribution fields in a compact sidebar.
    // Their labels and values must be siblings of that same identifier.
    let nodes: Vec<Id> = tree
        .kids(panel)
        .iter()
        .copied()
        .filter(|c| tree.boxed(*c) && tree.name(*c) != "br" && (tree.name(*c) != "#text" || !py::strip(tree.text(*c)).is_empty()))
        .collect();
    if !nodes.windows(2).any(|w| w[1] == entry && tree.name(w[0]) == "strong" && LINKED_FIELDS_2.is(&text(tree, w[0]))) {
        return Ok(());
    }
    for pair in nodes.windows(2) {
        let (label, value) = (pair[0], pair[1]);
        if tree.name(label) != "strong" || tree.name(value) != "span" || skip(tree, value) {
            continue;
        }
        let stated = text(tree, label);
        let Some(m) = LINKED_FIELDS_1.whole(&stated) else { continue };
        if let Some(owner) = m.get(1).filter(|o| !o.is_empty()) {
            let owner = py::fold(owner);
            if !title.starts_with(&format!("{owner} ")) && !title.starts_with(&format!("{owner}-")) {
                continue;
            }
        }
        let day = day(&shown(tree, value).join(" "), lang)?;
        if !day.is_empty() {
            out.push((if py::fold(m.at(2)) == "published date" { "published" } else { "updated" }, day));
        }
    }
    Ok(())
}

fn foreign_section(tree: &Tree, parents: &[Id], ancestors: &[Id]) -> bool {
    for &node in parents.iter().rev() {
        if ancestors.contains(&node) {
            return false;
        }
        if matches!(tree.name(node), "article" | "section" | "aside" | "a") || tree.has(node, "itemscope") {
            return true;
        }
        if tree.kids(node).iter().any(|c| HEADINGS.names.contains(&tree.name(*c))) {
            return true;
        }
    }
    true
}

fn titles(tree: &Tree, root: Id, title: &str) -> HashSet<String> {
    let mut titles: HashSet<String> = TITLES_1.split(title).into_iter().flatten().map(String::from).collect();
    titles.insert(title.into());
    if let Some(head) = tree.walk(root).find(|n| tree.name(*n) == "head") {
        let og: HashSet<String> = tree
            .walk(head)
            .filter(|n| tree.name(*n) == "meta" && tree.attr(*n, "property") == Some("og:title"))
            .map(|n| py::fold(py::strip(tree.at(n, "content"))))
            .collect();
        let specific: HashSet<String> = titles.intersection(&og).cloned().collect();
        if !specific.is_empty() {
            titles = specific;
        }
    }
    titles
}

fn matches_heading(tree: &Tree, node: Id, titles: &HashSet<String>, title: &str, url: &str) -> bool {
    let heading = py::fold(&text(tree, node));
    if heading.is_empty()
        || elements(tree, node).iter().any(|(c, _)| {
            tree.name(*c) == "a"
                && tree.attr(*c, "href").filter(|h| !h.is_empty()).is_some_and(|href| {
                    let to = py::partition(href, "#").0;
                    !to.is_empty() && to != py::partition(url, "#").0
                })
        })
    {
        return false;
    }
    let named = py::split(tree.at(node, "class")).any(|c| c == "p-name");
    titles.contains(&heading) || (named && title.starts_with(&format!("{heading} ")))
}

fn record_identifier(page: &Page, title: &str) -> R<String> {
    let Some(parts) = urlsplit(&page.final_url)? else { return Ok(String::new()) };
    let path = parts.path.trim_end_matches('/');
    let last = py::upper(path.rsplit('/').next().unwrap_or(""));
    // Match the entire record key in both the permalink and title; simple numbers
    // and product names are shared across too many unrelated records.
    if RECORD_IDENTIFIER_1.whole(&last).is_some() && py::has_word(title, &py::fold(&last)) {
        return Ok(last);
    }
    Ok(String::new())
}

/// Harvest independently of the chosen Markdown view, keeping only uncontested fields.
pub fn visible_dates(tree: &Tree, page: &Page) -> R<Vec<(String, String)>> {
    let title = py::squash(&py::fold(&page.title));
    let titles = titles(tree, page.root, &title);
    let record = record_identifier(page, &title)?;
    let mut headings: Vec<Placed> = vec![];
    let mut panels: Vec<Placed> = vec![];
    let mut found: Found = vec![];
    let mut lang = String::new();
    for (node, parents) in elements(tree, page.root) {
        if tree.name(node) == "html" {
            lang = tree.at(node, "lang").into();
        }
        if HEADINGS.names.contains(&tree.name(node))
            && tree.boxed(node)
            && !parents.iter().any(|a| tree.name(*a) == "a")
            && matches_heading(tree, node, &titles, &title, &page.final_url)
        {
            headings.push((node, parents.clone()));
        }
        if PAGE_FIELDS.is(&names(tree, node)) {
            panels.push((node, parents.clone()));
        }
        if !record.is_empty() && tree.name(node) == "a" && !parents.is_empty() && text(tree, node) == record {
            let parent = parents[parents.len() - 1];
            linked_fields(tree, parent, node, &title, language(tree, &parents, &lang), &mut found)?;
        }
        if py::split(tree.at(node, "class")).any(|c| c == "document-information") {
            document_fields(tree, node, &title, &mut found)?;
        }
    }
    if headings.len() == 1 {
        let (heading, ancestors) = &headings[0];
        for (neighbor, parent) in near_heading(tree, *heading, ancestors) {
            byline(tree, neighbor, parent, &lang, &mut found)?;
        }
        for (panel, parents) in &panels {
            // A field on another section, card or article belongs to that record.
            let scope = parents.iter().rev().find(|n| matches!(tree.name(**n), "article" | "main" | "section"));
            if scope.is_some_and(|s| ancestors.contains(s)) && !foreign_section(tree, parents, ancestors) {
                footer_times(tree, *panel, language(tree, parents, &lang), &mut found)?;
            }
        }
    }
    let mut result = vec![];
    let captured = DateTime::parse(&page.captured_at);
    for kind in ["published", "updated"] {
        let values: HashSet<&String> = found.iter().filter(|f| f.0 == kind).map(|f| &f.1).collect();
        if values.len() == 1 {
            let day = values.into_iter().next().cloned().unwrap_or_default();
            if let Some(stamp) = parse_when(&day)? {
                if plausible(&stamp, captured.ok_or(Fail::Python("a page without a capture time"))?) {
                    result.push((format!("visible_{kind}"), day));
                }
            }
        }
    }
    let events: Vec<&str> = found.iter().filter(|f| f.0 == "event_datelines").map(|f| f.1.as_str()).collect();
    if !events.is_empty() {
        result.push(("event_datelines".into(), events.join("\n")));
    }
    Ok(result)
}
