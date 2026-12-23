//! `engine.table.coverage`
use super::{Id, R, Tree, py};
use crate::data::output_warning_text::INCOMPLETE;
use crate::data::table_coverage::{EMPTY_BENCHMARK, MAX_NOTICES, PAGER_HINT, SKIP, SKIP_ROLES};
use crate::joint::drawn_tables::{header_row, indexed_window_row, is_table, own_hidden, table_rows};
use crate::names::t;
use crate::parcels::visible::empty_table;
use crate::patterns::table_coverage::{FETCHED, NEXT, NUMBER_1, RANGE};
use crate::url::{clean_url, unquote};
use std::collections::{HashMap, HashSet};

struct Coverage {
    count: i64,
    label: &'static str,
    total: Option<i64>,
    windowed: bool,
}
/// The last six ancestors of a node, outermost first.
#[derive(Clone, Copy)]
struct Parents {
    held: [Id; 6],
    len: u8,
}
impl Parents {
    fn all(&self) -> &[Id] {
        &self.held[..self.len as usize]
    }
    /// `(*parents[-5:], node)`
    fn below(mut self, n: Id) -> Parents {
        if self.len == 6 {
            self.held.copy_within(1.., 0);
            self.len = 5;
        }
        self.held[self.len as usize] = n;
        self.len += 1;
        self
    }
}
/// `collections`: a dict keyed by node, in the order the walk found them.
#[derive(Default)]
struct Collections {
    held: Vec<(Id, Coverage)>,
    at: HashMap<Id, usize>,
}
impl Collections {
    fn keep(&mut self, n: Id, coverage: Coverage) {
        match self.at.get(&n) {
            Some(&i) => self.held[i].1 = coverage,
            None => {
                self.at.insert(n, self.held.len());
                self.held.push((n, coverage));
            }
        }
    }
}
struct Range {
    node: Id,
    parents: Parents,
    /// Whether `_FETCHED` matched, and not `_RANGE`.
    fetched: bool,
    values: [Option<i64>; 3],
}

fn drawn(tree: &Tree, n: Id) -> bool {
    tree.boxed(n)
        && !tree.styles(n).any(|(k, v)| (k == "visibility" && matches!(v, "hidden" | "collapse")) || (k == "opacity" && v == "0"))
}
/// `_walk`, calling `seen` for each node it yields.
fn walk(tree: &Tree, root: Id, mut seen: impl FnMut(Id, Parents) -> R<()>) -> R<()> {
    let mut pending = vec![(root, Parents { held: [root; 6], len: 0 })];
    while let Some((n, parents)) = pending.pop() {
        if SKIP.has(tree.tag(n)) || tree.attr(n, "role").is_some_and(|r| SKIP_ROLES.contains(&r)) || own_hidden(tree, n) {
            continue;
        }
        if tree.styles(n).any(|(k, v)| (k == "display" && v == "none") || (k == "opacity" && v == "0")) {
            continue;
        }
        seen(n, parents)?;
        let kids = tree.kids(n);
        if !kids.is_empty() {
            let below = parents.below(n);
            pending.extend(kids.iter().rev().map(|c| (*c, below)));
        }
    }
    Ok(())
}
fn number(value: &str) -> Option<i64> {
    // Eleven digits and commas at most: the number fits.
    if NUMBER_1.whole(value).is_none() {
        return None;
    }
    value.replace(',', "").parse().ok()
}
fn table_count(tree: &Tree, n: Id) -> Coverage {
    let rows: Vec<Id> = table_rows(tree, n).into_iter().filter(|r| drawn(tree, *r)).collect();
    let (mut headers, mut count, mut indexed) = (0, 0, 0);
    for &row in &rows {
        if header_row(tree, row) {
            headers += 1;
        } else if tree.stats(row).stripped() > 0 {
            count += 1;
        }
    }
    if tree.tag(n) == t::TABLE {
        indexed = rows.iter().filter(|r| indexed_window_row(tree, **r)).count();
    }
    let total = number(tree.at(n, "aria-rowcount")).filter(|total| *total != 0).map(|total| (total - headers).max(0));
    Coverage { count, label: "rows", total, windowed: indexed >= 2 }
}
fn list_count(tree: &Tree, n: Id) -> Coverage {
    let mut count = 0;
    let mut totals: HashSet<Option<i64>> = HashSet::new();
    for &child in tree.kids(n) {
        if (tree.tag(child) == t::LI || tree.attr(child, "role") == Some("listitem")) && drawn(tree, child) && tree.stats(child).stripped() > 0 {
            count += 1;
            totals.insert(number(tree.at(child, "aria-setsize")));
        }
    }
    let total = if totals.len() == 1 { totals.into_iter().next().flatten() } else { None };
    Coverage { count, label: "items", total, windowed: false }
}
fn in_navigation(tree: &Tree, parents: &Parents) -> bool {
    parents.all().iter().any(|n| tree.tag(*n) == t::NAV || tree.attr(*n, "role") == Some("navigation"))
}
fn is_list(tree: &Tree, n: Id) -> bool {
    matches!(tree.tag(n), t::UL | t::OL) || matches!(tree.attr(n, "role"), Some("list" | "feed"))
}
fn control(tree: &Tree, n: Id) -> bool {
    if (!matches!(tree.tag(n), t::A | t::BUTTON) && !matches!(tree.attr(n, "role"), Some("button" | "link")))
        || tree.has(n, "disabled")
        || tree.attr(n, "aria-disabled") == Some("true")
    {
        return false;
    }
    let given = tree.at(n, "aria-label");
    let squashed;
    let label = if given.is_empty() {
        squashed = py::squash(&tree.text_content(n));
        &squashed
    } else {
        given
    };
    NEXT.whole(label).is_some()
        || py::split(&py::lower(tree.at(n, "rel"))).any(|w| w == "next")
        || (py::lower(label) == "next" && !tree.at(n, "aria-controls").is_empty())
}
fn section_jump(tree: &Tree, n: Id, page_url: &str, anchors: &HashSet<&str>) -> R<bool> {
    let href = tree.at(n, "href");
    if !href.contains('#') || !tree.at(n, "aria-controls").is_empty() {
        return Ok(false);
    }
    let Some(target) = clean_url(href, page_url)? else { return Ok(false) };
    let (address, _, fragment) = py::partition(&target, "#");
    Ok(address == py::partition(page_url, "#").0 && anchors.contains(unquote(fragment).as_str()))
}
fn related(tree: &Tree, n: Id, parents: &Parents, collections: &Collections) -> R<Option<Id>> {
    let names: Vec<&str> = py::split(tree.at(n, "aria-controls")).collect();
    let only = |found: Vec<Id>| (found.len() == 1).then(|| found[0]);
    if !names.is_empty() {
        let named = |key: &Id| tree.attr(*key, "id").is_some_and(|id| names.contains(&id));
        return Ok(only(collections.held.iter().map(|x| x.0).filter(named).collect()));
    }
    let mut branch = n;
    let all = parents.all();
    for &parent in all[all.len().saturating_sub(4)..].iter().rev() {
        if matches!(tree.tag(parent), t::BODY | t::HTML) || tree.name(parent) == "#document" || tree.attr(parent, "role") == Some("navigation") {
            break;
        }
        let mut found = vec![];
        for &sibling in tree.kids(parent) {
            if sibling != branch {
                walk(tree, sibling, |item, _| {
                    if collections.at.contains_key(&item) {
                        found.push(item);
                    }
                    Ok(())
                })?;
            }
        }
        if !found.is_empty() {
            return Ok(only(found));
        }
        branch = parent;
    }
    Ok(None)
}
fn notice(counts: &Coverage, total: Option<i64>, paged: bool) -> String {
    let noun = if counts.count == 1 { counts.label.strip_suffix('s').unwrap_or(counts.label) } else { counts.label };
    let message = match total {
        Some(total) => format!("{} of {} {} captured", py::thousands(counts.count), py::thousands(total), counts.label),
        None => format!("{} {noun} captured; total unknown", py::thousands(counts.count)),
    };
    message + if paged { PAGER_HINT } else { "; open the source and scroll or filter for the rest" }
}
pub fn drawing_warnings(tree: &Tree, root: Id, page_url: &str) -> R<Vec<String>> {
    let page_url = clean_url(page_url, "")?.unwrap_or_else(|| page_url.to_string());
    let mut collections = Collections::default();
    let (mut controls, mut ranges) = (vec![], vec![]);
    let mut anchors: HashSet<&str> = HashSet::new();
    let mut empty = false;
    walk(tree, root, |n, parents| {
        if let Some(anchor) = tree.attr(n, "id").filter(|a| !a.is_empty()) {
            anchors.insert(anchor);
        }
        if tree.tag(n) == t::A {
            if let Some(name) = tree.attr(n, "name").filter(|a| !a.is_empty()) {
                anchors.insert(name);
            }
        }
        if !drawn(tree, n) {
            return Ok(());
        }
        if is_table(tree, n) && !matches!(tree.attr(n, "role"), Some("none" | "presentation")) {
            let coverage = table_count(tree, n);
            if coverage.count == 0 {
                empty |= coverage.total.is_some_and(|total| total != 0) || empty_table(tree, n)?;
            }
            collections.keep(n, coverage);
        } else if is_list(tree, n) && !in_navigation(tree, &parents) {
            let coverage = list_count(tree, n);
            if coverage.count != 0 {
                collections.keep(n, coverage);
            }
        } else if control(tree, n) {
            controls.push((n, parents));
        } else if matches!(tree.tag(n), t::P) || tree.name(n) == "output" || tree.attr(n, "role") == Some("status") {
            let line = py::squash(&tree.text_content(n));
            if let Some(m) = FETCHED.whole(&line) {
                ranges.push(Range { node: n, parents, fetched: true, values: [number(m.at(1)), number(m.at(2)), None] });
            }
        } else if tree.tag(n) == t::TEXT {
            let value = py::strip(tree.text(n));
            // The folded form of a text this long is longer than the sentence looked for.
            if value.len() < 4 * EMPTY_BENCHMARK.len() {
                empty |= py::fold(value).trim_end_matches('.') == EMPTY_BENCHMARK;
            }
            if !value.is_empty() && py::chars(value) < 90 {
                if let Some(m) = RANGE.whole(value) {
                    ranges.push(Range { node: n, parents, fetched: false, values: [number(m.at(1)), number(m.at(2)), number(m.at(3))] });
                }
            }
        }
        Ok(())
    })?;
    let mut paged = HashSet::new();
    for (n, parents) in &controls {
        if !section_jump(tree, *n, &page_url, &anchors)? {
            if let Some(key) = related(tree, *n, parents, &collections)? {
                paged.insert(key);
            }
        }
    }
    let totals = range_totals(tree, &ranges, &collections)?;
    Ok(notices(&collections, &paged, &totals, empty))
}
fn notices(collections: &Collections, paged: &HashSet<Id>, totals: &HashMap<Id, i64>, empty: bool) -> Vec<String> {
    let mut notices: Vec<String> = vec![];
    if empty {
        notices.push(format!("{INCOMPLETE}Table not captured; open the source to inspect the data"));
    }
    for (key, counts) in &collections.held {
        if counts.count == 0 {
            continue;
        }
        let total = counts.total.or_else(|| totals.get(key).copied());
        let short = match total {
            Some(total) => counts.count < total,
            None => paged.contains(key) || counts.windowed,
        };
        if short {
            let notice = notice(counts, total, paged.contains(key) || (totals.contains_key(key) && !counts.windowed));
            if !notices.contains(&notice) {
                notices.push(notice);
            }
        }
    }
    notices.truncate(MAX_NOTICES as usize);
    let last_paged = notices.iter().rposition(|line| line.ends_with(PAGER_HINT));
    for (i, line) in notices.iter_mut().enumerate() {
        if last_paged.is_some_and(|last| i < last) && line.ends_with(PAGER_HINT) {
            line.truncate(line.len() - PAGER_HINT.len());
        }
    }
    notices
}
fn range_totals(tree: &Tree, ranges: &[Range], collections: &Collections) -> R<HashMap<Id, i64>> {
    let mut totals = HashMap::new();
    let some = |v: Option<i64>| v.filter(|v| *v != 0);
    for range in ranges {
        let Some(key) = related(tree, range.node, &range.parents, collections)? else { continue };
        let counts = &collections.held[collections.at[&key]].1;
        let [a, b, c] = range.values;
        if range.fetched {
            if let (Some(received), Some(total)) = (some(a), some(b)) {
                if counts.windowed && counts.count <= received && received <= total {
                    totals.insert(key, total);
                }
            }
            continue;
        }
        if let (Some(first), Some(last), Some(total)) = (some(a), some(b), some(c)) {
            if first <= last && last <= total && last - first + 1 == counts.count {
                totals.insert(key, total);
            }
        }
    }
    Ok(totals)
}
