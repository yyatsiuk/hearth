//! The page tree and the content tree, in one table that only grows.
//!
//! An `Id` is what the object itself is in Python: `a is b` is `a == b`, `id(node)` is the `Id`, and a pass that changes
//! nothing below a node returns the same `Id`. Nothing is edited in place; `replace` and `with_kids` append a new node.
use crate::names::{NAMES, t};
use crate::py::{self, space};
use std::collections::HashMap;

/// A node.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug)]
pub struct Id(pub u32);
/// A piece of the tree's text: start and length in bytes.
pub type S = (u32, u32);
const NONE: u32 = u32::MAX;

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}
/// Which Python class the node is.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Kind {
    /// `snapshot.page.Node`
    #[default]
    Dom,
    /// `content.ContentNode` itself (an HTML fragment)
    Plain,
    Inline,
    Block,
    /// `markdown_scripts.ScriptDelimiter`, an `Inline`
    Script,
}
/// `SubtreeStats`: counts of characters.
#[derive(Clone, Copy, Default, PartialEq, Debug)]
pub struct Stats {
    pub chars: u32,
    pub leading: u32,
    pub trailing: u32,
    pub anchors: u32,
    pub anchor_chars: u32,
    pub nodes: u32,
}
impl Stats {
    pub fn stripped(&self) -> u32 {
        self.chars.saturating_sub(self.leading + self.trailing)
    }
}
#[derive(Clone, Copy)]
struct Node {
    tag: u16,
    kind: Kind,
    shadow: bool,
    seen: bool,
    rect: u32,
    more: u32,
    text: S,
    attrs: S,
    styles: S,
    kids: S,
    stats: Stats,
}
/// What few nodes have.
#[derive(Clone, Default, PartialEq, Debug)]
pub struct More {
    pub frame_url: Option<String>,
    pub backend: Option<i64>,
    pub input: Option<String>,
}
/// What `replace` changes; the rest stays. `Change { tag: Some("p"), ..Default::default() }`.
#[derive(Default)]
pub struct Change<'a> {
    pub tag: Option<&'a str>,
    pub kind: Option<Kind>,
    pub text: Option<String>,
    pub attrs: Option<Vec<(String, String)>>,
    pub styles: Option<Vec<(String, String)>>,
    pub kids: Option<Vec<Id>>,
    pub rect: Option<Option<Rect>>,
    pub seen: Option<bool>,
}
#[derive(Default)]
pub struct Tree {
    buf: String,
    nodes: Vec<Node>,
    kids: Vec<Id>,
    pairs: Vec<(S, S)>,
    rects: Vec<Rect>,
    more: Vec<More>,
    names: Vec<String>,
    ids: HashMap<String, u16>,
}
/// How far the tables reach: `Tree::back_to` drops what a case added.
#[derive(Clone, Copy)]
pub struct Mark([usize; 6]);

impl Tree {
    pub fn new() -> Tree {
        Tree { ids: NAMES.iter().enumerate().map(|(i, n)| (n.to_string(), i as u16)).collect(), ..Tree::default() }
    }
    pub fn len(&self) -> usize {
        self.nodes.len()
    }
    pub fn is_empty(&self) -> bool {
        self.nodes.is_empty()
    }
    pub fn mark(&self) -> Mark {
        Mark([self.buf.len(), self.nodes.len(), self.kids.len(), self.pairs.len(), self.rects.len(), self.more.len()])
    }
    pub fn back_to(&mut self, m: Mark) {
        self.buf.truncate(m.0[0]);
        self.nodes.truncate(m.0[1]);
        self.kids.truncate(m.0[2]);
        self.pairs.truncate(m.0[3]);
        self.rects.truncate(m.0[4]);
        self.more.truncate(m.0[5]);
    }

    // --- reading ---------------------------------------------------------------------------------
    fn node(&self, n: Id) -> &Node {
        &self.nodes[n.0 as usize]
    }
    fn s(&self, s: S) -> &str {
        &self.buf[s.0 as usize..(s.0 + s.1) as usize]
    }
    fn list(&self, s: S) -> &[(S, S)] {
        &self.pairs[s.0 as usize..(s.0 + s.1) as usize]
    }
    pub fn tag(&self, n: Id) -> u16 {
        self.node(n).tag
    }
    pub fn name(&self, n: Id) -> &str {
        self.name_of(self.tag(n))
    }
    pub fn name_of(&self, tag: u16) -> &str {
        NAMES.get(tag as usize).copied().unwrap_or_else(|| &self.names[tag as usize - NAMES.len()])
    }
    /// The number of a tag name.
    pub fn tag_of(&mut self, name: &str) -> u16 {
        if let Some(tag) = self.ids.get(name) {
            return *tag;
        }
        let tag = (NAMES.len() + self.names.len()) as u16;
        self.names.push(name.into());
        self.ids.insert(name.into(), tag);
        tag
    }
    pub fn kind(&self, n: Id) -> Kind {
        self.node(n).kind
    }
    /// `isinstance(node, Block)`.
    pub fn is_block(&self, n: Id) -> bool {
        self.kind(n) == Kind::Block
    }
    pub fn text(&self, n: Id) -> &str {
        self.s(self.node(n).text)
    }
    pub fn kids(&self, n: Id) -> &[Id] {
        let k = self.node(n).kids;
        &self.kids[k.0 as usize..(k.0 + k.1) as usize]
    }
    pub fn attrs(&self, n: Id) -> impl ExactSizeIterator<Item = (&str, &str)> {
        self.list(self.node(n).attrs).iter().map(|&(k, v)| (self.s(k), self.s(v)))
    }
    /// `node.attrs.get(name)`.
    pub fn attr(&self, n: Id, name: &str) -> Option<&str> {
        self.attrs(n).find(|a| a.0 == name).map(|a| a.1)
    }
    /// `node.attrs.get(name, "")`.
    pub fn at(&self, n: Id, name: &str) -> &str {
        self.attr(n, name).unwrap_or("")
    }
    pub fn has(&self, n: Id, name: &str) -> bool {
        self.attr(n, name).is_some()
    }
    pub fn styles(&self, n: Id) -> impl ExactSizeIterator<Item = (&str, &str)> {
        self.list(self.node(n).styles).iter().map(|&(k, v)| (self.s(k), self.s(v)))
    }
    /// `node.styles.get(name)`.
    pub fn style(&self, n: Id, name: &str) -> Option<&str> {
        self.styles(n).find(|a| a.0 == name).map(|a| a.1)
    }
    pub fn rect(&self, n: Id) -> Option<Rect> {
        self.rects.get(self.node(n).rect as usize).copied()
    }
    /// `node.rect is not None`.
    pub fn boxed(&self, n: Id) -> bool {
        self.node(n).rect != NONE
    }
    pub fn seen(&self, n: Id) -> bool {
        self.node(n).seen
    }
    pub fn shadow(&self, n: Id) -> bool {
        self.node(n).shadow
    }
    pub fn more(&self, n: Id) -> Option<&More> {
        self.more.get(self.node(n).more as usize)
    }
    pub fn frame_url(&self, n: Id) -> Option<&str> {
        self.more(n)?.frame_url.as_deref()
    }
    pub fn input(&self, n: Id) -> Option<&str> {
        self.more(n)?.input.as_deref()
    }
    pub fn backend(&self, n: Id) -> Option<i64> {
        self.more(n)?.backend
    }
    /// `subtree_stats(node)`, counted when the node was made.
    pub fn stats(&self, n: Id) -> Stats {
        self.node(n).stats
    }
    /// `walk(node)`: the node and everything below it, in document order.
    pub fn walk(&self, n: Id) -> Walk<'_> {
        Walk { tree: self, stack: vec![n] }
    }
    /// `walk`, collected, for a loop that adds nodes.
    pub fn all(&self, n: Id) -> Vec<Id> {
        self.walk(n).collect()
    }
    /// `dom.text_content(node)`, `content.plain(node)`.
    pub fn text_content(&self, n: Id) -> String {
        let mut out = String::new();
        self.text_into(n, &mut out);
        out
    }
    pub fn text_into(&self, n: Id, out: &mut String) {
        for k in self.walk(n) {
            out.push_str(self.text(k));
        }
    }

    // --- adding ----------------------------------------------------------------------------------
    fn keep(&mut self, s: &str) -> S {
        let at = self.buf.len() as u32;
        self.buf.push_str(s);
        (at, s.len() as u32)
    }
    fn keep_pairs<K: AsRef<str>, V: AsRef<str>>(&mut self, held: &[(K, V)]) -> S {
        let made: Vec<(S, S)> = held.iter().map(|(k, v)| (self.keep(k.as_ref()), self.keep(v.as_ref()))).collect();
        self.pairs.extend(made);
        (self.pairs.len() as u32 - held.len() as u32, held.len() as u32)
    }
    fn keep_kids(&mut self, kids: &[Id]) -> S {
        self.kids.extend_from_slice(kids);
        (self.kids.len() as u32 - kids.len() as u32, kids.len() as u32)
    }
    fn push(&mut self, mut node: Node) -> Id {
        node.stats = self.count(node.tag, node.text, node.kids);
        self.nodes.push(node);
        Id(self.nodes.len() as u32 - 1)
    }
    fn count(&self, tag: u16, text: S, kids: S) -> Stats {
        let text = self.s(text);
        let mut s = Stats { nodes: 1, ..Stats::default() };
        if !text.is_empty() {
            let size = |t: &str| py::chars(t) as u32;
            s.chars = size(text);
            s.leading = s.chars - size(text.trim_start_matches(space));
            s.trailing = s.chars - size(text.trim_end_matches(space));
        }
        for k in &self.kids[kids.0 as usize..(kids.0 + kids.1) as usize] {
            let c = self.node(*k).stats;
            if s.leading == s.chars {
                s.leading += c.leading;
            }
            s.trailing = if c.trailing == c.chars { s.trailing + c.chars } else { c.trailing };
            s.chars += c.chars;
            s.anchors += c.anchors;
            s.anchor_chars += c.anchor_chars;
            s.nodes += c.nodes;
        }
        if tag == t::A {
            s.anchors += 1;
            s.anchor_chars += s.chars;
        }
        s
    }
    /// A new node of any kind, without a box.
    pub fn make<K: AsRef<str>, V: AsRef<str>>(&mut self, kind: Kind, tag: &str, text: &str, attrs: &[(K, V)], kids: &[Id]) -> Id {
        let node = Node {
            tag: self.tag_of(tag),
            kind,
            shadow: false,
            seen: false,
            rect: NONE,
            more: NONE,
            text: self.keep(text),
            attrs: self.keep_pairs(attrs),
            styles: (0, 0),
            kids: self.keep_kids(kids),
            stats: Stats::default(),
        };
        self.push(node)
    }
    /// `Node(tag)`, `Inline(tag, children=kids)`, ...
    pub fn element(&mut self, kind: Kind, tag: &str, kids: &[Id]) -> Id {
        self.make::<&str, &str>(kind, tag, "", &[], kids)
    }
    /// `Inline("#text", text)`, or a text node of the page with a box.
    pub fn text_node(&mut self, kind: Kind, text: &str, rect: Option<Rect>) -> Id {
        let n = self.make::<&str, &str>(kind, "#text", text, &[], &[]);
        if let Some(r) = rect {
            self.nodes[n.0 as usize].rect = self.rects.len() as u32;
            self.rects.push(r);
        }
        n
    }
    /// `dataclasses.replace(node, ...)`: always a new node, as in Python.
    pub fn replace(&mut self, n: Id, change: Change) -> Id {
        let mut node = *self.node(n);
        if let Some(tag) = change.tag {
            node.tag = self.tag_of(tag);
        }
        if let Some(text) = change.text {
            node.text = self.keep(&text);
        }
        if let Some(attrs) = change.attrs {
            node.attrs = self.keep_pairs(&attrs);
        }
        if let Some(styles) = change.styles {
            node.styles = self.keep_pairs(&styles);
        }
        if let Some(kids) = change.kids {
            node.kids = self.keep_kids(&kids);
        }
        if let Some(rect) = change.rect {
            node.rect = rect.map_or(NONE, |r| {
                self.rects.push(r);
                self.rects.len() as u32 - 1
            });
        }
        node.kind = change.kind.unwrap_or(node.kind);
        node.seen = change.seen.unwrap_or(node.seen);
        self.push(node)
    }
    /// `dom.with_children(node, kids)`: the node itself when `kids` are the very same nodes.
    pub fn with_kids(&mut self, n: Id, kids: &[Id]) -> Id {
        if self.kids(n) == kids {
            return n;
        }
        self.replace(n, Change { kids: Some(kids.to_vec()), ..Change::default() })
    }
    /// The attributes as owned pairs, to change some and give them to `replace`.
    pub fn attr_pairs(&self, n: Id) -> Vec<(String, String)> {
        self.attrs(n).map(|(k, v)| (k.to_string(), v.to_string())).collect()
    }
    /// `replace(node, attrs={**node.attrs, name: value})`: a name that is there keeps its place.
    pub fn with_attr(&mut self, n: Id, name: &str, value: &str) -> Id {
        let mut attrs = self.attr_pairs(n);
        set(&mut attrs, name, value);
        self.replace(n, Change { attrs: Some(attrs), ..Change::default() })
    }
    pub fn set_more(&mut self, n: Id, more: More) {
        self.nodes[n.0 as usize].more = self.more.len() as u32;
        self.more.push(more);
    }
    /// For the readers of the serial form: a page node with everything it has.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn load(&mut self, kind: Kind, tag: &str, text: &str, attrs: &[(&str, &str)], styles: &[(&str, &str)], kids: &[Id], rect: Option<Rect>, shadow: bool, seen: bool, more: More) -> Id {
        let n = self.make(kind, tag, text, attrs, kids);
        let styles = self.keep_pairs(styles);
        let rect = rect.map_or(NONE, |r| {
            self.rects.push(r);
            self.rects.len() as u32 - 1
        });
        let node = &mut self.nodes[n.0 as usize];
        (node.styles, node.rect, node.shadow, node.seen) = (styles, rect, shadow, seen);
        if more != More::default() {
            self.set_more(n, more);
        }
        n
    }
}
/// `held[name] = value` in a dict of strings.
pub fn set(held: &mut Vec<(String, String)>, name: &str, value: &str) {
    match held.iter_mut().find(|a| a.0 == name) {
        Some(a) => a.1 = value.into(),
        None => held.push((name.into(), value.into())),
    }
}
pub struct Walk<'a> {
    tree: &'a Tree,
    stack: Vec<Id>,
}
impl Iterator for Walk<'_> {
    type Item = Id;
    fn next(&mut self) -> Option<Id> {
        let n = self.stack.pop()?;
        self.stack.extend(self.tree.kids(n).iter().rev());
        Some(n)
    }
}
