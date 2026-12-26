//! `engine.extract.collapsed_panels`
use super::{Bodies, DEEPEST, Dict, Key, Missing, Parents, TOO_DEEP, Targets, captioned, squashed, target_of, with_first};
use super::{disclosures, served_tabs, unread_tabs};
use crate::data::collapsed_panels::{HEADINGS, MEDIA, SKIPPED, SR_ONLY};
use crate::fail::R;
use crate::joint::collapsed_panels::{Panels, chrome};
use crate::joint::selection_controls::visible;
use crate::joint::text_leaf::bare_text;
use crate::names::t;
use crate::patterns::collapsed_panels::{FILE, TAB};
use crate::patterns::content::HIDDEN_STYLE;
use crate::py::{alnum, fold, head, lower, partition, printable, rpartition, space, split, squash, strip};
use crate::tree::{Id, Kind, Tree};
use std::collections::{HashMap, HashSet};

/// What `_clean` takes beside the node.
#[derive(Clone, Copy)]
pub struct Clean<'a> {
    pub root: bool,
    pub heading: Option<Id>,
    pub existing: bool,
    pub caption: &'a str,
    pub include_images: bool,
    pub wrapper: bool,
    pub veiled: bool,
}

pub fn said(tree: &Tree, node: Id) -> Vec<Id> {
    let says = |c: &Id| tree.name(*c) != "#comment" && (tree.tag(*c) != t::TEXT || !strip(tree.text(*c)).is_empty());
    tree.kids(node).iter().copied().filter(says).collect()
}

pub fn clean(tree: &mut Tree, node: Id, how: Clean, depth: usize) -> R<Option<Id>> {
    if depth > DEEPEST {
        return Err(TOO_DEEP);
    }
    let panel = how.root || how.wrapper;
    let veiled = how.veiled || (panel && tree.style(node, "visibility") == Some("hidden"));
    let keep_control = how.existing && matches!(tree.name(node), "form" | "input");
    if !keep_control && (chrome(tree, node) || SKIPPED.has(tree.tag(node))) {
        return Ok(None);
    }
    if !how.root
        && Some(node) != how.heading
        && (tree.has(node, "hidden")
            || tree.has(node, "inert")
            || tree.attr(node, "aria-hidden") == Some("true")
            || tree.style(node, "display") == Some("none")
            || (tree.style(node, "visibility") == Some("hidden") && !veiled)
            || (tree.style(node, "opacity") == Some("0") && !panel)
            || HIDDEN_STYLE.is(tree.at(node, "style")))
    {
        return Ok(None);
    }
    if let Some(options) = crate::parcels::options::explicit_option_group(tree, node, how.caption, how.include_images)? {
        return Ok(Some(options));
    }
    let below = Clean { root: false, caption: "", wrapper: panel && said(tree, node).len() == 1, veiled, ..how };
    let mut children = vec![];
    for child in tree.kids(node).to_vec() {
        if let Some(made) = clean(tree, child, below, depth + 1)? {
            children.push(made);
        }
    }
    for index in 0..children.len() {
        let child = children[index];
        if split(tree.at(child, "class")).any(|c| SR_ONLY.contains(&c)) {
            let label = squashed(tree, child);
            if label.is_empty() {
                continue;
            }
            let rest: Vec<String> = children.iter().filter(|c| **c != child).map(|c| tree.text_content(*c)).collect();
            if squash(&rest.join(" ")).contains(&label) {
                children[index] = tree.element(Kind::Dom, "span", &[]);
            }
        }
    }
    Ok(Some(tree.with_kids(node, &children)))
}

pub fn leading_heading(tree: &Tree, node: Id) -> Option<Id> {
    let first = tree.kids(node).iter().copied().find(|c| !matches!(tree.name(*c), "#text" | "#comment"));
    first.filter(|f| HEADINGS.has(tree.tag(*f)))
}

pub fn tab_group(tree: &mut Tree, node: Id, bodies: &mut Bodies, missing: &mut Missing, scripts: &HashSet<String>) -> R<()> {
    let group: Vec<(Id, Option<Id>)> = tree
        .kids(node)
        .iter()
        .filter(|c| matches!(tree.name(**c), "div" | "section" | "article"))
        .map(|c| (*c, leading_heading(tree, *c)))
        .collect();
    if group.len() < 2 || !group.iter().all(|(c, h)| h.is_some() && TAB.is(tree.at(*c, "class"))) {
        return Ok(());
    }
    let headings: Vec<String> = group.iter().filter_map(|(_, h)| h.map(|h| squashed(tree, h))).collect();
    if headings.iter().any(String::is_empty) || headings.iter().collect::<HashSet<_>>().len() != headings.len() {
        return Ok(());
    }
    let selector = tree.kids(node).iter().copied().find(|s| {
        matches!(tree.name(*s), "ul" | "ol")
            && tree.kids(*s).iter().filter(|li| tree.name(**li) == "li").map(|li| squashed(tree, *li)).eq(headings.iter().cloned())
    });
    if selector.is_none() && !split(&fold(tree.at(node, "class"))).any(|c| scripts.contains(c)) {
        return Ok(());
    }
    for (child, heading) in group {
        let how = Clean { root: true, heading, existing: false, caption: "", include_images: false, wrapper: false, veiled: false };
        let panel = clean(tree, child, how, 0)?;
        if let (Some(panel), Some(heading)) = (panel, heading) {
            if !loaded(tree, panel, Some(heading)) {
                bodies.insert(child, None);
                missing.insert(Key::Node(child), label(tree, Some(heading), None));
            } else {
                bodies.insert(child, Some(panel));
            }
        }
    }
    if let Some(selector) = selector {
        bodies.insert(selector, None);
    }
    Ok(())
}

pub fn toggle(tree: &Tree, node: Id, in_heading: bool) -> bool {
    if tree.at(node, "aria-controls").is_empty() || !visible(tree, node) || tree.attr(node, "aria-haspopup").unwrap_or("false") != "false" {
        return false;
    }
    if tree.attr(node, "role") == Some("tab") {
        return tree.attr(node, "aria-selected") == Some("false");
    }
    tree.attr(node, "aria-expanded") == Some("false")
        && (matches!(tree.name(node), "a" | "button") || tree.attr(node, "role") == Some("button"))
        && (in_heading
            || tree.walk(node).any(|c| HEADINGS.has(tree.tag(c)))
            || ["data-toggle", "data-bs-toggle"].iter().any(|k| tree.attr(node, k) == Some("collapse")))
}

pub fn names_no_panel(tree: &Tree, node: Id, heading: Option<Id>) -> bool {
    tree.at(node, "aria-controls").is_empty()
        && tree.attr(node, "aria-expanded") == Some("false")
        && tree.attr(node, "aria-haspopup").unwrap_or("false") == "false"
        && (matches!(tree.name(node), "a" | "button") || tree.attr(node, "role") == Some("button"))
        && visible(tree, node)
        && (heading.is_some() || tree.walk(node).any(|c| HEADINGS.has(tree.tag(c))))
}

/// `_ONE_ID.fullmatch(named)`: a selector for exactly one element.
fn one_id(named: &str) -> Option<&str> {
    named.strip_prefix('#').filter(|id| !id.is_empty() && !id.chars().any(|c| space(c) || c == '#' || c == ','))
}

pub fn collapse_target(tree: &Tree, node: Id, heading: Option<Id>) -> String {
    if !["data-toggle", "data-bs-toggle"].iter().any(|k| tree.attr(node, k) == Some("collapse"))
        || tree.attr(node, "aria-expanded").unwrap_or("false") != "false"
        || tree.attr(node, "aria-haspopup").unwrap_or("false") != "false"
        || !(matches!(tree.name(node), "a" | "button") || tree.attr(node, "role") == Some("button"))
        || !visible(tree, node)
        || (heading.is_none() && !tree.walk(node).any(|c| HEADINGS.has(tree.tag(c))))
    {
        return String::new();
    }
    let named = ["data-bs-target", "data-target"].iter().map(|k| tree.at(node, k)).find(|v| !v.is_empty());
    one_id(named.unwrap_or_else(|| tree.at(node, "href"))).unwrap_or("").to_string()
}

/// The named panels that exist once and that no ARIA control has: never a navigation bar.
pub fn linked(tree: &Tree, named: &Dict<String, Control>, controls: &Dict<String, Control>, targets: &Targets) -> Dict<String, Control> {
    let mut out: Dict<String, Control> = Dict::default();
    for (ident, ctl) in named.iter() {
        let Some((target, _)) = target_of(targets, ident) else { continue };
        if !controls.has(ident) && !split(tree.at(target, "class")).any(|c| c == "navbar-collapse") {
            out.insert(ident.clone(), *ctl);
        }
    }
    out
}

/// `_label(node, limit=limit)`
pub fn label(tree: &Tree, node: Option<Id>, limit: Option<usize>) -> String {
    let Some(node) = node else { return String::new() };
    let words: Vec<&str> = tree.walk(node).filter(|c| tree.tag(*c) == t::TEXT).map(|c| tree.text(c)).collect();
    let joined = words.join(" ");
    let mut raw = strip(&joined);
    if raw.is_empty() {
        raw = strip(tree.at(node, "aria-label"));
    }
    if raw.is_empty() {
        raw = strip(tree.at(node, "title"));
    }
    if raw.is_empty() {
        let full = |c: Id, name: &str| tree.attr(c, name).filter(|v| !v.is_empty());
        let image = tree.walk(node).find(|c| tree.name(*c) == "img" && (full(*c, "alt").is_some() || full(*c, "title").is_some()));
        raw = image.map_or("", |c| strip(full(c, "alt").unwrap_or_else(|| tree.at(c, "title"))));
    }
    let shown: String = raw.chars().filter(|c| printable(*c) || space(*c)).collect();
    let out = squash(&shown);
    match limit {
        Some(n) => head(&out, n).to_string(),
        None => out,
    }
}
/// `_label(node)`
pub fn short_label(tree: &Tree, node: Id) -> String {
    label(tree, Some(node), Some(80))
}

pub fn loaded(tree: &Tree, node: Id, caption: Option<Id>) -> bool {
    let mut pending = vec![node];
    while let Some(child) = pending.pop() {
        if Some(child) == caption || matches!(tree.name(child), "#comment" | "script" | "template" | "style" | "noscript") {
            continue;
        }
        if MEDIA.has(tree.tag(child)) || tree.attr(child, "role") == Some("img") || (tree.tag(child) == t::TEXT && !strip(tree.text(child)).is_empty()) {
            return true;
        }
        pending.extend_from_slice(tree.kids(child));
    }
    false
}

pub fn has_caption(tree: &Tree, panel: Id, label: &str) -> bool {
    for child in tree.walk(panel) {
        if tree.name(child) == "pre" {
            return false;
        }
        if HEADINGS.has(tree.tag(child)) || tree.name(child) == "input" {
            return true;
        }
        if tree.tag(child) == t::TEXT && !strip(tree.text(child)).is_empty() {
            return fold(&squash(tree.text(child))) == fold(label);
        }
    }
    false
}

/// Plain destination links are navigation. A resource list or surrounding prose is content.
pub fn link_menu(tree: &Tree, node: Id) -> bool {
    let mut links = 0;
    let mut pending = vec![node];
    while let Some(child) = pending.pop() {
        if tree.name(child) == "a" && !tree.at(child, "href").is_empty() {
            if tree.has(child, "download") || FILE.is(tree.at(child, "href")) {
                return false;
            }
            links += 1;
        } else if tree.tag(child) == t::TEXT && tree.text(child).chars().any(alnum) {
            return false;
        } else {
            pending.extend_from_slice(tree.kids(child));
        }
    }
    links > 0
}

/// `_Control`
#[derive(Clone, Copy, Debug)]
pub struct Control {
    pub node: Id,
    pub caption: Id,
    pub order: i64,
}
impl Control {
    pub fn missing_name(&self, tree: &Tree) -> String {
        let name = label(tree, Some(self.caption), None);
        if name.is_empty() { label(tree, Some(self.node), None) } else { name }
    }
    /// `_label(ctl.node) or _label(ctl.caption)`
    fn name(&self, tree: &Tree) -> String {
        let name = short_label(tree, self.node);
        if name.is_empty() { short_label(tree, self.caption) } else { name }
    }
}

pub fn gallery_tab(tree: &Tree, tab: Id, target: Id) -> bool {
    tree.attr(tab, "role") == Some("tab")
        && !tree.walk(tab).any(|n| tree.tag(n) == t::TEXT && tree.boxed(n) && !strip(tree.text(n)).is_empty())
        && tree.walk(target).any(|n| matches!(tree.name(n), "img" | "video" | "picture") || tree.attr(n, "role") == Some("img"))
}

pub fn closed(tree: &Tree, mut panel: Id) -> bool {
    let Some(rect) = tree.rect(panel) else { return true };
    if rect.h >= 1.0 || rect.w == 0.0 {
        return false;
    }
    while tree.style(panel, "opacity") != Some("0") && tree.style(panel, "visibility") != Some("hidden") {
        let [only] = said(tree, panel)[..] else { return false };
        panel = only;
    }
    !tree.seen(panel)
}

/// The closed panel right after a control that names none.
pub fn panel_after(tree: &Tree, control: &Control, parents: &Parents) -> Option<Id> {
    let mut start = control.caption;
    while let Some(&parent) = parents.get(&start) {
        if chrome(tree, parent) {
            return None;
        }
        let said = said(tree, parent);
        let after = said.iter().position(|c| *c == start)? + 1;
        if let Some(&panel) = said.get(after) {
            let closed = matches!(tree.name(panel), "div" | "section" | "p" | "ul" | "ol" | "dl") && !chrome(tree, panel) && closed(tree, panel);
            return closed.then_some(panel);
        }
        if said.len() != 1 {
            return None;
        }
        start = parent;
    }
    None
}

/// What `_body` and `_bound_bodies` write into.
pub struct Found<'a> {
    pub bodies: &'a mut Bodies,
    pub missing: &'a mut Missing,
    pub empty: &'a mut Vec<Control>,
}

pub fn body(tree: &mut Tree, target: Id, control: Control, adjacent: bool, out: &mut Found, include_images: bool) -> R<()> {
    let name = control.name(tree);
    let existing = tree.attr(target, "role") == Some("tabpanel") || lower(tree.at(target, "class")).contains("accordion");
    if existing && gallery_tab(tree, control.node, target) {
        return Ok(());
    }
    let how = Clean { root: true, heading: None, existing, caption: &name, include_images, wrapper: false, veiled: false };
    let Some(mut panel) = clean(tree, target, how, 0)? else { return Ok(()) };
    if !loaded(tree, panel, leading_heading(tree, panel)) {
        out.bodies.insert(target, None);
        out.empty.push(control);
        out.missing.insert(Key::Node(target), control.missing_name(tree));
        return Ok(());
    }
    if !existing && link_menu(tree, panel) {
        return Ok(());
    }
    let is_tab = tree.attr(control.node, "role") == Some("tab");
    let detached = !adjacent || is_tab;
    let bare_button = control.caption == control.node
        && tree.name(control.node) == "button"
        && !tree.walk(control.node).any(|n| HEADINGS.has(tree.tag(n)) || tree.name(n) == "a");
    if (detached || bare_button) && !name.is_empty() && !has_caption(tree, panel, &name) {
        let tag = if HEADINGS.has(tree.tag(control.caption)) { tree.name(control.caption).to_string() } else { "h3".to_string() };
        let heading = captioned(tree, &tag, &name);
        let kids = tree.kids(panel).to_vec();
        panel = with_first(tree, panel, heading, &kids);
    }
    if detached && !is_tab && short_label(tree, control.caption) == name {
        out.bodies.insert(control.caption, None);
    }
    if !existing || panel != target {
        out.bodies.insert(target, Some(panel));
    }
    Ok(())
}

pub fn empty_disclosure(tree: &Tree, node: Id, bodies: &mut Bodies, missing: &mut Missing) {
    if tree.name(node) == "details" && !tree.has(node, "open") && tree.boxed(node) {
        let caption = tree.kids(node).iter().copied().find(|c| tree.name(*c) == "summary");
        if let Some(caption) = caption.filter(|c| !loaded(tree, node, Some(*c))) {
            missing.insert(Key::Node(node), label(tree, Some(caption), None));
            bodies.insert(node, None);
        }
    }
    if tree.attr(node, "role") == Some("tabpanel") && !tree.boxed(node) {
        let caption = leading_heading(tree, node);
        let name = match tree.attr(node, "aria-label").filter(|v| !v.is_empty()) {
            Some(v) => v.to_string(),
            None => label(tree, caption, None),
        };
        if !name.is_empty() && !loaded(tree, node, caption) {
            missing.insert(Key::Node(node), squash(&name));
            bodies.insert(node, None);
        }
    }
}

pub fn caption_heading(tree: &Tree, ctl: &Control) -> Option<Id> {
    if HEADINGS.has(tree.tag(ctl.caption)) {
        return Some(ctl.caption);
    }
    tree.walk(ctl.node).find(|c| HEADINGS.has(tree.tag(*c)))
}

/// Look through sibling wrappers. A lower-level heading is section content in its own right.
pub fn has_following_body(tree: &Tree, start: Id, heading: Option<Id>, parents: &HashMap<Id, Id>, bodies: &HashMap<Id, Option<Id>>) -> R<bool> {
    // The stack's top is its end, so the levels are gathered nearest first and turned round once.
    let mut levels: Vec<Id> = vec![];
    let mut start = start;
    let mut steps = 0;
    while let Some(&parent) = parents.get(&start) {
        if chrome(tree, parent) {
            break;
        }
        let kids = tree.kids(parent);
        if let Some(i) = kids.iter().position(|c| *c == start) {
            levels.extend_from_slice(&kids[i + 1..]);
        }
        start = parent;
        steps += 1;
        if steps > parents.len() {
            return Err(crate::fail::Fail::Python("parents that run in a circle"));
        }
    }
    // Python puts each further level before the nearer ones in a list it pops from the end.
    let mut pending: Vec<Id> = levels.into_iter().rev().collect();
    while let Some(original) = pending.pop() {
        let Some(node) = bodies.get(&original).copied().unwrap_or(Some(original)) else { continue };
        if chrome(tree, node) {
            continue;
        }
        if HEADINGS.has(tree.tag(node)) {
            if !short_label(tree, node).is_empty() {
                return Ok(heading.is_some_and(|h| tree.name(node) > tree.name(h)));
            }
            continue;
        }
        if MEDIA.has(tree.tag(node)) || (tree.tag(node) == t::TEXT && !strip(tree.text(node)).is_empty()) {
            return Ok(true);
        }
        pending.extend(tree.kids(node).iter().rev());
    }
    Ok(false)
}

pub fn drop_empty_controls(tree: &Tree, controls: &[Control], parents: &Parents, bodies: &mut Bodies, missing: &mut Missing) -> R<()> {
    let mut remove = vec![];
    for ctl in controls {
        let name = ctl.name(tree);
        if short_label(tree, ctl.caption) != name || has_following_body(tree, ctl.caption, caption_heading(tree, ctl), parents, bodies)? {
            continue;
        }
        if tree.at(ctl.node, "aria-controls").is_empty() {
            missing.insert(Key::Node(ctl.node), ctl.missing_name(tree));
        }
        remove.push(ctl.caption);
    }
    bodies.extend(remove.into_iter().map(|n| (n, None)));
    Ok(())
}

pub fn caption_selected(tree: &mut Tree, selected_tabs: &[Id], targets: &Targets, bodies: &mut Bodies) {
    for &tab in selected_tabs {
        let Some((panel, _)) = target_of(targets, tree.at(tab, "aria-controls")) else { continue };
        let name = short_label(tree, tab);
        if tree.boxed(panel)
            && tree.attr(panel, "role") == Some("tabpanel")
            && !name.is_empty()
            && !bodies.contains_key(&panel)
            && !has_caption(tree, panel, &name)
            && tree.walk(panel).any(|n| tree.tag(n) == t::TEXT && tree.boxed(n) && !strip(tree.text(n)).is_empty())
        {
            let heading = captioned(tree, "h3", &name);
            let kids = tree.kids(panel).to_vec();
            let made = with_first(tree, panel, heading, &kids);
            bodies.insert(panel, Some(made));
        }
    }
}

pub fn bound_bodies(tree: &mut Tree, controls: &Dict<String, Control>, targets: &Targets, out: &mut Found, include_images: bool) -> R<()> {
    let pairs: Vec<(Control, Id, i64)> =
        controls.iter().filter_map(|(ident, ctl)| target_of(targets, ident).map(|(target, pos)| (*ctl, target, pos))).collect();
    let mut events: Vec<i64> = pairs.iter().map(|p| p.2).chain(controls.iter().map(|c| c.1.order)).collect();
    events.sort_unstable();
    events.dedup();
    let before = |x: i64| events.partition_point(|e| *e < x);
    for (ctl, target, pos) in pairs {
        if closed(tree, target) {
            let adjacent = before(pos) == before(ctl.order) + 1;
            body(tree, target, ctl, adjacent, out, include_images)?;
        }
    }
    Ok(())
}

pub fn unlinked_bodies(tree: &mut Tree, controls: &[Control], parents: &Parents, out: &mut Found, include_images: bool) -> R<()> {
    for ctl in controls {
        let after = panel_after(tree, ctl, parents);
        if let Some(after) = after {
            body(tree, after, *ctl, true, out, include_images)?;
        }
        let named = ctl.caption != ctl.node || tree.kids(ctl.node).iter().any(|c| HEADINGS.has(tree.tag(*c)));
        if named && after.is_none_or(|n| !out.bodies.contains_key(&n)) {
            out.empty.push(*ctl);
        }
    }
    Ok(())
}

pub fn reported_missing(tree: &Tree, missing: &Missing, recovered: &Dict<Id, Id>, controls: &Dict<String, Control>, targets: &Targets) -> Missing {
    // Empty target IDs also drive served-panel recovery. Suppress only the final notice.
    let remaining: Vec<&(Key, String)> =
        missing.iter().filter(|(k, _)| !matches!(k, Key::Node(n) if recovered.has(n))).collect();
    let mut gone: HashSet<Key> = HashSet::new();
    if !remaining.is_empty() {
        let names: HashMap<&Key, &String> = remaining.iter().map(|(k, v)| (k, v)).collect();
        for (ident, control) in controls.iter() {
            let key = match target_of(targets, ident) {
                Some((n, _)) => Key::Node(n),
                None => Key::Ident(ident.clone()),
            };
            let Some(name) = names.get(&key) else { continue };
            if tree.attr(control.node, "role") == Some("tab")
                && (tree.attr(control.node, "aria-disabled") == Some("true") || !unread_tabs::tab_promises_text(tree, control.node, name))
            {
                gone.insert(key);
            }
        }
    }
    let mut out = Missing::default();
    for (k, v) in remaining {
        if !gone.contains(k) {
            out.insert(k.clone(), v.clone());
        }
    }
    out
}

pub fn reading_panels(tree: &mut Tree, root: Id, base: &str, page: &str, include_images: bool, product: bool) -> R<Panels> {
    let mut bodies = Bodies::new();
    let mut controls: Dict<String, Control> = Dict::default();
    let mut named: Dict<String, Control> = Dict::default();
    let mut empty: Vec<Control> = vec![];
    let mut unlinked: Vec<Control> = vec![];
    let mut parents = Parents::new();
    let mut targets = Targets::default();
    let mut missing = Missing::default();
    let mut tablists = vec![];
    let mut selected_tabs = vec![];
    let mut tab_groups = vec![];
    let mut scripts: HashSet<String> = HashSet::new();
    let mut pending: Vec<(Id, Option<Id>, bool)> = vec![(root, None, false)];
    let mut order = 0;
    while let Some((node, heading, parent_shown)) = pending.pop() {
        order += 1;
        if bare_text(tree, node) {
            continue;
        }
        if chrome(tree, node) || tree.frame_url(node).is_some_and(|f| !f.is_empty()) {
            if tree.name(node) == "head" {
                for &n in tree.kids(node) {
                    let src = tree.at(n, "src");
                    if tree.name(n) == "script" && !src.is_empty() {
                        let file = rpartition(partition(src, "?").0, "/").2;
                        let file = lower(file);
                        scripts.insert(file.strip_suffix(".js").unwrap_or(&file).to_string());
                    }
                }
            }
            continue;
        }
        if tree.attr(node, "role") == Some("tablist") && visible(tree, node) {
            tablists.push(node);
        }
        let ident = tree.at(node, "id");
        if !ident.is_empty() {
            let ident = ident.to_string();
            let held = if targets.has(&ident) { None } else { Some((node, order)) };
            targets.insert(ident, held);
        }
        if tree.attr(node, "role") == Some("tab") && tree.attr(node, "aria-selected") == Some("true") && visible(tree, node) {
            selected_tabs.push(node);
        }
        let control = Control { node, caption: heading.unwrap_or(node), order };
        if toggle(tree, node, heading.is_some()) {
            for target_id in split(tree.at(node, "aria-controls")) {
                controls.insert(target_id.to_string(), control);
            }
        } else {
            let ident = collapse_target(tree, node, heading);
            if !ident.is_empty() {
                named.insert(ident, control);
            }
            if names_no_panel(tree, node, heading) {
                unlinked.push(control);
            }
        }
        if product && let Some((slot, table)) = disclosures::collapsed_product_table(tree, node)? {
            bodies.insert(slot, Some(table));
        }
        empty_disclosure(tree, node, &mut bodies, &mut missing);
        if matches!(tree.name(node), "div" | "section") && (tree.boxed(node) || parent_shown) && TAB.is(tree.at(node, "class")) {
            tab_groups.push(node);
        }
        let kids = tree.kids(node);
        if !kids.is_empty() {
            parents.extend(kids.iter().map(|c| (*c, node)));
            let context = if HEADINGS.has(tree.tag(node)) { Some(node) } else { heading };
            let shown = tree.boxed(node);
            pending.extend(kids.iter().rev().map(|c| (*c, context, shown)));
        }
    }
    for group in tab_groups {
        tab_group(tree, group, &mut bodies, &mut missing, &scripts)?;
    }
    missing_targets(tree, root, &controls, &targets, &parents, &mut Found { bodies: &mut bodies, missing: &mut missing, empty: &mut empty }, product)?;
    let mut every = linked(tree, &named, &controls, &targets);
    let bound: HashSet<Id> = every.iter().map(|c| c.1.node).collect();
    for (ident, ctl) in controls.iter() {
        every.insert(ident.clone(), *ctl);
    }
    let controls = every;
    unlinked.retain(|c| !bound.contains(&c.node));
    bound_bodies(tree, &controls, &targets, &mut Found { bodies: &mut bodies, missing: &mut missing, empty: &mut empty }, include_images)?;
    unlinked_bodies(tree, &unlinked, &parents, &mut Found { bodies: &mut bodies, missing: &mut missing, empty: &mut empty }, include_images)?;
    let wanted: HashSet<Id> = missing.iter().filter_map(|(k, _)| if let Key::Node(n) = k { Some(*n) } else { None }).collect();
    let recovered = served_tabs::served_tabs(tree, root, &parents, &wanted)?;
    bodies.extend(recovered.iter().map(|(k, v)| (*k, Some(*v))));
    caption_selected(tree, &selected_tabs, &targets, &mut bodies);
    drop_empty_controls(tree, &empty, &parents, &mut bodies, &mut missing)?;
    // An empty named panel is already listed under the panel itself.
    let mut kept = Missing::default();
    for (key, name) in missing.iter().filter(|(k, _)| !matches!(k, Key::Node(n) if bound.contains(n))) {
        kept.insert(key.clone(), name.clone());
    }
    let missing = kept;
    let remaining = reported_missing(tree, &missing, &recovered, &controls, &targets);
    let (names, warnings) = unread_tabs::tab_warnings(tree, &tablists, &parents, &targets, &remaining, base, page)?;
    Ok(Panels { bodies, missing: names, tab_warnings: warnings })
}

/// Controls can point into a menu or dialog. Count an absent ID only after checking the whole document.
pub fn missing_targets(
    tree: &Tree,
    root: Id,
    controls: &Dict<String, Control>,
    targets: &Targets,
    parents: &Parents,
    out: &mut Found,
    product: bool,
) -> R<()> {
    let mut absent: HashSet<&str> = controls.iter().map(|c| c.0.as_str()).filter(|k| !targets.has(&k.to_string())).collect();
    if !absent.is_empty() {
        for n in tree.walk(root) {
            absent.remove(tree.at(n, "id"));
        }
        let mut sorted: Vec<&str> = absent.into_iter().collect();
        sorted.sort_unstable();
        for ident in sorted {
            let Some(ctl) = controls.get(&ident.to_string()) else { continue };
            if product && disclosures::visible_tab_section(tree, ctl.node, ident, parents)? {
                continue;
            }
            out.missing.insert(Key::Ident(ident.to_string()), ctl.missing_name(tree));
            out.empty.push(*ctl);
        }
    }
    Ok(())
}
