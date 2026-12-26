//! The parts of `engine.extract.distiller` that choose what of the page stays.
use super::{edge_tables, fact_boxes, outside_main, split_address};
use crate::data::distiller::{HEADING_TAGS, LANDMARKS, CELL_HEIGHT, NOTICE_MAX, TITLE_BLOCK_MAX};
use crate::data::result_cards::CARD_LIST;
use crate::fail::R;
use crate::joint::article_body::site_names;
use crate::joint::text_leaf::bare_text;
use crate::names::t;
use crate::page::Page;
use crate::patterns::distiller::{CONSENT, CONTAINS, DOCUMENT_RESOURCES_1, HINT, HINTS_1, NON_HEADING_TEXT_1, RESOURCE_NAME_1, RUNS_ON};
use crate::py::{chars, lower, split, strip};
use crate::tree::{Id, Rect, Tree};
use crate::url::clean_url;
use crate::value::V;
use std::collections::HashSet;

fn aside_bounds(tree: &Tree, n: Id) -> Option<Rect> {
    let sized = |n: Id| tree.rect(n).filter(|r| r.w > 0.0 && r.h > 0.0);
    if let Some(r) = sized(n) {
        return Some(r);
    }
    let mut boxes: Vec<Rect> = vec![];
    let mut pending = tree.kids(n).to_vec();
    while let Some(child) = pending.pop() {
        if tree.tag(child) == t::TEXT && strip(tree.text(child)).is_empty() {
            continue;
        }
        match sized(child) {
            Some(r) => boxes.push(r),
            None => pending.extend(tree.kids(child)),
        }
    }
    let first = *boxes.first()?;
    let (mut x, mut y, mut right, mut bottom) = (first.x, first.y, first.x + first.w, first.y + first.h);
    for b in &boxes[1..] {
        x = if b.x < x { b.x } else { x };
        y = if b.y < y { b.y } else { y };
        right = if b.x + b.w > right { b.x + b.w } else { right };
        bottom = if b.y + b.h > bottom { b.y + b.h } else { bottom };
    }
    Some(Rect { x, y, w: right - x, h: bottom - y })
}
fn resource_name(url: &str) -> R<String> {
    let path = split_address(url)?.path;
    let name = path.trim_end_matches('/').rsplit('/').next().unwrap_or("");
    Ok(RESOURCE_NAME_1.put(name, "").into_owned())
}
fn document_resources(tree: &Tree, anchors: &[Id], url: &str) -> R<bool> {
    let anchors: Vec<Id> = anchors.iter().copied().filter(|a| !tree.at(*a, "href").is_empty()).collect();
    let name = resource_name(url)?;
    if name.is_empty() || !(2..=6).contains(&anchors.len()) {
        return Ok(false);
    }
    let mut matching = vec![];
    for anchor in &anchors {
        if let Some(target) = clean_url(tree.at(*anchor, "href"), url)?.filter(|u| !u.is_empty())
            && resource_name(&target)? == name
        {
            matching.push(*anchor);
        }
    }
    if matching.len() < 2 || matching.len() * 2 < anchors.len() {
        return Ok(false);
    }
    for anchor in matching {
        if tree.has(anchor, "download")
            || tree.attr(anchor, "type") == Some("application/pdf")
            || DOCUMENT_RESOURCES_1.is(tree.at(anchor, "class"))
            || lower(&split_address(tree.at(anchor, "href"))?.path).ends_with(".pdf")
        {
            return Ok(true);
        }
    }
    Ok(false)
}
fn hints(named: &str) -> String {
    let kept: Vec<&str> = split(named).filter(|name| CONTAINS.starts(name).is_none()).collect();
    HINTS_1.put(&kept.join(" "), " ").into_owned()
}
fn named_chrome(tree: &Tree, n: Id) -> bool {
    let says = |named: &str| {
        let hints = hints(named);
        let hints = lower(&hints);
        HINT.is(&hints) || CONSENT.is(&hints)
    };
    let named = format!("{} {}", tree.at(n, "class"), tree.at(n, "id"));
    says(&named) && says(&site_names(tree, n, &named))
}
fn holds_main(tree: &Tree, node: Id) -> bool {
    tree.walk(node).any(|n| n != node && (tree.tag(n) == t::MAIN || tree.attr(n, "role") == Some("main")))
}
/// `Around::default()` is Python's `_NOWHERE`.
#[derive(Clone, Copy, Default)]
pub struct Around {
    bottom: f64,
    main: bool,
    heading: bool,
    parent: Option<Id>,
    page: i64,
    screen: (f64, f64),
    board: bool,
}
const COLUMNS: usize = 3;
/// Three or more equal columns that go on past the edge of the screen, one half its height.
fn board(tree: &Tree, node: Id, screen: (f64, f64)) -> bool {
    let boxes: Vec<(Id, Rect)> = tree
        .kids(node)
        .iter()
        .filter(|c| !tree.name(**c).starts_with('#'))
        .filter_map(|c| tree.rect(*c).filter(|b| b.w != 0.0).map(|b| (*c, b)))
        .collect();
    if boxes.len() < COLUMNS || boxes.iter().all(|(_, b)| b.h < screen.1 / 2.0) {
        return false;
    }
    let (tag, first) = (tree.tag(boxes[0].0), boxes[0].1);
    let mut right = first.x;
    for (n, b) in boxes {
        if tree.tag(n) != tag || (b.w - first.w).abs() > 1.0 || b.y != first.y || b.x < right {
            return false;
        }
        right = b.x + b.w;
    }
    right > screen.0
}
impl Around {
    fn inside(self, tree: &Tree, node: Id) -> Around {
        Around {
            bottom: tree.rect(node).map_or(self.bottom, |b| if b.y + b.h > self.bottom { b.y + b.h } else { self.bottom }),
            main: self.main || tree.tag(node) == t::MAIN || tree.attr(node, "role") == Some("main"),
            heading: self.heading || HEADING_TAGS.has(tree.tag(node)),
            parent: Some(node),
            page: self.page,
            screen: self.screen,
            board: self.board || board(tree, node, self.screen),
        }
    }
}
fn under_title(tree: &Tree, node: Id, around: Around) -> bool {
    let Some(parent) = around.parent.filter(|_| around.main && tree.stats(node).anchors == 0) else { return false };
    let pieces: Vec<&str> = tree.walk(node).map(|item| strip(tree.text(item))).filter(|text| !text.is_empty()).collect();
    if pieces.iter().filter(|piece| RUNS_ON.whole(piece).is_some()).count() * 2 <= pieces.len() {
        return false;
    }
    let children = tree.kids(parent);
    let before = &children[..children.iter().position(|child| *child == node).unwrap_or(0)];
    before.iter().map(|child| i64::from(tree.stats(*child).stripped())).sum::<i64>() <= TITLE_BLOCK_MAX
        && before.iter().any(|child| tree.walk(*child).any(|item| tree.tag(item) == t::H1))
}
fn cookie_notice(tree: &Tree, node: Id, shown: i64) -> bool {
    shown <= NOTICE_MAX
        && !tree.walk(node).any(|n| matches!(tree.tag(n), t::H1 | t::MAIN | t::ARTICLE))
        && lower(&tree.text_content(node)).contains("cookie")
}
fn frozen_cell(tree: &Tree, node: Id, around: Around) -> bool {
    let (Some(parent), Some(b)) = (around.parent, tree.rect(node)) else { return false };
    if tree.style(node, "position") != Some("sticky") || !(b.h > 0.0 && b.h <= CELL_HEIGHT as f64) {
        return false;
    }
    let beside = tree.kids(parent).iter().filter(|c| !tree.name(**c).starts_with('#')).filter_map(|c| tree.rect(*c));
    beside.filter(|r| (r.y - b.y).abs() <= 1.0 && (r.h - b.h).abs() <= 1.0).count() >= COLUMNS
}
fn boilerplate(tree: &Tree, node: Id, snapshot: &Page, in_content: bool, flow_rect: Option<Rect>, around: Around) -> R<bool> {
    let role = tree.at(node, "role");
    let tag = tree.tag(node);
    let aside = (tag == t::ASIDE || role == "complementary") && !holds_main(tree, node);
    if aside {
        let outside_flow = match (aside_bounds(tree, node), flow_rect) {
            (Some(b), Some(f)) => b.x >= f.x + f.w || b.x + b.w <= f.x,
            _ => false,
        };
        if !(in_content || under_title(tree, node, around)) || outside_flow || lower(strip(tree.at(node, "aria-label"))) == "advertisement" {
            return Ok(true);
        }
    }
    if matches!(tag, t::NAV | t::FOOTER) || (role != "complementary" && LANDMARKS.contains(&role)) {
        return Ok(true);
    }
    if !aside && !matches!(tag, t::DIV | t::SECTION | t::HEADER | t::UL | t::OL | t::FORM | t::TABLE) {
        return Ok(false);
    }
    let counts = tree.stats(node);
    let shown = counts.stripped();
    if shown == 0 {
        return Ok(false);
    }
    let positioned = matches!(tree.style(node, "position"), Some("fixed" | "sticky"));
    if !positioned && i64::from(shown) * 10 >= around.page * 9 {
        return Ok(false);
    }
    if frozen_cell(tree, node, around) {
        return Ok(false);
    }
    let density = f64::from(counts.anchor_chars) / f64::from(shown);
    let mut score = 0.0;
    if density > 0.6 && counts.anchors > 1 {
        let anchors: Vec<Id> = tree.walk(node).filter(|n| tree.tag(*n) == t::A).collect();
        if !document_resources(tree, &anchors, &snapshot.final_url)? {
            score = 1.5;
        }
    }
    if named_chrome(tree, node) {
        score += 1.5;
    }
    let named = format!("{} {}", tree.at(node, "class"), tree.at(node, "id"));
    if split(&lower(&hints(&named))).any(|w| w == "newsletter") && tree.walk(node).any(|n| tree.tag(n) == t::FIELDSET) {
        score += 1.5;
    }
    if positioned {
        score += 2.0;
    }
    if positioned && shown < 80 && tree.walk(node).any(|n| tree.tag(n) == t::LABEL) {
        score += 1.5;
    }
    if positioned && cookie_notice(tree, node, i64::from(shown)) {
        score += 1.5;
    }
    let mut peripheral = false;
    if let Some(b) = tree.rect(node).filter(|b| (b.w > 0.0 || b.h > 0.0) && !around.heading) {
        let (width, height) = (snapshot.viewport.0 as f64, snapshot.viewport.1 as f64);
        peripheral = b.w < width * 0.25 && !around.board && (b.x < width * 0.15 || b.x > width * 0.75);
        let bottom = (snapshot.scroll.1 as f64).max(around.bottom) - 100.0;
        let mut edge_bar = b.h < height * 0.15 && (b.y < 80.0 || b.y > bottom);
        if tag == t::TABLE && score == 1.5 {
            peripheral = peripheral && edge_tables::text_beside(tree, node, snapshot.root);
            edge_bar = edge_bar && !edge_tables::has_column_headings(tree, node);
        }
        if peripheral || edge_bar {
            score += 1.5;
        }
    }
    if aside {
        return Ok(density > 0.6 || positioned || peripheral);
    }
    Ok(score >= 3.0 && (positioned || !fact_boxes::holds_facts(tree, node)))
}
fn principal_container(tree: &Tree, node: Id) -> Option<Id> {
    let mut candidates = tree.kids(node).iter().filter(|n| matches!(tree.tag(**n), t::ARTICLE | t::DIV | t::SECTION)).peekable();
    candidates.peek()?;
    let total = tree.stats(node).chars;
    candidates.copied().find(|n| total != 0 && f64::from(tree.stats(*n).chars) >= f64::from(total) * 0.55)
}
fn content_flow(tree: &Tree, node: Id, snapshot: &Page) -> bool {
    if tree.tag(node) == t::ARTICLE {
        return true;
    }
    matches!(tree.tag(node), t::DIV | t::SECTION)
        && tree.rect(node).is_some_and(|r| r.w >= snapshot.viewport.0 as f64 * 0.45)
        && tree.kids(node).iter().any(|c| matches!(tree.tag(*c), t::P | t::DL) && tree.stats(*c).chars >= 200)
}
#[derive(Clone, Copy, PartialEq, Default)]
pub enum State {
    #[default]
    Outside,
    Searching,
    Anchored,
}
#[derive(Clone, Copy, Default)]
pub struct Flow {
    pub state: State,
    pub rect: Option<Rect>,
}
impl From<&V> for Flow {
    fn from(v: &V) -> Flow {
        let state = match v.get("state").str() {
            "anchored" => State::Anchored,
            "searching" => State::Searching,
            _ => State::Outside,
        };
        let rect = v.get("rect");
        let side = |k| rect.get(k).float();
        Flow { state, rect: (!rect.is_none()).then(|| Rect { x: side("x"), y: side("y"), w: side("width"), h: side("height") }) }
    }
}
fn reading_flow(tree: &Tree, node: Id, snapshot: &Page, flow: Flow) -> (Flow, Option<Id>) {
    let establishes_prose = content_flow(tree, node, snapshot);
    if flow.state == State::Anchored || establishes_prose {
        let rect = tree.rect(node).filter(|_| establishes_prose).or(flow.rect);
        return (Flow { state: State::Anchored, rect }, None);
    }
    if flow.state == State::Searching || tree.tag(node) == t::MAIN || tree.attr(node, "role") == Some("main") {
        let principal = principal_container(tree, node);
        let state = if principal.is_some() { State::Searching } else { State::Anchored };
        return (Flow { state, rect: tree.rect(node).or(flow.rect) }, principal);
    }
    (flow, None)
}
pub fn prune_chrome(tree: &mut Tree, node: Id, snapshot: &Page, table_aside: Option<Id>, flow: Flow, mut around: Around) -> R<(Option<Id>, usize)> {
    if bare_text(tree, node) || tree.attr(node, CARD_LIST) == Some("true") {
        return Ok((Some(node), 0));
    }
    if around.page == 0 {
        around.page = i64::from(tree.stats(node).stripped());
        around.screen = (snapshot.viewport.0 as f64, snapshot.viewport.1 as f64);
    }
    if Some(node) != table_aside && boilerplate(tree, node, snapshot, flow.state == State::Anchored, flow.rect, around)? {
        return Ok((None, 1));
    }
    let (flow, principal) = reading_flow(tree, node, snapshot, flow);
    let around = around.inside(tree, node);
    let mut children = Vec::with_capacity(tree.kids(node).len());
    let mut removed = 0;
    for i in 0..tree.kids(node).len() {
        let child = tree.kids(node)[i];
        let child_flow = match principal {
            Some(p) if child == p => Flow { state: State::Searching, rect: tree.rect(child).or(flow.rect) },
            Some(_) => Flow::default(),
            None => flow,
        };
        let (kept, count) = prune_chrome(tree, child, snapshot, table_aside, child_flow, around)?;
        removed += count;
        children.extend(kept);
    }
    Ok((Some(tree.with_kids(node, &children)), removed))
}
fn separate(tree: &Tree, nodes: &[Id]) -> usize {
    let inner: HashSet<Id> = nodes.iter().flat_map(|&node| tree.walk(node).filter(move |item| *item != node)).collect();
    nodes.iter().filter(|node| !inner.contains(node)).count()
}
/// The main region and the share of the page's text in it; 0 only for a page without text.
pub fn select_main(tree: &mut Tree, root: Id, url: &str) -> R<(Id, f64)> {
    let total = tree.stats(root).stripped();
    if total == 0 {
        return Ok((root, 0.0));
    }
    let total = f64::from(total);
    let nodes = tree.all(root);
    let shown = |n: &Id| f64::from(tree.stats(*n).stripped());
    let mut candidates: Vec<Id> = nodes.iter().copied().filter(|n| tree.tag(*n) == t::MAIN || tree.attr(*n, "role") == Some("main")).collect();
    let filled: Vec<Id> = candidates.iter().copied().filter(|n| tree.stats(*n).stripped() != 0).collect();
    if separate(tree, &filled) > 1 {
        candidates.clear();
    }
    let declared = !candidates.is_empty();
    let articles: Vec<Id> = nodes.iter().copied().filter(|n| tree.tag(*n) == t::ARTICLE).collect();
    if candidates.is_empty() && articles.len() == 1 {
        candidates = articles;
    }
    if candidates.is_empty() {
        candidates = nodes.iter().copied().filter(|n| matches!(tree.tag(*n), t::DIV | t::SECTION | t::ARTICLE)).collect();
        candidates.retain(|n| shown(n) >= total * 0.9);
    }
    candidates.retain(|n| shown(n) >= total * 0.55);
    let density = |n: Id| f64::from(tree.stats(n).chars) / f64::from(tree.stats(n).nodes);
    let Some(&first) = candidates.first() else { return Ok((root, 0.5)) };
    let best = candidates.iter().fold(first, |best, &n| if density(n) > density(best) { n } else { best });
    let confidence = f64::from(tree.stats(best).stripped()) / total;
    let mut selected = crate::parcels::content::with_adjacent_heading(tree, root, best)?;
    if selected == best && !declared {
        selected = outside_main::with_page_head(tree, root, best, url)?;
    }
    Ok((outside_main::with_outside_prose(tree, root, best, selected), confidence))
}
fn non_heading_text(tree: &Tree, node: Id, out: &mut String) {
    if NON_HEADING_TEXT_1.whole(tree.name(node)).is_some() {
        return;
    }
    out.push_str(tree.text(node));
    for child in tree.kids(node) {
        non_heading_text(tree, *child, out);
    }
}
/// Base address, text and links of a `<details>` already read.
pub type Seen = HashSet<(String, String, Vec<String>)>;
pub fn seen_from(v: &V) -> Seen {
    let text = |v: &V| v.str().to_string();
    v.list().iter().map(|k| (text(&k.list()[0]), text(&k.list()[1]), k.list()[2].list().iter().map(text).collect())).collect()
}
pub fn seen_value(seen: Seen) -> V {
    V::Set(seen.into_iter().map(|(base, text, links)| V::List(vec![base.into(), text.into(), links.into()])).collect())
}
/// `seen` only ever grows, so one set is added to where Python hands a new one back.
pub fn deduplicate_details(tree: &mut Tree, node: Id, base: &str, seen: &mut Seen) -> (Option<Id>, usize) {
    if bare_text(tree, node) {
        return (Some(node), 0);
    }
    let base = tree.frame_url(node).filter(|u| !u.is_empty()).unwrap_or(base).to_string();
    if tree.tag(node) == t::DETAILS {
        let text = tree.text_content(node);
        let links = tree
            .walk(node)
            .filter(|n| tree.has(*n, "href") || tree.has(*n, "src"))
            .map(|n| tree.attr(n, "href").unwrap_or_else(|| tree.at(n, "src")).to_string())
            .collect();
        let empty = chars(&text) == 0;
        let key = (base.clone(), text, links);
        if !empty && seen.contains(&key) {
            return (None, 1);
        }
        seen.insert(key);
    }
    let mut children = Vec::with_capacity(tree.kids(node).len());
    let mut removed = 0;
    for i in 0..tree.kids(node).len() {
        let child = tree.kids(node)[i];
        let (kept, count) = deduplicate_details(tree, child, &base, seen);
        removed += count;
        children.extend(kept);
    }
    let result = tree.with_kids(node, &children);
    if removed != 0 && tree.attr(node, "role") == Some("tabpanel") {
        let mut left = String::new();
        non_heading_text(tree, result, &mut left);
        if strip(&left).is_empty() {
            return (None, removed + 1);
        }
    }
    (Some(result), removed)
}
