//! `engine.extract.selection.controls`
use crate::data::selection_controls::{CHROME_ROLES, CHROME_TAGS, ROLES, TEXT_SKIP};
use crate::joint::selection_controls::{hidden, role, visible};
use crate::joint::snapshot_selection_values::{input_kind, input_value, private_field, scoped_input, short_text};
use crate::names::t;
use crate::patterns::selection_controls::{ACCOUNT_ACTION, CHOICE_2, CHROME_NAME, LABEL_BOUNDARY, LOCAL_TOGGLE, PICK};
use crate::py::{alnum, fold, lower, split, squash, strip, upper, word};
use crate::tree::{Id, Tree};
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

#[derive(Clone, Debug)]
pub struct Position {
    pub node: Id,
    pub parents: Rc<[Id]>,
    pub order: usize,
}
#[derive(Clone, Debug, Default)]
pub struct Choice {
    pub label: String,
    pub value: String,
    pub target: String,
    pub remove: Vec<Id>,
    pub needs_target: bool,
}
pub fn account_form(tree: &Tree, n: Id) -> bool {
    tree.tag(n) == t::FORM
        && (ACCOUNT_ACTION.is(tree.at(n, "action"))
            || tree.walk(n).any(|k| {
                tree.tag(k) == t::INPUT
                    && (matches!(&*lower(tree.at(k, "type")), "password" | "email") || private_field(tree.at(k, "autocomplete")))
            }))
}
pub fn chrome(tree: &Tree, n: Id) -> bool {
    if tree.frame_url(n).is_some()
        || CHROME_TAGS.has(tree.tag(n))
        || tree.style(n, "position") == Some("fixed")
        || account_form(tree, n)
    {
        return true;
    }
    if tree.attrs(n).len() == 0 {
        return false;
    }
    CHROME_ROLES.contains(&role(tree, n))
        || matches!(&*lower(tree.attr(n, "contenteditable").unwrap_or("false")), "" | "true" | "plaintext-only")
        || CHROME_NAME.is(&format!("{} {}", tree.at(n, "id"), tree.at(n, "class")))
}
pub fn positions(tree: &Tree, root: Id) -> Vec<Position> {
    let mut out = vec![];
    let none: Rc<[Id]> = Rc::from([]);
    let mut pending = vec![(root, none)];
    while let Some((node, parents)) = pending.pop() {
        if chrome(tree, node) {
            continue;
        }
        let kids = tree.kids(node);
        if !kids.is_empty() {
            let below: Rc<[Id]> = parents.iter().copied().chain([node]).collect();
            pending.extend(kids.iter().rev().map(|c| (*c, below.clone())));
        }
        out.push(Position { node, parents, order: out.len() });
    }
    out
}
pub fn control(tree: &Tree, n: Id) -> bool {
    matches!(tree.tag(n), t::SELECT | t::FIELDSET)
        || (tree.tag(n) == t::INPUT && !input_kind(|k| tree.attr(n, k)).is_empty())
        || ROLES.contains(&role(tree, n))
        || tree.attr(n, "aria-haspopup") == Some("listbox")
        || tree.attr(n, "aria-pressed") == Some("true")
}
pub fn text(tree: &Tree, n: Id, label_only: bool) -> String {
    let inherited = tree.style(n, "visibility");
    let mut pending = vec![n];
    let mut out = String::new();
    while let Some(current) = pending.pop() {
        if tree.name(current) == "#comment"
            || (current != n
                && (TEXT_SKIP.has(tree.tag(current))
                    || tree.has(current, "hidden")
                    || tree.attr(current, "aria-hidden") == Some("true")
                    || tree.style(current, "display") == Some("none")
                    || tree.style(current, "opacity") == Some("0")
                    || (matches!(tree.style(current, "visibility"), Some("hidden" | "collapse"))
                        && tree.style(current, "visibility") != inherited)))
        {
            continue;
        }
        if label_only && matches!(tree.tag(current), t::BR | t::P | t::DIV | t::LI | t::HR) && current != n {
            return String::new();
        }
        let part = tree.text(current);
        if !part.is_empty() {
            if label_only
                && out.chars().next_back().is_some_and(alnum)
                && part.chars().next().is_some_and(alnum)
            {
                return String::new();
            }
            out.push_str(part);
        }
        pending.extend(tree.kids(current).iter().rev());
    }
    squash(&out)
}
pub fn one(nodes: &[Id]) -> Option<Id> {
    if let [n] = nodes { Some(*n) } else { None }
}

/// `dict[str, Node | None]`: `None` marks a name two elements carry.
pub type Named = HashMap<String, Option<Id>>;

#[derive(Clone, Debug, Default)]
pub struct Labels {
    pub ids: Named,
    pub targets: Named,
}
impl Labels {
    pub fn get(&self, id: &str) -> Option<Id> {
        self.ids.get(id).copied().flatten()
    }
    pub fn element(&self, tree: &Tree, n: Id, parents: &[Id]) -> Option<Id> {
        let target = self.targets.get(tree.at(n, "id")).copied().flatten();
        target.or_else(|| parents.iter().rev().copied().find(|a| tree.tag(*a) == t::LABEL))
    }
    pub fn name(&self, tree: &Tree, n: Id, parents: &[Id], fallback: &str) -> String {
        let mut references = split(tree.at(n, "aria-labelledby"));
        if let Some(first) = references.next() {
            let named = if references.next().is_none() { self.get(first) } else { None };
            return named.map_or_else(String::new, |k| text(tree, k, true));
        }
        let label = strip(tree.at(n, "aria-label"));
        if !label.is_empty() {
            return label.to_string();
        }
        if let Some(linked) = self.element(tree, n, parents) {
            return text(tree, linked, true);
        }
        let title = tree.at(n, "title");
        if title.is_empty() { fallback.to_string() } else { title.to_string() }
    }
}
/// What `re.I` takes for the same character: Python's lower case and its extra pairs.
fn caseless(c: char) -> char {
    let low = if c == '\u{130}' { 'i' } else { c.to_lowercase().next().unwrap_or(c) };
    match low {
        '\u{131}' => 'i',
        '\u{17f}' => 's',
        '\u{b5}' => '\u{3bc}',
        '\u{345}' | '\u{1fbe}' => '\u{3b9}',
        '\u{1fd3}' => '\u{390}',
        '\u{1fe3}' => '\u{3b0}',
        '\u{3c2}' => '\u{3c3}',
        '\u{3d0}' => '\u{3b2}',
        '\u{3f5}' => '\u{3b5}',
        '\u{3d1}' => '\u{3b8}',
        '\u{3f0}' => '\u{3ba}',
        '\u{3d6}' => '\u{3c0}',
        '\u{3f1}' => '\u{3c1}',
        '\u{3d5}' => '\u{3c6}',
        '\u{1c80}' => '\u{432}',
        '\u{1c81}' => '\u{434}',
        '\u{1c82}' => '\u{43e}',
        '\u{1c83}' => '\u{441}',
        '\u{1c84}' | '\u{1c85}' => '\u{442}',
        '\u{1c86}' => '\u{44a}',
        '\u{1c87}' => '\u{463}',
        '\u{1c88}' => '\u{a64b}',
        '\u{1e9b}' => '\u{1e61}',
        '\u{fb05}' => '\u{fb06}',
        other => other,
    }
}
/// `re.search(rf"(?<!\w){re.escape(value)}(?!\w)", name, re.I)`.
fn holds_word(name: &str, value: &str) -> bool {
    let held: Vec<char> = name.chars().collect();
    let wanted: Vec<char> = value.chars().map(caseless).collect();
    if wanted.len() > held.len() {
        return false;
    }
    (0..=held.len() - wanted.len()).any(|i| {
        let end = i + wanted.len();
        wanted.iter().zip(&held[i..end]).all(|(w, c)| *w == caseless(*c))
            && !(i > 0 && word(held[i - 1]))
            && !held.get(end).copied().is_some_and(word)
    })
}
pub fn choice(label: &str, value: &str, target: &str) -> Option<Choice> {
    let bare = PICK.put(strip(label), "");
    let name = short_text(strip(bare.trim_end_matches(':')));
    let value = short_text(value);
    if name.is_empty() || private_field(&name) || value.is_empty() {
        return None;
    }
    if holds_word(&LABEL_BOUNDARY.put(&name, " "), &value) || CHOICE_2.whole(&value).is_some() {
        return None;
    }
    let mut letters = name.chars();
    let first = letters.next()?.to_string();
    let label = format!("{}{}", upper(&first), letters.as_str());
    Some(Choice { label, value, target: target.to_string(), ..Choice::default() })
}
pub fn selected(tree: &Tree, n: Id, tag: &str, member_role: &str, attr: &str) -> Option<Id> {
    let found: Vec<Id> = tree
        .walk(n)
        .filter(|&c| c != n && (tree.name(c) == tag || (!member_role.is_empty() && role(tree, c) == member_role)))
        .filter(|&c| if tag == "option" { tree.has(c, attr) } else { tree.attr(c, attr) == Some("true") })
        .collect();
    one(&found)
}
fn radios(tree: &Tree, parent: Id, parents: &mut Vec<Id>, collapsed: bool, out: &mut Vec<(Id, Vec<Id>)>) {
    for &child in tree.kids(parent) {
        if tree.tag(child) == t::FIELDSET || role(tree, child) == "radiogroup" || chrome(tree, child) {
            continue;
        }
        if collapsed
            && (tree.has(child, "hidden")
                || tree.has(child, "inert")
                || tree.attr(child, "aria-hidden") == Some("true")
                || tree.style(child, "display") == Some("none"))
        {
            continue;
        }
        if (tree.tag(child) == t::INPUT && lower(tree.at(child, "type")) == "radio") || role(tree, child) == "radio" {
            out.push((child, parents.clone()));
        } else if collapsed || !hidden(tree, child) {
            parents.push(child);
            radios(tree, child, parents, collapsed, out);
            parents.pop();
        }
    }
}
pub fn group(tree: &Tree, n: Id, labels: &Labels, collapsed: bool) -> Option<Choice> {
    let mut members = vec![];
    radios(tree, n, &mut vec![n], collapsed, &mut members);
    let names: HashSet<&str> = members.iter().map(|m| tree.at(m.0, "name")).collect();
    if names.len() > 1 {
        return None;
    }
    let mut checked = members.iter().filter(|m| tree.has(m.0, "checked") || tree.attr(m.0, "aria-checked") == Some("true"));
    let (Some((radio, parents)), None) = (checked.next(), checked.next()) else { return None };
    let radio = *radio;
    let member_label = labels.element(tree, radio, parents);
    if !(collapsed || visible(tree, radio) || member_label.is_some_and(|l| visible(tree, l))) {
        return None;
    }
    let legend = tree.kids(n).iter().copied().find(|c| tree.tag(*c) == t::LEGEND);
    let name = labels.name(tree, n, &[], &legend.map_or_else(String::new, |l| text(tree, l, true)));
    let value = labels.name(tree, radio, parents, &text(tree, radio, false));
    let mut picked = choice(&name, &value, "")?;
    // Leave rich labels (price or link content) to the existing reader.
    picked.remove = members
        .iter()
        .map(|(member, above)| labels.element(tree, *member, above).unwrap_or(*member))
        .filter(|&label| !tree.walk(label).any(|c| matches!(tree.tag(c), t::A | t::P | t::DIV | t::TABLE)))
        .collect();
    Some(picked)
}
pub fn tabs(tree: &Tree, n: Id, labels: &Labels) -> Option<Choice> {
    let tab = selected(tree, n, "", "tab", "aria-selected")?;
    if !visible(tree, tab) {
        return None;
    }
    let target = tree.attr(tab, "aria-controls").filter(|s| !s.is_empty())?;
    let value = labels.name(tree, tab, &[], &text(tree, tab, false));
    let mut picked = choice(&labels.name(tree, n, &[], ""), &value, "")?;
    picked.target = target.to_string();
    picked.remove = vec![n];
    picked.needs_target = true;
    Some(picked)
}
pub fn listbox(tree: &Tree, position: &Position, labels: &Labels) -> Option<(Choice, Position)> {
    let node = position.node;
    let option = selected(tree, node, "", "option", "aria-selected")?;
    let name = labels.name(tree, node, &[], "");
    let value = labels.name(tree, option, &[], &text(tree, option, false));
    if visible(tree, node) {
        let mut picked = choice(&name, &value, tree.at(node, "aria-controls"))?;
        picked.remove = vec![node];
        return visible(tree, option).then(|| (picked, position.clone()));
    }
    // A collapsed popup gives the value only if a nearby visible trigger shows the same choice.
    let above = &position.parents[position.parents.len().saturating_sub(2)..];
    for (distance, &parent) in above.iter().rev().enumerate() {
        if !visible(tree, parent) {
            continue;
        }
        let wanted = fold(&value);
        let matches: Vec<Id> = tree
            .kids(parent)
            .iter()
            .copied()
            .filter(|&child| {
                (tree.tag(child) == t::BUTTON || matches!(role(tree, child), "button" | "combobox"))
                    && visible(tree, child)
                    && {
                        let mut shown = text(tree, child, false);
                        if shown.is_empty() {
                            shown = tree.at(child, "aria-valuetext").to_string();
                        }
                        fold(&shown) == wanted
                    }
            })
            .collect();
        if let Some(trigger) = one(&matches) {
            let parents: Rc<[Id]> = Rc::from(&position.parents[..position.parents.len() - distance]);
            let popup = tree.at(node, "id");
            let linked = !popup.is_empty() && labels.get(popup) == Some(node) && tree.attr(trigger, "aria-controls") == Some(popup);
            let mut shown_name = name;
            if shown_name.is_empty() && linked {
                shown_name = labels.name(tree, trigger, &parents, "");
            }
            let picked = choice(&shown_name, &value, "")?;
            return Some((picked, Position { node: trigger, parents, order: position.order }));
        }
    }
    None
}
pub fn read_choice(tree: &Tree, position: &Position, labels: &Labels) -> Option<(Choice, Position)> {
    let (node, ancestors) = (position.node, &position.parents);
    if role(tree, node) == "listbox" {
        // The popup or its wrapper can be hidden while the trigger is shown.
        let above = &ancestors[..ancestors.len().saturating_sub(1)];
        if !above.iter().any(|n| hidden(tree, *n)) {
            return listbox(tree, position, labels);
        }
        return None;
    }
    if !visible(tree, node) || ancestors.iter().any(|n| hidden(tree, *n)) {
        return None;
    }
    visible_choice(tree, position, labels).map(|picked| (picked, position.clone()))
}
pub fn input(tree: &Tree, n: Id, label: &str, target: &str) -> Option<Choice> {
    let kind = input_kind(|k| tree.attr(n, k));
    if !scoped_input(strip(label).trim_end_matches(':'), &kind) {
        return None;
    }
    let value = tree.input(n).unwrap_or_else(|| tree.at(n, "value"));
    choice(label, &input_value(value, &kind), target)
}
pub fn custom(tree: &Tree, n: Id, label: &str, target: &str) -> Option<Choice> {
    if tree.attr(n, "aria-pressed") == Some("true") {
        let shown = if label.is_empty() { text(tree, n, true) } else { label.to_string() };
        let mut picked = choice(&shown, "On", "")?;
        if !target.is_empty() || LOCAL_TOGGLE.is(&picked.label) {
            picked.target = target.to_string();
            picked.remove = vec![n];
            picked.needs_target = !target.is_empty();
            return Some(picked);
        }
        return None;
    }
    if role(tree, n) == "combobox" {
        let value = tree.at(n, "aria-valuetext");
        if !value.is_empty() {
            return choice(label, value, target);
        }
    }
    if tree.attr(n, "aria-haspopup") == Some("listbox") {
        // Some triggers have both the caption and the displayed value as their name.
        let (caption, separator, value) = crate::py::partition(label, ",");
        if separator && fold(strip(value)) == fold(&text(tree, n, false)) {
            return choice(caption, value, target);
        }
    }
    None
}
pub fn visible_choice(tree: &Tree, position: &Position, labels: &Labels) -> Option<Choice> {
    let (node, parents) = (position.node, &position.parents);
    let label = labels.name(tree, node, parents, "");
    let target = tree.at(node, "aria-controls");
    if tree.tag(node) == t::SELECT {
        let option = selected(tree, node, "option", "", "selected")?;
        if tree.has(option, "disabled") {
            return None;
        }
        let mut value = tree.at(option, "label").to_string();
        if value.is_empty() {
            value = text(tree, option, false);
        }
        return choice(&label, &value, target);
    }
    if tree.tag(node) == t::FIELDSET || role(tree, node) == "radiogroup" {
        return group(tree, node, labels, false);
    }
    if role(tree, node) == "tablist" {
        return tabs(tree, node, labels);
    }
    if tree.tag(node) == t::INPUT {
        return input(tree, node, &label, target);
    }
    custom(tree, node, &label, target)
}
