//! `engine.extract.served_tabs`
use super::react_stream::{Row, records};
use super::{Dict, Parents, with_first};
use crate::data::served_tabs::PASSIVE;
use crate::fail::{Fail, R};
use crate::joint::json::J;
use crate::patterns::served_tabs::REF;
use crate::py::{chars, strip};
use crate::tree::{Id, Kind, Tree};
use std::collections::{BTreeSet, HashMap, HashSet};

/// The rows by id.
pub type Rows = Dict<String, Row>;
/// A value inside a row, or a whole row that is a length-prefixed string.
#[derive(Clone, Copy)]
pub enum Value<'a> {
    Json(&'a J),
    Literal(&'a str),
}
/// Panels by label, in order.
pub type Group = Vec<(String, Id)>;
type Signature = (BTreeSet<String>, String, String);
type Props = [(String, J)];

/// Why a reader gives no body: Python's `_Unresolved`, or what leaves the page to Python.
pub enum Stop {
    Unresolved,
    Fail(Fail),
}
const EMPTY: &J = &J::Map(vec![]);

fn get<'a>(props: &'a Props, name: &str) -> Option<&'a J> {
    props.iter().find(|f| f.0 == name).map(|f| &f.1)
}

/// `_props(value)`
pub fn props(value: Value<'_>) -> &Props {
    match value {
        Value::Json(J::List(l)) if l.len() == 4 && l[0].str() == Some("$") => match &l[3] {
            J::Map(m) => m,
            _ => &[],
        },
        _ => &[],
    }
}

/// `_resolve(value, rows)`: None where Python gets None from a lookup.
pub fn resolve<'a>(value: Value<'a>, rows: &'a Rows) -> Option<Value<'a>> {
    let text = match value {
        Value::Json(J::Str(s)) => s.as_str(),
        Value::Literal(s) => s,
        _ => return Some(value),
    };
    let Some(found) = REF.whole(text) else { return Some(value) };
    let mut result = Some(match rows.get(&found.at(1).to_string())? {
        Row::Json(j) => Value::Json(j),
        Row::Literal(s) => Value::Literal(s),
    });
    for part in found.at(2).split(':').skip(1) {
        let Some(held) = result else { return None };
        result = match held {
            // A list that is no element has no properties: an empty dict.
            Value::Json(J::List(_)) if part == "props" => Some(match held {
                Value::Json(J::List(l)) if l.len() == 4 && l[0].str() == Some("$") && l[3].is_map() => Value::Json(&l[3]),
                _ => Value::Json(EMPTY),
            }),
            Value::Json(J::Map(m)) => get(m, part).map(Value::Json),
            Value::Json(J::List(l)) if part.len() <= 6 && !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit()) => {
                part.parse::<usize>().ok().and_then(|i| l.get(i)).map(Value::Json)
            }
            // Python asks `isdecimal` of an ASCII part, which is the digits.
            _ => return None,
        };
    }
    result
}

/// `value == 1` or `value == 0` as Python has it: booleans and floats count.
fn equals(value: &J, n: i64) -> bool {
    match value {
        J::Int(x) => *x == n,
        J::Float(x) => *x == n as f64,
        J::Bool(b) => i64::from(*b) == n,
        _ => false,
    }
}

/// `_hidden(props)`
pub fn hidden(props: &Props) -> bool {
    let truth = |name: &str| get(props, name).is_some_and(J::truth);
    truth("hidden")
        || truth("inert")
        || get(props, "aria-hidden").is_some_and(|v| v.str() == Some("true") || matches!(v, J::Bool(true)) || equals(v, 1))
        || match get(props, "style") {
            Some(J::Map(style)) => {
                get(style, "display").and_then(J::str) == Some("none")
                    || matches!(get(style, "visibility").and_then(J::str), Some("hidden" | "collapse"))
                    || get(style, "opacity").is_some_and(|v| v.str() == Some("0") || equals(v, 0))
            }
            _ => false,
        }
}

/// `_Reader`
pub struct Reader<'a> {
    rows: &'a Rows,
    remaining: i64,
    characters: i64,
}
impl<'a> Reader<'a> {
    pub fn new(rows: &'a Rows) -> Self {
        Reader { rows, remaining: 100_000, characters: 2_000_000 }
    }

    /// `value` None is Python's None.
    pub fn children(&mut self, tree: &mut Tree, value: Option<Value<'a>>, depth: usize, out: &mut Vec<Id>) -> Result<(), Stop> {
        // Shared limits also cover cycles and repeated references in untrusted data.
        self.remaining -= 1;
        if self.remaining < 0 || depth > 45 {
            return Err(Stop::Unresolved);
        }
        let text = match value {
            None | Some(Value::Json(J::Null)) => return Ok(()),
            Some(Value::Literal(s)) => s,
            Some(Value::Json(J::Str(s))) => {
                if let Some(rest) = s.strip_prefix('$') {
                    if !rest.starts_with('$') {
                        let resolved = resolve(Value::Json(value_of(value)?), self.rows);
                        let same = matches!(resolved, Some(Value::Json(J::Str(r))) if std::ptr::eq(r, s));
                        if resolved.is_none() || matches!(resolved, Some(Value::Json(J::Null))) || same {
                            return Err(Stop::Unresolved);
                        }
                        return self.children(tree, resolved, depth + 1, out);
                    }
                    rest
                } else {
                    s
                }
            }
            Some(Value::Json(J::List(list))) => {
                if list.first().is_none_or(|f| f.str() != Some("$")) {
                    for item in list {
                        self.children(tree, Some(Value::Json(item)), depth + 1, out)?;
                    }
                    return Ok(());
                }
                let props = props(Value::Json(value_of(value)?));
                let Some(tag) = list.get(1).and_then(J::str) else { return Err(Stop::Unresolved) };
                let passive = PASSIVE.contains(tag);
                if (!passive && get(props, "children").is_none()) || hidden(props) || (!passive && REF.whole(tag).is_none()) {
                    return Err(Stop::Unresolved);
                }
                let mut children = vec![];
                self.children(tree, get(props, "children").map(Value::Json), depth + 1, &mut children)?;
                if passive {
                    out.push(tree.element(Kind::Dom, tag, &children));
                } else {
                    out.append(&mut children);
                }
                return Ok(());
            }
            _ => return Err(Stop::Unresolved),
        };
        self.characters -= chars(text) as i64;
        if self.characters < 0 {
            return Err(Stop::Unresolved);
        }
        out.push(tree.text_node(Kind::Dom, text, None));
        Ok(())
    }
}
fn value_of<'a>(value: Option<Value<'a>>) -> Result<&'a J, Stop> {
    match value {
        Some(Value::Json(j)) => Ok(j),
        _ => Err(Stop::Unresolved),
    }
}

/// `_selectors(children, reader)`: (key, label) in order, empty when it is no selector.
pub fn selectors<'a>(tree: &mut Tree, children: Option<&'a J>, reader: &mut Reader<'a>) -> R<Vec<(String, String)>> {
    let Some(J::List(children)) = children else { return Ok(vec![]) };
    let mut labels: Vec<(String, String)> = vec![];
    let mut keys: HashSet<&str> = HashSet::new();
    for child in children {
        let held = resolve(Value::Json(child), reader.rows).map_or(&[] as &Props, props);
        let Some(key) = get(held, "value").and_then(J::str) else { return Ok(vec![]) };
        if keys.contains(key) || hidden(held) {
            return Ok(vec![]);
        }
        let mut caption = vec![];
        match reader.children(tree, get(held, "children").map(Value::Json), 0, &mut caption) {
            Ok(()) => {}
            Err(Stop::Unresolved) => return Ok(vec![]),
            Err(Stop::Fail(why)) => return Err(why),
        }
        let text: String = caption.iter().map(|n| tree.text_content(*n)).collect();
        let label = strip(&text);
        if label.is_empty() {
            return Ok(vec![]);
        }
        keys.insert(key);
        labels.push((key.to_string(), label.to_string()));
    }
    let unique: HashSet<&String> = labels.iter().map(|l| &l.1).collect();
    Ok(if unique.len() == labels.len() { labels } else { vec![] })
}

pub fn served_group<'a>(tree: &mut Tree, value: Value<'a>, reader: &mut Reader<'a>) -> R<Group> {
    let held = props(value);
    let Some(J::List(children)) = get(held, "children") else { return Ok(vec![]) };
    if get(held, "defaultValue").and_then(J::str).is_none() {
        return Ok(vec![]);
    }
    let mut result: Vec<(&str, Id)> = vec![];
    let mut keys: HashSet<&str> = HashSet::new();
    let mut found = vec![];
    for child in children {
        let panel = resolve(Value::Json(child), reader.rows).map_or(&[] as &Props, props);
        let Some(key) = get(panel, "value").and_then(J::str) else {
            let labels = selectors(tree, get(panel, "children"), reader)?;
            if !labels.is_empty() {
                found.push(labels);
            }
            continue;
        };
        if !keys.insert(key) {
            return Ok(vec![]);
        }
        let mut body = vec![];
        match reader.children(tree, get(panel, "children").map(Value::Json), 0, &mut body) {
            Ok(()) => {}
            Err(Stop::Unresolved) => body.clear(),
            Err(Stop::Fail(why)) => return Err(why),
        }
        result.push((key, tree.element(Kind::Dom, "div", &body)));
    }
    if found.len() != 1 {
        return Ok(vec![]);
    }
    let names: HashMap<&str, &str> = found[0].iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
    if names.len() != result.len() || !result.iter().all(|(k, _)| names.contains_key(k)) {
        return Ok(vec![]);
    }
    Ok(result.into_iter().map(|(key, body)| (names[key].to_string(), body)).collect())
}

/// A visible code block can be accompanied by a language selector or filename.
pub fn example(tree: &Tree, panel: Id) -> String {
    let shown = tree.walk(panel).find(|n| tree.name(*n) == "pre").unwrap_or(panel);
    strip(&tree.text_content(shown)).to_string()
}

pub fn caption(tree: &mut Tree, panel: Id, name: &str, children: &[Id]) -> Id {
    let heading = super::captioned(tree, "h3", name);
    with_first(tree, panel, heading, children)
}

pub fn dom_group(tree: &Tree, tablist: Id, wrapper: Id) -> Option<(Signature, Group)> {
    let by_id: HashMap<&str, Id> =
        tree.kids(wrapper).iter().filter(|n| tree.attr(**n, "role") == Some("tabpanel")).filter_map(|n| Some((tree.attr(*n, "id")?, *n))).collect();
    let mut panels: Group = vec![];
    let mut names: BTreeSet<String> = BTreeSet::new();
    let mut selected = vec![];
    for tab in tree.walk(tablist) {
        if tree.attr(tab, "role") != Some("tab") {
            continue;
        }
        let text = tree.text_content(tab);
        let mut name = strip(&text);
        if name.is_empty() {
            name = tree.at(tab, "aria-label");
        }
        let panel = *by_id.get(tree.at(tab, "aria-controls"))?;
        if name.is_empty() || !names.insert(name.to_string()) {
            return None;
        }
        panels.push((name.to_string(), panel));
        if tree.attr(tab, "aria-selected") == Some("true") && tree.boxed(panel) {
            selected.push((name.to_string(), panel));
        }
    }
    if selected.len() != 1 {
        return None;
    }
    let (chosen, panel) = selected.remove(0);
    let shown = example(tree, panel);
    (!shown.is_empty()).then(|| ((names, chosen, shown), panels))
}

/// Match both ways: shared labels and an identical selected example must be unique.
pub fn served_tabs(tree: &mut Tree, root: Id, parents: &Parents, missing: &HashSet<Id>) -> R<Dict<Id, Id>> {
    let mut result = Dict::default();
    if missing.is_empty() {
        return Ok(result);
    }
    let mut rendered: HashMap<Signature, Option<Group>> = HashMap::new();
    let tablists: BTreeSet<Id> = parents.values().copied().filter(|n| tree.attr(*n, "role") == Some("tablist")).collect();
    for tablist in tablists {
        if let Some(&wrapper) = parents.get(&tablist)
            && let Some((signature, panels)) = dom_group(tree, tablist, wrapper)
        {
            let held = if rendered.contains_key(&signature) { None } else { Some(panels) };
            rendered.insert(signature, held);
        }
    }
    let wanted: HashMap<Signature, Group> = rendered
        .into_iter()
        .filter_map(|(key, group)| group.map(|g| (key, g)))
        .filter(|(_, g)| g.iter().any(|p| missing.contains(&p.1)))
        .collect();
    if wanted.is_empty() {
        return Ok(result);
    }
    let mut rows = Rows::default();
    for (ident, row) in records(tree, root, Some(4 * 1024 * 1024), false, true)? {
        rows.insert(ident, row);
    }
    let mut reader = Reader::new(&rows);
    let mut matches: Dict<Signature, Option<usize>> = Dict::default();
    let mut groups: Vec<Group> = vec![];
    for (_, row) in rows.iter() {
        let value = match row {
            Row::Json(j) => Value::Json(j),
            Row::Literal(s) => Value::Literal(s),
        };
        let group = served_group(tree, value, &mut reader)?;
        let labels: BTreeSet<String> = group.iter().map(|g| g.0.clone()).collect();
        for (name, panel) in &group {
            let signature = (labels.clone(), name.clone(), example(tree, *panel));
            if wanted.contains_key(&signature) {
                let held = if matches.has(&signature) { None } else { Some(groups.len()) };
                matches.insert(signature, held);
            }
        }
        groups.push(group);
    }
    for (key, source) in matches.iter() {
        let (Some(source), Some(panels)) = (source, wanted.get(key)) else { continue };
        let source = &groups[*source];
        for (name, panel) in panels {
            let Some(&(_, body)) = source.iter().find(|s| s.0 == *name) else { continue };
            if missing.contains(panel) && !example(tree, body).is_empty() {
                let kids = tree.kids(body).to_vec();
                let made = caption(tree, *panel, name, &kids);
                result.insert(*panel, made);
            }
        }
    }
    Ok(result)
}
