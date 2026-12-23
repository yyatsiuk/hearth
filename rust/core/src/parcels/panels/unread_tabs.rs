//! `engine.extract.unread_tabs`
use super::{Key, Missing, Parents, Targets, target_of};
use crate::data::output_warning_text::INCOMPLETE;
use crate::data::unread_tabs::{LAYOUTS, UNIT_SYSTEMS};
use crate::fail::{Fail, R};
use crate::joint::page_completeness::promises_text;
use crate::joint::selection_controls::{hidden, role, visible};
use crate::joint::snapshot_selection_values::short_text;
use crate::parcels::options::chrome;
use crate::patterns::unread_tabs::PERIOD;
use crate::py::{chars, decimal, every, fold, printable, split, strip, strip_of};
use crate::tree::{Id, Tree};
use crate::url::{clean_url, unquote, urlsplit};
use std::collections::{HashMap, HashSet};

/// Ignore measurement copies and nested widgets.
pub fn members(tree: &Tree, group: Id) -> R<Vec<Id>> {
    let mut tabs = vec![];
    let mut overflow = false;
    let mut pending: Vec<Id> = tree.kids(group).iter().rev().copied().collect();
    while let Some(node) = pending.pop() {
        let popup = tree.attr(node, "aria-haspopup").unwrap_or("false");
        if popup != "false" {
            overflow |= matches!(popup, "menu" | "true") && visible(tree, node);
        } else if role(tree, node) == "tab" {
            tabs.push(node);
        } else if role(tree, node) != "tablist" && !chrome(tree, node)? && !hidden(tree, node) {
            pending.extend(tree.kids(node).iter().rev());
        }
    }
    tabs.retain(|&tab| {
        (visible(tree, tab) && tree.attr(tab, "aria-disabled") != Some("true") && !tree.has(tab, "disabled"))
            || (overflow && tree.boxed(tab) && tree.attr(tab, "aria-hidden") == Some("true") && tree.attr(tab, "aria-disabled") == Some("true"))
    });
    Ok(tabs)
}

/// `_nearby(group, parents)`: the lists it yields, one for each call of `next` until it returns false.
pub fn nearby(tree: &Tree, group: Id, parents: &Parents, mut next: impl FnMut(&[Id]) -> bool) -> R<()> {
    let mut branch = group;
    let mut steps = 0;
    while let Some(&parent) = parents.get(&branch) {
        let kids = tree.kids(parent);
        let Some(i) = kids.iter().position(|c| *c == branch) else {
            return Err(Fail::Python("a tab list that is not among its parent's children"));
        };
        let mut pending: Vec<Id> = kids[i + 1..].iter().rev().copied().collect();
        let mut nodes = vec![];
        while let Some(node) = pending.pop() {
            if role(tree, node) == "tablist" {
                next(&nodes);
                return Ok(());
            }
            if tree.name(node) != "pre" && chrome(tree, node)? {
                continue;
            }
            nodes.push(node);
            pending.extend(tree.kids(node).iter().rev());
        }
        if !nodes.is_empty() && !next(&nodes) {
            return Ok(());
        }
        if matches!(tree.name(parent), "main" | "body" | "article" | "section") || role(tree, parent) == "main" {
            break;
        }
        branch = parent;
        steps += 1;
        if steps > parents.len() {
            return Err(Fail::Python("parents that run in a circle"));
        }
    }
    Ok(())
}

/// `_Body`
pub struct Body {
    pub headings: HashSet<String>,
    pub ambiguous_panels: bool,
}

pub fn body(tree: &Tree, group: Id, parents: &Parents, tabs: &[Id]) -> R<Option<Body>> {
    let bound: HashSet<&str> = tabs.iter().flat_map(|t| split(tree.at(*t, "aria-controls"))).collect();
    let mut found = None;
    nearby(tree, group, parents, |nodes| {
        let shown = nodes.iter().any(|&n| {
            visible(tree, n)
                && (matches!(tree.name(n), "p" | "li" | "pre" | "td" | "dd") || role(tree, n) == "tabpanel")
                && !strip(&tree.text_content(n)).is_empty()
        });
        if !shown {
            return true;
        }
        let unbound: Vec<Id> = nodes
            .iter()
            .copied()
            .filter(|&n| {
                role(tree, n) == "tabpanel" && tree.at(n, "aria-labelledby").is_empty() && tree.attr(n, "id").is_none_or(|i| !bound.contains(i))
            })
            .collect();
        let headings = nodes
            .iter()
            .filter(|n| matches!(tree.name(**n), "h1" | "h2" | "h3" | "h4" | "h5" | "h6"))
            .map(|n| fold(&short_text(&tree.text_content(*n))))
            .collect();
        found = Some(Body { headings, ambiguous_panels: unbound.len() > 1 || unbound.iter().any(|n| !visible(tree, *n)) });
        false
    })?;
    Ok(found)
}

pub fn destination(tree: &Tree, tab: Id, base: &str) -> R<String> {
    let full = |name: &str| tree.attr(tab, name).filter(|v| !v.is_empty());
    let mut raw = full("href").or_else(|| full("data-href")).unwrap_or_else(|| tree.at(tab, "data-url"));
    if raw.is_empty() {
        let mut links = tree.walk(tab).filter(|&n| tree.name(n) == "a" && visible(tree, n) && !tree.at(n, "href").is_empty());
        if let (Some(link), None) = (links.next(), links.next()) {
            raw = tree.at(link, "href");
        }
    }
    Ok(match clean_url(raw, base)? {
        Some(url) if (url.starts_with("https://") || url.starts_with("http://")) && url.chars().all(printable) => url,
        _ => String::new(),
    })
}

pub fn view_switch(tree: &Tree, choices: &[(Id, String)], base: &str) -> R<bool> {
    let labels: Vec<String> = choices.iter().map(|c| fold(&c.1)).collect();
    let within = |set: &[&str]| labels.iter().all(|l| set.contains(&l.as_str()));
    if !(within(LAYOUTS) || within(UNIT_SYSTEMS) || labels.iter().all(|s| PERIOD.whole(s).is_some())) {
        return Ok(false);
    }
    let mut views = HashSet::new();
    for (n, _) in choices {
        views.insert((tree.attr(*n, "aria-controls"), destination(tree, *n, base)?));
    }
    Ok(views.len() == 1)
}

pub fn tab_promises_text(tree: &Tree, tab: Id, label: &str) -> bool {
    if !promises_text(label) {
        return false;
    }
    let digits = |s: &str| !s.is_empty() && every(s, decimal);
    let badges: Vec<&str> = tree.walk(tab).filter(|n| tree.name(*n) == "#text").map(|n| strip(tree.text(n))).filter(|s| digits(s)).collect();
    badges.is_empty() || badges.iter().any(|count| !strip_of(count, "0").is_empty()) || digits(label)
}

pub fn choices(tree: &Tree, group: Id, parents: &Parents) -> R<Vec<(Id, String)>> {
    if tree.attr(group, "aria-multiselectable") == Some("true") {
        return Ok(vec![]);
    }
    let mut parent = parents.get(&group);
    let mut steps = 0;
    while let Some(&p) = parent {
        if hidden(tree, p) {
            return Ok(vec![]);
        }
        parent = parents.get(&p);
        steps += 1;
        if steps > parents.len() {
            return Err(Fail::Python("parents that run in a circle"));
        }
    }
    let tabs = members(tree, group)?;
    let states: Vec<Option<&str>> = tabs.iter().map(|t| tree.attr(*t, "aria-selected")).collect();
    let count = |x: &str| states.iter().filter(|s| **s == Some(x)).count();
    if count("true") != 1 || count("false") == 0 || count("true") + count("false") != states.len() {
        return Ok(vec![]);
    }
    let labels: Vec<String> = tabs
        .iter()
        .map(|&tab| match tree.attr(tab, "aria-label").filter(|v| !v.is_empty()) {
            Some(v) => short_text(v),
            None => short_text(&tree.text_content(tab)),
        })
        .collect();
    if labels.iter().any(String::is_empty)
        || labels.iter().collect::<HashSet<_>>().len() != labels.len()
        || tabs.iter().any(|t| tree.has(*t, "hreflang"))
    {
        return Ok(vec![]);
    }
    Ok(tabs.into_iter().zip(labels).collect())
}

/// The document header bounds its warnings line. Reserve space for labels first.
pub fn warning(entries: &[(String, String)]) -> String {
    let shown = &entries[..entries.len().min(8)];
    let mut names: Vec<String> = shown.iter().map(|(label, _)| format!("\u{201c}{label}\u{201d}")).collect();
    let mut remaining = 1000 - names.iter().map(|n| chars(n) as i64).sum::<i64>();
    let mut omitted = false;
    for (i, (_, address)) in shown.iter().enumerate() {
        if !address.is_empty() {
            let size = chars(address) as i64 + 3;
            if size > remaining {
                omitted = true;
                continue;
            }
            names[i] = format!("{} ({address})", names[i]);
            remaining -= size;
        }
    }
    if entries.len() > shown.len() {
        names.push(format!("and {} more", entries.len() - shown.len()));
    }
    let note = format!("{INCOMPLETE}tab content was not read for {}.", names.join(", "));
    if omitted { note + " Some addresses were omitted for length." } else { note }
}

/// `urldefrag(url)`
pub fn urldefrag(url: &str) -> R<(String, String)> {
    if !url.contains('#') {
        return Ok((url.to_string(), String::new()));
    }
    let Some(mut parts) = urlsplit(url)? else { return Err(Fail::Python("an address urldefrag refuses")) };
    let fragment = std::mem::take(&mut parts.fragment);
    // `urlparse` takes the parameters of the last segment apart; empty ones are not put back.
    if matches!(parts.scheme.as_str(), "" | "http" | "https" | "ftp") {
        let last = parts.path.rfind('/').unwrap_or(0);
        if parts.path[last..].find(';').is_some_and(|i| last + i + 1 == parts.path.len()) {
            parts.path.pop();
        }
    }
    Ok((parts.join(), fragment))
}

/// What `_notice` is given beside the group.
pub struct Around<'a> {
    pub parents: &'a Parents,
    pub targets: &'a Targets,
    pub missing: &'a Missing,
    pub base: &'a str,
    pub page: &'a str,
    pub labelled_by: HashSet<&'a str>,
}

pub fn notice(tree: &Tree, group: Id, around: &Around, missing: &HashMap<&Key, &String>) -> R<Option<(String, Vec<Key>)>> {
    let choices = choices(tree, group, around.parents)?;
    if choices.is_empty() || view_switch(tree, &choices, around.base)? {
        return Ok(None);
    }
    let tabs: Vec<Id> = choices.iter().map(|c| c.0).collect();
    let Some(held) = body(tree, group, around.parents, &tabs)? else { return Ok(None) };
    let Some(&selected) = tabs.iter().find(|t| tree.attr(**t, "aria-selected") == Some("true")) else { return Ok(None) };
    let selected_id = tree.attr(selected, "id");
    let mut entries = vec![];
    let mut covered = vec![];
    let mut new = false;
    for (tab, label) in &choices {
        let tab = *tab;
        if tab == selected || tree.attr(tab, "id").is_some_and(|i| around.labelled_by.contains(i)) || !tab_promises_text(tree, tab, label) {
            continue;
        }
        let ident = tree.at(tab, "aria-controls");
        let mut address = destination(tree, tab, around.base)?;
        let (path, fragment) = urldefrag(&address)?;
        if path == around.page {
            if around.targets.has(&unquote(&fragment)) {
                continue;
            }
            address = String::new();
        }
        if ident.is_empty() && (held.ambiguous_panels || held.headings.contains(&fold(label))) {
            continue;
        }
        let target = target_of(around.targets, ident);
        let key = match target {
            Some((n, _)) => Key::Node(n),
            None => Key::Ident(ident.to_string()),
        };
        let shared = target.is_some_and(|(n, _)| {
            Some(ident) == tree.attr(selected, "aria-controls")
                && selected_id.is_some_and(|s| split(tree.at(n, "aria-labelledby")).eq(std::iter::once(s)))
        });
        if !ident.is_empty() && !missing.contains_key(&key) && !shared {
            continue;
        }
        new |= ident.is_empty() || !address.is_empty() || shared;
        if missing.contains_key(&key) {
            covered.push(key);
        }
        entries.push((label.clone(), address));
    }
    if entries.is_empty() || !new {
        return Ok(None);
    }
    Ok(Some((warning(&entries), covered)))
}

/// Keep the existing warning for bound panels unless the tab notice covers them.
pub fn tab_warnings(
    tree: &Tree,
    groups: &[Id],
    parents: &Parents,
    targets: &Targets,
    missing: &Missing,
    base: &str,
    page: &str,
) -> R<(Vec<String>, Vec<String>)> {
    if groups.is_empty() {
        return Ok((missing.iter().map(|m| m.1.clone()).collect(), vec![]));
    }
    // A reverse binding is valid even when its panel precedes the selector.
    let panels: HashSet<Id> = parents.values().copied().filter(|n| role(tree, *n) == "tabpanel").collect();
    let labelled_by: HashSet<&str> = panels
        .into_iter()
        .filter(|n| !strip(&tree.text_content(*n)).is_empty())
        .flat_map(|n| split(tree.at(n, "aria-labelledby")))
        .collect();
    let cleaned = clean_url(page, "")?.filter(|p| !p.is_empty());
    let page = urldefrag(cleaned.as_deref().unwrap_or(page))?.0;
    let around = Around { parents, targets, missing, base, page: &page, labelled_by };
    let names: HashMap<&Key, &String> = around.missing.iter().map(|(k, v)| (k, v)).collect();
    let mut warnings = vec![];
    let mut covered: HashSet<Key> = HashSet::new();
    for &group in groups {
        if let Some((warning, keys)) = notice(tree, group, &around, &names)? {
            warnings.push(warning);
            covered.extend(keys);
        }
    }
    Ok((missing.iter().filter(|m| !covered.contains(&m.0)).map(|m| m.1.clone()).collect(), warnings))
}
