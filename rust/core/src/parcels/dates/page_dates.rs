//! `engine.extract.page_dates`
use std::collections::HashSet;

use super::article_time::{clock_label, event_clock};
use super::text_dates::{parse_when, plausible};
use crate::data::page_dates::{ARTICLES, MICRODATA_MODIFIED, MICRODATA_PUBLISHED, MODIFIED_META, PAGES, PUBLISHED_META, WANTED_META};
use crate::fail::{Fail, R};
use crate::joint::json::J;
use crate::joint::structured_data::{ld_documents, ld_items, schema_types};
use crate::joint::text_dates::When;
use crate::py;
use crate::tree::{Id, Tree};
use crate::url::urlsplit;
use crate::value::V;
use crate::when::DateTime;

const DAY: i64 = 86_400_000_000;

pub fn call(t: &mut Tree, function: &str, a: &V) -> Option<R<V>> {
    if function != "page_dates" {
        return None;
    }
    let headers: Vec<(&str, &str)> = a.get("headers").pairs();
    let urls: Vec<&str> = a.get("page_urls").strs();
    Some(page_dates(t, a.get("root").node(), &headers, a.get("read_at").into(), &urls).map(V::from))
}

pub struct PageDates {
    pub published: Option<When>,
    pub modified: Option<When>,
    /// The server's Last-Modified, kept apart from the page's own dates.
    pub served: Option<When>,
    pub published_from: String,
    pub modified_from: String,
}
impl From<PageDates> for V {
    fn from(d: PageDates) -> V {
        V::rec(
            "PageDates",
            vec![
                ("published", d.published.into()),
                ("modified", d.modified.into()),
                ("served", d.served.into()),
                ("published_from", d.published_from.into()),
                ("modified_from", d.modified_from.into()),
            ],
        )
    }
}

/// What one pass over the DOM collects for the sources above.
#[derive(Default)]
struct Found {
    ld_json: Vec<String>,
    meta: Vec<(String, String)>,
    microdata: Vec<(String, String)>,
}

fn is_one(types: &[&str], lists: &[&[&str]]) -> bool {
    types.iter().any(|t| lists.iter().any(|l| l.contains(t)))
}

fn page_scope(itemtype: &str) -> bool {
    let names = J::List(py::split(itemtype).map(|s| J::Str(s.into())).collect());
    is_one(&schema_types(&names), &[ARTICLES, PAGES])
}

fn text(tree: &Tree, node: Id) -> String {
    let mut out = String::new();
    let mut pending = vec![node];
    while let Some(item) = pending.pop() {
        out.push_str(tree.text(item));
        pending.extend(tree.kids(item).iter().rev());
    }
    out
}

fn microdate(tree: &Tree, node: Id, parent: Option<Id>, index: usize, scope: Option<bool>) -> Option<(String, String)> {
    let mut prop = tree.at(node, "itemprop");
    let time = tree.name(node) == "time";
    if matches!(prop, "datePublished" | "dateCreated" | "dateModified") && !tree.has(node, "itemscope") {
        if scope == Some(false) {
            return None;
        }
    } else if time && tree.has(node, "pubdate") {
        prop = "pubdate";
    } else {
        return None;
    }
    let value = tree.attr(node, if time { "datetime" } else { "content" }).filter(|v| !v.is_empty())?;
    if time && event_clock(tree, node, parent, &format!("{} {}", clock_label(tree, node, parent, Some(index)), text(tree, node))) {
        return None;
    }
    Some((prop.into(), value.into()))
}

fn collect(tree: &Tree, root: Id) -> Found {
    let mut found = Found::default();
    // The nearest item scope is None outside any item, True for the page itself.
    let mut pending: Vec<(Id, Option<bool>, Option<Id>, usize)> = vec![(root, None, None, 0)];
    while let Some((node, mut scope, parent, index)) = pending.pop() {
        if node != root && tree.frame_url(node).is_some_and(|u| !u.is_empty()) {
            continue; // an embedded document (an ad, a tweet) states its own dates
        }
        if tree.name(node) == "script" {
            if py::lower(py::strip(tree.at(node, "type").split(';').next().unwrap_or(""))) == "application/ld+json" {
                found.ld_json.push(text(tree, node));
            }
            continue;
        }
        if tree.has(node, "itemprop") || tree.has(node, "pubdate") {
            if let Some(field) = microdate(tree, node, parent, index, scope) {
                found.microdata.push(field);
            }
        }
        if tree.name(node) == "meta" {
            // docs.docker.com marks one tag both ways
            let key = ["property", "name", "http-equiv"].iter().map(|k| tree.at(node, k)).find(|v| !v.is_empty()).unwrap_or("");
            let key = py::lower(key);
            if WANTED_META.contains(&key.as_ref()) && !tree.at(node, "content").is_empty() {
                found.meta.push((key.into_owned(), tree.at(node, "content").into()));
            }
        }
        if tree.has(node, "itemscope") {
            scope = Some(page_scope(tree.at(node, "itemtype")));
        }
        pending.extend(tree.kids(node).iter().enumerate().rev().map(|(i, c)| (*c, scope, Some(node), i)));
    }
    found
}

fn same_page(url: &str) -> R<String> {
    let Some(parts) = urlsplit(py::strip(url))? else { return Ok(String::new()) };
    if parts.netloc.is_empty() {
        return Ok(String::new());
    }
    // http and https, a trailing slash and a fragment do not make another page.
    let query = if parts.query.is_empty() { String::new() } else { format!("?{}", parts.query) };
    Ok(format!("{}{}{query}", py::lower(&parts.netloc), parts.path.trim_end_matches('/')))
}

fn identifiers(item: &J) -> R<HashSet<String>> {
    let mut found = HashSet::new();
    for key in ["url", "@id", "mainEntityOfPage"] {
        let mut value = item.get(key);
        if let Some(v) = value.filter(|v| v.is_map()) {
            value = v.get("@id").filter(|x| x.truth()).or_else(|| v.get("url"));
        }
        if let Some(s) = value.and_then(J::str) {
            let same = same_page(s)?;
            if !same.is_empty() {
                found.insert(same);
            }
        }
    }
    Ok(found)
}

/// The first value when every value can mean the same moment, else None.
fn agreed(values: &[When]) -> Option<When> {
    values[1..].iter().all(|v| v.overlaps(&values[0])).then(|| values[0].clone())
}

fn plausible_text(raw: &str, read_at: DateTime) -> R<Option<When>> {
    Ok(parse_when(raw)?.filter(|w| plausible(w, read_at)))
}

fn plausible_json(raw: Option<&J>, read_at: DateTime) -> R<Option<When>> {
    let raw = match raw {
        Some(v) if v.is_map() => v.get("@value"),
        other => other,
    };
    match raw.and_then(J::str) {
        Some(s) => plausible_text(s, read_at),
        None => Ok(None),
    }
}

/// (stated, value): the first group and key that state the field decide it.
fn ld_field(groups: &[Vec<&J>], keys: &[&str], read_at: DateTime) -> R<(bool, Option<When>)> {
    for key in keys {
        for group in groups {
            let mut values = vec![];
            for item in group {
                values.extend(plausible_json(item.get(key), read_at)?);
            }
            if !values.is_empty() {
                return Ok((true, agreed(&values)));
            }
        }
    }
    Ok((false, None))
}

fn types(item: &J) -> Vec<&str> {
    item.get("@type").map_or_else(Vec::new, schema_types)
}

fn from_ld(texts: &[String], page: &HashSet<String>, read_at: DateTime) -> R<(Option<When>, Option<When>)> {
    let documents = ld_documents(texts.iter().map(String::as_str))?;
    let items: Vec<&J> = documents.iter().flat_map(ld_items).filter(|i| is_one(&types(i), &[ARTICLES, PAGES])).collect();
    // An item that names this page is the page's item; others may be related stories.
    let mut pool = vec![];
    for item in &items {
        if !identifiers(item)?.is_disjoint(page) {
            pool.push(*item);
        }
    }
    if pool.is_empty() {
        pool = items;
    }
    let groups: [Vec<&J>; 2] = [
        pool.iter().copied().filter(|i| is_one(&types(i), &[ARTICLES])).collect(),
        pool.iter().copied().filter(|i| !is_one(&types(i), &[ARTICLES])).collect(),
    ];
    let (stated, mut published) = ld_field(&groups, &["datePublished"], read_at)?;
    if !stated {
        published = ld_field(&groups, &["dateCreated"], read_at)?.1;
    }
    Ok((published, ld_field(&groups, &["dateModified"], read_at)?.1))
}

fn from_meta(tags: &[(String, String)], names: &[&str], read_at: DateTime) -> R<(Option<When>, String)> {
    for name in names {
        for (key, value) in tags {
            if key == name {
                if let Some(when) = plausible_text(value, read_at)? {
                    return Ok((Some(when), format!("meta {name}")));
                }
            }
        }
    }
    Ok((None, String::new()))
}

/// The first set of properties the page states decides, as for JSON-LD.
fn from_microdata(values: &[(String, String)], fallbacks: &[&[&str]], read_at: DateTime) -> R<Option<When>> {
    for props in fallbacks {
        let mut found = vec![];
        for (prop, value) in values {
            if props.contains(&prop.as_str()) {
                found.extend(plausible_text(value, read_at)?);
            }
        }
        if !found.is_empty() {
            return Ok(agreed(&found));
        }
    }
    Ok(None)
}

fn last_modified(headers: &[(&str, &str)], read_at: DateTime) -> R<Option<When>> {
    let value = headers.iter().find(|h| h.0 == "last-modified").map_or("", |h| h.1);
    Ok(plausible_text(value, read_at)?.filter(|w| w.latest.instant() <= read_at.instant() - DAY))
}

fn first<const N: usize>(candidates: [(Option<When>, String); N]) -> (Option<When>, String) {
    candidates.into_iter().find(|c| c.0.is_some()).unwrap_or((None, String::new()))
}

/// The page's own publication and last-change dates, from the most trusted source.
pub fn page_dates(tree: &Tree, root: Id, headers: &[(&str, &str)], mut read_at: DateTime, page_urls: &[&str]) -> R<PageDates> {
    if read_at.offset.is_none() {
        read_at.offset = Some(0);
    }
    if read_at.date.year >= 9999 {
        return Err(Fail::Python("a read time at the end of the calendar"));
    }
    let found = collect(tree, root);
    let mut page = HashSet::new();
    for url in page_urls {
        let same = same_page(url)?;
        if !same.is_empty() {
            page.insert(same);
        }
    }
    let (ld_published, ld_modified) = from_ld(&found.ld_json, &page, read_at)?;
    let md = &found.microdata;
    let (published, published_from) = first([
        (ld_published, "json-ld".into()),
        from_meta(&found.meta, PUBLISHED_META, read_at)?,
        (from_microdata(md, MICRODATA_PUBLISHED, read_at)?, "microdata".into()),
    ]);
    let (mut modified, mut modified_from) = first([
        (ld_modified, "json-ld".into()),
        from_meta(&found.meta, MODIFIED_META, read_at)?,
        (from_microdata(md, MICRODATA_MODIFIED, read_at)?, "microdata".into()),
    ]);
    if let (Some(p), Some(m)) = (&published, &modified) {
        if m.latest.instant() < p.earliest.instant() {
            (modified, modified_from) = (None, String::new()); // a change before the publication is an error
        }
    }
    let mut served = if modified.is_some() { None } else { last_modified(headers, read_at)? };
    if let (Some(p), Some(s)) = (&published, &served) {
        if s.latest.instant() < p.earliest.instant() {
            served = None;
        }
    }
    Ok(PageDates { published, modified, served, published_from, modified_from })
}
