//! `engine.extract.place.open_times`
use crate::data::place_open_times::OPEN_TIME;
use crate::joint::page_completeness::visible;
use crate::names::t;
use crate::patterns::place_open_times::{OPEN_TIME_1, START};
use crate::py::{chars, lower, split, strip};
use crate::tree::{Change, Id, Kind, Rect, Tree};

/// `_REST_WORDS`, `_REST_CHARS`
const REST_WORDS: usize = 4;
const REST_CHARS: usize = 40;

fn shown(tree: &Tree, n: Id) -> bool {
    !(tree.has(n, "hidden")
        || tree.style(n, "display") == Some("none")
        || matches!(tree.style(n, "visibility"), Some("hidden" | "collapse"))
        || tree.style(n, "opacity") == Some("0"))
}
fn words(tree: &Tree, n: Id) -> String {
    let found: Vec<&str> = visible(tree, n).into_iter().filter(|i| tree.tag(*i) == t::TEXT).map(|i| strip(tree.text(i))).filter(|s| !s.is_empty()).collect();
    found.join(" ")
}
/// The label of an enabled button that shows an open time, or "".
pub fn open_time(tree: &Tree, n: Id) -> String {
    if tree.tag(n) != t::BUTTON || !tree.rect(n).is_some_and(|r| r.w != 0.0) {
        return String::new();
    }
    if tree.has(n, "disabled") || lower(tree.at(n, "aria-disabled")) == "true" {
        return String::new();
    }
    let label = words(tree, n);
    let Some(start) = START.starts(&label) else { return String::new() };
    let rest = strip(&label[start.end()..]);
    if chars(rest) > REST_CHARS || split(rest).count() > REST_WORDS {
        return String::new();
    }
    OPEN_TIME_1.sub(&label, |m, out| out.push_str(m.at(1))).into_owned()
}
fn has_text(tree: &Tree, n: Id) -> bool {
    tree.walk(n).any(|i| tree.tag(i) == t::TEXT && !strip(tree.text(i)).is_empty())
}
/// Whether an element not read for times holds something to read; None: look inside.
fn sealed(tree: &Tree, n: Id) -> Option<bool> {
    if !shown(tree, n) {
        return Some(has_text(tree, n));
    }
    match tree.tag(n) {
        t::SVG => Some(tree.rect(n).is_some_and(|r| r.w >= 200.0 && r.h >= 100.0)),
        // `_OPAQUE`
        t::A | t::SELECT | t::TEXTAREA | t::INPUT | t::IMG | t::IFRAME | t::VIDEO | t::AUDIO | t::TABLE => Some(tree.boxed(n)),
        _ => None,
    }
}
/// The open times a block shows when it shows nothing else to read.
fn times(tree: &Tree, n: Id) -> Option<Vec<String>> {
    if tree.tag(n) == t::TEXT {
        return strip(tree.text(n)).is_empty().then(Vec::new);
    }
    if tree.tag(n) == t::BUTTON && shown(tree, n) {
        let label = open_time(tree, n);
        if !label.is_empty() {
            return Some(vec![label]);
        }
        return words(tree, n).is_empty().then(Vec::new);
    }
    if let Some(readable) = sealed(tree, n) {
        return (!readable).then(Vec::new);
    }
    let mut found = vec![];
    for &child in tree.kids(n) {
        found.extend(times(tree, child)?);
    }
    Some(found)
}
/// Children that show only open times, when together they show two or more.
pub fn open_time_groups(tree: &Tree, n: Id, in_link: bool) -> Vec<(Id, Vec<String>)> {
    if in_link || matches!(tree.tag(n), t::A | t::BUTTON | t::TABLE | t::THEAD | t::TBODY | t::TFOOT | t::TR) {
        return vec![];
    }
    let mut groups: Vec<(Id, Vec<String>)> = vec![];
    for &child in tree.kids(n) {
        if tree.tag(child) != t::TEXT
            && let Some(found) = times(tree, child)
            && !found.is_empty()
            && !groups.iter().any(|g| g.0 == child)
        {
            groups.push((child, found));
        }
    }
    if groups.iter().map(|g| g.1.len()).sum::<usize>() >= 2 { groups } else { vec![] }
}
/// One list item per open time, placed where its buttons stood.
pub fn time_items(tree: &mut Tree, times: &[String], source: Id) -> Vec<Id> {
    let rect = tree.rect(source);
    times
        .iter()
        .map(|time| {
            let text = tree.text_node(Kind::Dom, time, rect);
            let item = tree.make(Kind::Dom, "li", "", &[(OPEN_TIME, "true")], &[text]);
            tree.replace(item, Change { rect: Some(rect), ..Change::default() })
        })
        .collect()
}
fn union(tree: &Tree, nodes: &[Id]) -> Option<Rect> {
    let boxes: Vec<Rect> = nodes.iter().filter_map(|n| tree.rect(*n)).collect();
    let first = boxes.first()?;
    let (mut x, mut y, mut right, mut bottom) = (first.x, first.y, first.x + first.w, first.y + first.h);
    for b in &boxes[1..] {
        x = if b.x < x { b.x } else { x };
        y = if b.y < y { b.y } else { y };
        right = if b.x + b.w > right { b.x + b.w } else { right };
        bottom = if b.y + b.h > bottom { b.y + b.h } else { bottom };
    }
    Some(Rect { x, y, w: right - x, h: bottom - y })
}
/// Consecutive open times become one list, in page order, where they stood.
pub fn as_lists(tree: &mut Tree, n: Id, children: Vec<Id>) -> Vec<Id> {
    let timed = |tree: &Tree, c: Id| !tree.at(c, OPEN_TIME).is_empty();
    if matches!(tree.tag(n), t::UL | t::OL) || !children.iter().any(|c| timed(tree, *c)) {
        return children;
    }
    let (mut result, mut run) = (vec![], vec![]);
    for child in children {
        if timed(tree, child) {
            run.push(child);
        } else if tree.tag(child) == t::TEXT && strip(tree.text(child)).is_empty() && !run.is_empty() {
            continue;
        } else {
            result.extend(listed(tree, &run));
            run.clear();
            result.push(child);
        }
    }
    result.extend(listed(tree, &run));
    result
}
fn listed(tree: &mut Tree, run: &[Id]) -> Option<Id> {
    if run.is_empty() {
        return None;
    }
    let rect = union(tree, run);
    let list = tree.element(Kind::Dom, "ul", run);
    Some(tree.replace(list, Change { rect: Some(rect), ..Change::default() }))
}
