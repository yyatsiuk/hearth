//! `engine.extract.selection.selected`
use super::selection_controls::{control, positions, read_choice, Choice, Labels, Named, Position};
use super::selection_disclosure::disclosed_choice;
use super::selection_items::{disclosure_button, ItemScopes};
use crate::data::result_cards::{CARD_ITEM, CARD_LIST};
use crate::data::selection_selected::{
    CONTAINERS, DOCUMENT, LOCAL_DEPTH, MAX_CHARS, MAX_CHOICES, MAX_WORDS, PREFIX, REGIONS, WIDGET_ROLES, WIDGET_TAGS,
};
use crate::joint::drawn_tables::{header_row, is_cell, is_table, table_rows};
use crate::joint::selection_controls::{hidden, role, visible};
use crate::names::t;
use crate::page::Page;
use crate::py::{chars, fold, split, strip};
use crate::tree::{Id, Kind, Tree};
use std::collections::{HashMap, HashSet};

#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub enum Key {
    Backend(i64),
    Id(String),
    Leaf(u16, Id),
}
pub fn key(tree: &Tree, n: Id) -> Key {
    if let Some(backend) = tree.backend(n).filter(|b| *b != 0) {
        return Key::Backend(backend);
    }
    let id = tree.at(n, "id");
    if !id.is_empty() {
        return Key::Id(id.to_string());
    }
    // Without backend ids: a rebuilt element keeps the same text leaf.
    let leaf = tree.walk(n).find(|k| tree.tag(*k) == t::TEXT && !strip(tree.text(*k)).is_empty()).unwrap_or(n);
    Key::Leaf(tree.tag(n), leaf)
}
#[derive(Clone, Debug)]
pub struct Anchor {
    pub source: Key,
    pub insert_before: Id,
    pub list_start: bool,
}
impl Anchor {
    fn new(source: Key, insert_before: Id) -> Anchor {
        Anchor { source, insert_before, list_start: false }
    }
}
pub fn anchors(tree: &Tree, root: Id) -> Vec<Anchor> {
    let mut out = vec![];
    for p in positions(tree, root) {
        let n = p.node;
        if !visible(tree, n) && tree.at(n, CARD_LIST).is_empty() {
            continue;
        }
        if let Some(anchor) = data_anchor(tree, &p)
            && !p.parents.iter().any(|a| WIDGET_TAGS.has(tree.tag(*a)) || WIDGET_ROLES.contains(&role(tree, *a)))
        {
            out.push(anchor);
        }
    }
    out
}
pub fn data_anchor(tree: &Tree, position: &Position) -> Option<Anchor> {
    let n = position.node;
    let kids = tree.kids(n);
    if !tree.at(n, CARD_LIST).is_empty() && !kids.is_empty() {
        return Some(Anchor { source: key(tree, kids[0]), insert_before: n, list_start: true });
    }
    if matches!(tree.tag(n), t::UL | t::OL) && kids.iter().filter(|c| tree.attr(**c, CARD_ITEM) == Some("true")).count() >= 2 {
        return Some(Anchor::new(key(tree, n), n));
    }
    if is_table(tree, n) {
        let rows = table_rows(tree, n);
        if rows.len() >= 2 && header_row(tree, rows[0]) {
            return Some(Anchor::new(key(tree, n), n));
        }
    }
    if (tree.tag(n) == t::OUTPUT || tree.attr(n, "itemprop") == Some("price")) && !strip(&tree.text_content(n)).is_empty() {
        let block = position.parents.iter().rev().copied().find(|a| CONTAINERS.has(tree.tag(*a))).unwrap_or(n);
        return Some(Anchor::new(key(tree, n), if tree.tag(n) != t::OUTPUT { block } else { n }));
    }
    None
}
pub fn record(index: &mut Named, key: &str, n: Id) {
    if !key.is_empty() {
        index.entry(key.to_string()).and_modify(|held| *held = None).or_insert(Some(n));
    }
}
/// Ancestors of one section: never another section's controls or the document.
pub fn local_containers(tree: &Tree, position: &Position) -> Vec<Id> {
    let mut out = vec![];
    let near = &position.parents[position.parents.len().saturating_sub(LOCAL_DEPTH as usize)..];
    for &ancestor in near.iter().rev() {
        if DOCUMENT.has(tree.tag(ancestor)) {
            break;
        }
        out.push(ancestor);
        if REGIONS.has(tree.tag(ancestor)) || matches!(role(tree, ancestor), "main" | "region") {
            break;
        }
    }
    out
}
pub type Found = (Anchor, Position);

pub struct ResultIndex {
    pub by_id: HashMap<String, Found>,
    pub by_container: HashMap<Id, Vec<Found>>,
}
impl ResultIndex {
    pub fn build(tree: &Tree, anchors: &[Found], labels: &Labels) -> ResultIndex {
        let mut by_id: HashMap<String, Found> = HashMap::new();
        let mut by_container: HashMap<Id, Vec<Found>> = HashMap::new();
        for found in anchors {
            let at = &found.1;
            for &node in at.parents.iter().chain([&at.node]) {
                let identifier = tree.at(node, "id");
                if !identifier.is_empty() && labels.get(identifier) == Some(node) && visible(tree, node) {
                    by_id.entry(identifier.to_string()).or_insert_with(|| found.clone());
                }
            }
            for node in local_containers(tree, at) {
                by_container.entry(node).or_default().push(found.clone());
            }
        }
        ResultIndex { by_id, by_container }
    }
    pub fn find(&self, tree: &Tree, picked: &Choice, place: &Position, labels: &Labels, height: i64) -> Option<Anchor> {
        if let Some((anchor, at)) = self.by_id.get(&picked.target) {
            if picked.remove.iter().any(|removed| at.parents.contains(removed) || *removed == at.node) {
                return None;
            }
            if let Some(target) = labels.get(&picked.target)
                && role(tree, target) == "tabpanel"
            {
                // A named panel that already shows the choice needs no second label.
                let caption = tree.walk(target).map(|n| strip(tree.text(n))).find(|s| !s.is_empty()).unwrap_or("");
                if fold(caption) == fold(&picked.value) {
                    return None;
                }
            }
            return Some(anchor.clone());
        }
        if picked.needs_target || place.parents.iter().any(|n| is_table(tree, *n) || is_cell(tree, *n)) {
            return None;
        }
        for container in local_containers(tree, place) {
            let Some(results) = self.by_container.get(&container) else { continue };
            let index = results.partition_point(|r| r.1.order <= place.order);
            let Some((anchor, at)) = results.get(index) else { continue };
            if near(tree, place, at, height) {
                return Some(anchor.clone());
            }
        }
        None
    }
    /// A link in the filter column can name the neighbouring results region.
    pub fn for_disclosure(&self, tree: &Tree, place: &Position, height: i64) -> Option<Anchor> {
        let parents: HashMap<Id, Id> = place.parents.windows(2).map(|w| (w[1], w[0])).collect();
        for branch in local_containers(tree, place) {
            let Some(&parent) = parents.get(&branch) else { continue };
            let links: HashSet<&str> = tree
                .kids(branch)
                .iter()
                .filter(|c| tree.tag(**c) == t::A && visible(tree, **c))
                .filter_map(|c| tree.at(*c, "href").strip_prefix('#'))
                .collect();
            let mut matches = vec![];
            for identifier in links {
                let Some((anchor, at)) = self.by_id.get(identifier) else { continue };
                if at.parents.contains(&parent) && !at.parents.contains(&branch) && near(tree, place, at, height) {
                    matches.push(anchor);
                }
            }
            if !matches.is_empty() {
                return if matches.len() == 1 { Some(matches[0].clone()) } else { None };
            }
        }
        None
    }
}
pub fn near(tree: &Tree, source: &Position, target: &Position, height: i64) -> bool {
    let (Some(a), Some(b)) = (tree.rect(source.node), tree.rect(target.node)) else { return false };
    let gap = b.y - a.y;
    -a.h <= gap && gap <= f64::max(400.0, height as f64 * 0.65)
}
pub type Before = HashMap<Id, Vec<String>>;
pub type Omit = HashMap<u16, HashSet<Key>>;

pub fn apply(tree: &mut Tree, root: Id, before: &Before, omit: &Omit) -> Id {
    let mut children = vec![];
    for child in tree.kids(root).to_vec() {
        if omit.get(&tree.tag(child)).is_some_and(|keys| keys.contains(&key(tree, child))) {
            continue;
        }
        if let Some(facts) = before.get(&child).filter(|f| !f.is_empty()) {
            let line = format!("{PREFIX}{}", facts.join(" \u{b7} "));
            let text = tree.text_node(Kind::Dom, &line, None);
            children.push(tree.element(Kind::Dom, "p", &[text]));
        }
        children.push(apply(tree, child, before, omit));
    }
    tree.with_kids(root, &children)
}
/// Choices by the element they go before and their folded label, in the order first seen.
pub type Choices = Vec<((Id, String), Option<Choice>)>;

pub fn resolved_choices(
    tree: &Tree,
    candidates: &[Position],
    labels: &Labels,
    anchors: &[Found],
    items: &mut ItemScopes,
    height: i64,
) -> Choices {
    let results = ResultIndex::build(tree, anchors, labels);
    let mut choices: Choices = vec![];
    let mut held: HashMap<(Id, String), usize> = HashMap::new();
    for candidate in candidates {
        let is_disclosure = disclosure_button(tree, candidate.node);
        if items.within(tree, candidate, is_disclosure) {
            continue;
        }
        let mut reading = read_choice(tree, candidate, labels);
        let mut from_panel = false;
        if reading.is_none()
            && is_disclosure
            && let Some(value) = disclosed_choice(tree, candidate, labels)
        {
            reading = Some((value, candidate.clone()));
            from_panel = true;
        }
        let Some((picked, place)) = reading else { continue };
        if items.within(tree, &place, from_panel)
            || items.refers_to_item(
                tree,
                &place,
                &labels.ids,
                labels.element(tree, place.node, &place.parents),
                &picked.target,
                &|id| results.by_id.contains_key(id),
                from_panel,
            )
        {
            continue;
        }
        let anchor = if from_panel {
            results.for_disclosure(tree, &place, height)
        } else {
            results.find(tree, &picked, &place, labels, height)
        };
        let Some(anchor) = anchor else { continue };
        let key = (anchor.insert_before, fold(&picked.label));
        match held.get(&key) {
            None => {
                held.insert(key.clone(), choices.len());
                choices.push((key, Some(picked)));
            }
            Some(&i) => {
                if choices[i].1.as_ref().is_some_and(|old| old.value != picked.value) {
                    choices[i].1 = None;
                }
            }
        }
    }
    choices
}
pub fn annotate(tree: &mut Tree, root: Id, choices: &Choices) -> Id {
    let mut before: Before = HashMap::new();
    let mut omit: Omit = HashMap::new();
    let (mut count, mut words, mut size) = (0, 0, 0);
    for ((at, _), picked) in choices {
        let Some(picked) = picked else { continue };
        let fact = format!("{}: {}", picked.label, picked.value);
        let line = format!("{}{fact}", if before.contains_key(at) { " \u{b7} " } else { PREFIX });
        let (new_words, new_size) = (words + split(&line).count() as i64, size + chars(&line) as i64);
        if new_words > MAX_WORDS || new_size > MAX_CHARS {
            continue;
        }
        before.entry(*at).or_default().push(fact);
        for &node in &picked.remove {
            let found = key(tree, node);
            omit.entry(tree.tag(node)).or_default().insert(found);
        }
        (words, size) = (new_words, new_size);
        count += 1;
        if count == MAX_CHOICES {
            break;
        }
    }
    if before.is_empty() {
        return root;
    }
    // A densest-block reading can choose the data's block as its root.
    let container = if before.contains_key(&root) { tree.element(Kind::Dom, "div", &[root]) } else { root };
    apply(tree, container, &before, &omit)
}
/// Whether any element could name a choice.
pub fn has_control(tree: &Tree, root: Id) -> bool {
    tree.walk(root).any(|n| tree.tag(n) != t::TEXT && (control(tree, n) || disclosure_button(tree, n)))
}
pub fn with_selected_state(tree: &mut Tree, snapshot: &Page, retained: Id) -> Id {
    if !has_control(tree, snapshot.root) {
        return retained;
    }
    let destinations: HashMap<Key, Anchor> =
        anchors(tree, retained).into_iter().map(|a| (a.source.clone(), a)).collect();
    if destinations.is_empty() {
        return retained;
    }
    let mut candidates = vec![];
    let mut found: Vec<Found> = vec![];
    let (mut ids, mut targets) = (Named::new(), Named::new());
    let mut items = ItemScopes::default();
    // Without backend ids, stable text leaves are looked for only on tags that could be an anchor.
    // Python takes the first part of every tuple key, so an `("id", ..)` key stands for the tag "id".
    let static_tags: HashSet<&str> = destinations
        .keys()
        .filter_map(|k| match k {
            Key::Backend(_) => None,
            Key::Id(_) => Some("id"),
            Key::Leaf(tag, _) => Some(tree.name_of(*tag)),
        })
        .collect();
    let rendered: HashSet<Key> =
        tree.walk(retained).filter(|n| tree.attr(*n, CARD_ITEM) == Some("true")).map(|n| key(tree, n)).collect();
    for p in positions(tree, snapshot.root) {
        let node = p.node;
        if tree.tag(node) == t::TEXT {
            continue;
        }
        record(&mut ids, tree.at(node, "id"), node);
        if tree.tag(node) == t::LABEL {
            record(&mut targets, tree.at(node, "for"), node);
        }
        items.record(tree, &p);
        if control(tree, node) || disclosure_button(tree, node) {
            candidates.push(p.clone());
        }
        let has_backend = tree.backend(node).is_some_and(|b| b != 0);
        let id = tree.at(node, "id");
        if has_backend || !id.is_empty() || static_tags.contains(tree.name(node)) {
            let key = key(tree, node);
            if rendered.contains(&key) && (has_backend || ids.get(id).copied().flatten() == Some(node)) {
                items.rendered_items.insert(node);
            }
            if let Some(anchor) = destinations.get(&key)
                && visible(tree, node)
                && !p.parents.iter().any(|n| hidden(tree, *n))
            {
                found.push((anchor.clone(), p.clone()));
            }
        }
    }
    let found: Vec<Found> = found
        .into_iter()
        .filter(|(anchor, p)| {
            let id = tree.at(p.node, "id");
            (id.is_empty() || ids.get(id).copied().flatten() == Some(p.node))
                && (anchor.list_start || !items.within(tree, p, false))
        })
        .collect();
    let labels = Labels { ids, targets };
    let choices = resolved_choices(tree, &candidates, &labels, &found, &mut items, snapshot.viewport.1);
    annotate(tree, retained, &choices)
}
