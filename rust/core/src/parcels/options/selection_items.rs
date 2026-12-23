//! `engine.extract.selection.items`
use super::selection_controls::{Named, Position};
use crate::data::selection_items::{CONTAINERS, LINKS, REFERENCES};
use crate::joint::drawn_tables::is_row;
use crate::joint::selection_controls::{role, visible};
use crate::names::t;
use crate::py::{split, strip};
use crate::tree::{Id, Tree};
use std::collections::{HashMap, HashSet};

pub fn elements(tree: &Tree, n: Id) -> Vec<Id> {
    let element = |c: &Id| !tree.name(*c).starts_with('#') && !tree.name(*c).starts_with("::");
    tree.kids(n).iter().copied().filter(element).collect()
}
pub fn disclosure_button(tree: &Tree, n: Id) -> bool {
    (tree.tag(n) == t::BUTTON || role(tree, n) == "button")
        && tree.attr(n, "aria-expanded") == Some("false")
        && !tree.at(n, "aria-controls").is_empty()
}
/// Accordion rows are widgets; a record card has a different shape.
pub fn disclosure_item(tree: &Tree, n: Id) -> bool {
    let parts = elements(tree, n);
    let [heading, body] = parts[..] else { return false };
    let panel = tree.at(body, "id");
    if panel.is_empty() {
        return false;
    }
    if !(matches!(tree.tag(heading), t::H2 | t::H3 | t::H4 | t::H5 | t::H6) || role(tree, heading) == "heading") {
        return false;
    }
    let held = elements(tree, heading);
    if held.len() != 1 || tree.kids(heading).iter().any(|c| tree.tag(*c) == t::TEXT && !strip(tree.text(*c)).is_empty()) {
        return false;
    }
    disclosure_button(tree, held[0]) && tree.attr(held[0], "aria-controls") == Some(panel)
}
pub fn record_link(tree: &Tree, n: Id) -> &str {
    for link in tree.walk(n) {
        let href = tree.at(link, "href");
        if tree.tag(link) == t::A
            && !href.is_empty()
            && !href.starts_with('#')
            && visible(tree, link)
            && (!tree.at(link, "aria-label").is_empty()
                || !strip(&tree.text_content(link)).is_empty()
                || tree.walk(link).any(|c| tree.tag(c) == t::IMG && !tree.at(c, "alt").is_empty()))
        {
            return href;
        }
    }
    ""
}
pub fn repeated(tree: &Tree, parent: Id) -> HashSet<Id> {
    let mut groups: HashMap<(u16, u16, u16), Vec<Id>> = HashMap::new();
    for &child in tree.kids(parent) {
        if CONTAINERS.has(tree.tag(child)) && visible(tree, child) {
            let leading = elements(tree, child);
            if leading.len() >= 2 {
                groups.entry((tree.tag(child), tree.tag(leading[0]), tree.tag(leading[1]))).or_default().push(child);
            }
        }
    }
    let mut items = HashSet::new();
    for peers in groups.values() {
        if peers.len() < 2 {
            continue;
        }
        let linked: Vec<(Id, &str)> =
            peers.iter().map(|&p| (p, record_link(tree, p))).filter(|l| !l.1.is_empty()).collect();
        if linked.iter().map(|l| l.1).collect::<HashSet<_>>().len() >= 2 {
            items.extend(linked.iter().map(|l| l.0));
        }
    }
    items
}
#[derive(Default)]
pub struct ItemScopes {
    pub addresses: HashMap<Id, Position>,
    pub owners: HashMap<String, Vec<Position>>,
    pub repeated: HashMap<Id, HashSet<Id>>,
    pub rendered_items: HashSet<Id>,
}
impl ItemScopes {
    pub fn record(&mut self, tree: &Tree, position: &Position) {
        let node = position.node;
        if !tree.at(node, "id").is_empty() || tree.tag(node) == t::LABEL {
            self.addresses.insert(node, position.clone());
        }
        for attr in LINKS {
            for target in split(tree.at(node, attr)) {
                self.owners.entry(target.to_string()).or_default().push(position.clone());
            }
        }
    }
    pub fn within(&mut self, tree: &Tree, position: &Position, disclosure: bool) -> bool {
        let mut child = position.node;
        for &parent in position.parents.iter().rev() {
            if self.rendered_items.contains(&child) || is_row(tree, child) {
                return true;
            }
            if (tree.tag(child) == t::LI || role(tree, child) == "listitem") && (!disclosure || !disclosure_item(tree, child))
            {
                return true;
            }
            if CONTAINERS.has(tree.tag(child))
                && self.repeated.entry(parent).or_insert_with(|| repeated(tree, parent)).contains(&child)
            {
                return true;
            }
            child = parent;
        }
        false
    }
    /// A popup can be outside its card in the tree but still name, or be owned by, the card.
    #[allow(clippy::too_many_arguments)]
    pub fn refers_to_item(
        &mut self,
        tree: &Tree,
        position: &Position,
        ids: &Named,
        label: Option<Id>,
        target: &str,
        result_ids: &dyn Fn(&str) -> bool,
        disclosure: bool,
    ) -> bool {
        let node = position.node;
        let mut refs: Vec<&str> = REFERENCES.iter().flat_map(|a| split(tree.at(node, a))).collect();
        refs.push(target);
        let at = |id: Option<Id>| id.and_then(|n| self.addresses.get(&n)).cloned();
        let mut linked: Vec<Position> =
            refs.iter().filter(|r| !r.is_empty()).filter_map(|r| at(ids.get(*r).copied().flatten())).collect();
        linked.extend(at(label));
        for &widget in position.parents.iter().chain([&node]) {
            let identifier = tree.at(widget, "id");
            if !identifier.is_empty()
                && !result_ids(identifier)
                && let Some(owners) = self.owners.get(identifier)
            {
                linked.extend(owners.iter().cloned());
            }
        }
        linked.iter().any(|p| self.within(tree, p, disclosure))
    }
}
