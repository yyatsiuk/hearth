//! Parcel `panels`: tabs, folded sections and text that a page carries in its scripts.
//!
//! One module for each Python module, its functions in Python's order and under Python's names.
use crate::tree::{Id, Tree};
use std::collections::HashMap;
use std::hash::Hash;

mod call;
pub mod collapsed_panels;
pub mod disclosures;
pub mod react_stream;
pub mod served_tabs;
pub mod unread_tabs;

pub use call::call;
pub use collapsed_panels::has_following_body;

/// Python's recursion stops near a thousand frames; a deeper tree is left to it.
const DEEPEST: usize = 800;
const TOO_DEEP: crate::fail::Fail = crate::fail::Fail::Python("a tree too deep to walk by recursion");

/// A Python dict: keys stay where they first came, the last value of each is kept.
#[derive(Clone, Debug)]
pub struct Dict<K, T> {
    held: Vec<(K, T)>,
    at: HashMap<K, usize>,
}
impl<K: Clone + Eq + Hash, T> Default for Dict<K, T> {
    fn default() -> Self {
        Dict { held: vec![], at: HashMap::new() }
    }
}
impl<K: Clone + Eq + Hash, T> Dict<K, T> {
    pub fn insert(&mut self, key: K, value: T) {
        match self.at.get(&key) {
            Some(&i) => self.held[i].1 = value,
            None => {
                self.at.insert(key.clone(), self.held.len());
                self.held.push((key, value));
            }
        }
    }
    pub fn get(&self, key: &K) -> Option<&T> {
        self.at.get(key).map(|&i| &self.held[i].1)
    }
    pub fn has(&self, key: &K) -> bool {
        self.at.contains_key(key)
    }
    pub fn iter(&self) -> impl Iterator<Item = &(K, T)> {
        self.held.iter()
    }
    pub fn len(&self) -> usize {
        self.held.len()
    }
}

/// A key of `missing`: `id(node)` or the id a control names.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub enum Key {
    Node(Id),
    Ident(String),
}
pub type Missing = Dict<Key, String>;
/// `targets`: None for an id that two nodes carry.
pub type Targets = Dict<String, Option<(Id, i64)>>;
/// `parents`: child to parent.
pub type Parents = HashMap<Id, Id>;
/// `Panels.bodies`
pub type Bodies = HashMap<Id, Option<Id>>;

/// `targets.get(ident)`
fn target_of(targets: &Targets, ident: &str) -> Option<(Id, i64)> {
    targets.get(&ident.to_string()).copied().flatten()
}

/// `text_content(node)` with every run of space turned into one blank.
fn squashed(tree: &Tree, n: Id) -> String {
    crate::py::squash(&tree.text_content(n))
}

/// `Node(tag, children=(Node("#text", text=text),))`
fn captioned(tree: &mut Tree, tag: &str, text: &str) -> Id {
    let leaf = tree.text_node(crate::tree::Kind::Dom, text, None);
    tree.element(crate::tree::Kind::Dom, tag, &[leaf])
}

/// `replace(panel, children=(first, *rest))`
fn with_first(tree: &mut Tree, panel: Id, first: Id, rest: &[Id]) -> Id {
    let mut kids = vec![first];
    kids.extend_from_slice(rest);
    tree.replace(panel, crate::tree::Change { kids: Some(kids), ..Default::default() })
}
