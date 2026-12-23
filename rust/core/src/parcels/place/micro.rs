//! `engine.extract.place.micro`: a place written as microdata.
use super::text::DEEPEST;
use crate::data::place_micro::MOVED;
use crate::fail::{Fail, R};
use crate::joint::json::J;
use crate::joint::product_data::micro_item;
use crate::py;
use crate::tree::{Change, Id, Tree};
use std::collections::{HashMap, HashSet};

fn has_prop(tree: &Tree, n: Id, name: &str) -> bool {
    py::split(tree.at(n, "itemprop")).any(|p| p == name)
}

pub fn departments(tree: &Tree, scope: Id) -> Vec<Id> {
    tree.walk(scope).filter(|&n| n != scope && tree.has(n, "itemscope") && has_prop(tree, n, "department")).collect()
}

/// Property elements whose nearest enclosing scope is this one.
pub fn own_props(tree: &Tree, scope: Id) -> Vec<Id> {
    let mut found = vec![];
    let mut pending: Vec<Id> = tree.kids(scope).iter().rev().copied().collect();
    while let Some(n) = pending.pop() {
        if !tree.at(n, "itemprop").is_empty() {
            found.push(n);
        }
        if !tree.has(n, "itemscope") {
            pending.extend(tree.kids(n).iter().rev());
        }
    }
    found
}

/// For each department, the largest container below the scope holding only it.
pub fn sections(tree: &Tree, scope: Id, departments: &[Id]) -> HashMap<Id, Id> {
    let walked: Vec<Id> = tree.walk(scope).collect();
    let mut parents = HashMap::new();
    for &n in &walked {
        for &child in tree.kids(n) {
            parents.insert(child, n);
        }
    }
    let wanted: HashSet<Id> = departments.iter().copied().collect();
    let mut holds: HashMap<Id, usize> = HashMap::new();
    for &n in walked.iter().rev() {
        // children before their parents
        let below: usize = tree.kids(n).iter().map(|c| holds.get(c).copied().unwrap_or(0)).sum();
        holds.insert(n, usize::from(wanted.contains(&n)) + below);
    }
    departments
        .iter()
        .map(|&department| {
            let mut section = department;
            while let Some(&up) = parents.get(&section) {
                if up == scope || holds.get(&up) != Some(&1) {
                    break;
                }
                section = up;
            }
            (department, section)
        })
        .collect()
}

pub fn readable_time(tree: &mut Tree, n: Id) -> Id {
    if tree.name(n) != "time" || tree.attr(n, "datetime").unwrap_or("x0").chars().any(py::digit) {
        return n;
    }
    let attrs = tree.attr_pairs(n).into_iter().filter(|a| a.0 != "datetime").collect();
    tree.replace(n, Change { attrs: Some(attrs), ..Default::default() })
}

fn rebuild(tree: &mut Tree, n: Id, moved: &HashMap<Id, Id>, extra: &HashMap<Id, Vec<Id>>, depth: usize) -> R<Id> {
    if depth > DEEPEST {
        return Err(Fail::Python("a page nested deeper than Python's stack"));
    }
    let mut children = vec![];
    for child in tree.kids(n).to_vec() {
        if !moved.contains_key(&child) {
            let readable = readable_time(tree, child);
            children.push(rebuild(tree, readable, moved, extra, depth + 1)?);
        }
    }
    for &held in extra.get(&n).into_iter().flatten() {
        children.push(readable_time(tree, held));
    }
    Ok(tree.with_kids(n, &children))
}

/// The scope's item, its departments' stray properties moved into them.
pub fn place_item(tree: &mut Tree, scope: Id) -> R<J> {
    let departments = departments(tree, scope);
    let (mut moved, mut extra) = (HashMap::new(), HashMap::<Id, Vec<Id>>::new());
    if !departments.is_empty() {
        let sections = sections(tree, scope, &departments);
        let props = own_props(tree, scope);
        for &department in &departments {
            let inside: HashSet<Id> = tree.walk(sections[&department]).collect();
            for &prop in &props {
                if inside.contains(&prop) && MOVED.iter().any(|name| has_prop(tree, prop, name)) && !moved.contains_key(&prop) {
                    moved.insert(prop, department);
                    extra.entry(department).or_default().push(prop);
                }
            }
        }
    }
    let made = rebuild(tree, scope, &moved, &extra, 0)?;
    Ok(micro_item(tree, made))
}
