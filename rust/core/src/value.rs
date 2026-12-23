//! Any Python value a recorded case can hold, and how two of them are compared.
use crate::py;
use crate::tree::{Kind, Id, Tree};

#[derive(Clone, Debug)]
pub enum V {
    None,
    Bool(bool),
    Int(i64),
    /// An integer too long for 64 bits.
    Long(String),
    Float(f64),
    Str(String),
    Bytes(Vec<u8>),
    /// A tuple or a list.
    List(Vec<V>),
    /// Compared without order.
    Set(Vec<V>),
    Map(Vec<(V, V)>),
    Node(Id),
    /// A dataclass, a model, a date: its name and fields.
    Rec(String, Vec<(String, V)>),
    /// A function that was handed in: what it answered to what.
    Answers(Vec<(V, V)>),
    /// The function raised this.
    Raise(String),
}
static NOTHING: V = V::None;

impl V {
    /// A field of a record; fails loudly when the recording does not have it.
    pub fn get(&self, name: &str) -> &V {
        match self {
            V::Rec(kind, held) => &held.iter().find(|f| f.0 == name).unwrap_or_else(|| panic!("{kind} has no {name}")).1,
            other => panic!("no field {name} in {other:?}"),
        }
    }
    /// A value of a map under a text key.
    pub fn key(&self, name: &str) -> &V {
        let V::Map(held) = self else { panic!("not a map") };
        held.iter().find(|(k, _)| matches!(k, V::Str(s) if s == name)).map_or(&NOTHING, |f| &f.1)
    }
    pub fn is_none(&self) -> bool {
        matches!(self, V::None)
    }
    pub fn node(&self) -> Id {
        self.opt_node().expect("a node")
    }
    pub fn opt_node(&self) -> Option<Id> {
        if let V::Node(n) = self { Some(*n) } else { None }
    }
    pub fn str(&self) -> &str {
        self.opt_str().expect("a text")
    }
    pub fn opt_str(&self) -> Option<&str> {
        if let V::Str(s) = self { Some(s) } else { None }
    }
    pub fn bool(&self) -> bool {
        if let V::Bool(b) = self { *b } else { panic!("not a bool: {self:?}") }
    }
    pub fn int(&self) -> i64 {
        if let V::Int(n) = self { *n } else { panic!("not an int: {self:?}") }
    }
    pub fn float(&self) -> f64 {
        match self {
            V::Float(x) => *x,
            V::Int(n) => *n as f64,
            _ => panic!("not a number: {self:?}"),
        }
    }
    /// The items of a tuple, list or set.
    pub fn list(&self) -> &[V] {
        match self {
            V::List(l) | V::Set(l) => l,
            _ => panic!("not a list: {self:?}"),
        }
    }
    pub fn nodes(&self) -> Vec<Id> {
        self.list().iter().map(V::node).collect()
    }
    pub fn strs(&self) -> Vec<&str> {
        self.list().iter().map(V::str).collect()
    }
    /// The pairs of a dict of texts, in order.
    pub fn pairs(&self) -> Vec<(&str, &str)> {
        let V::Map(held) = self else { panic!("not a map") };
        held.iter().map(|(k, v)| (k.str(), v.str())).collect()
    }
    /// What a handed-in function answered to `given`.
    pub fn answer(&self, given: &[V]) -> &V {
        let V::Answers(held) = self else { panic!("not a function") };
        let same = |k: &V| k.list().len() == given.len() && k.list().iter().zip(given).all(|(a, b)| plain_equal(a, b));
        &held.iter().find(|(k, _)| same(k)).unwrap_or_else(|| panic!("Python never asked this of the handed-in function")).1
    }
    pub fn rec(name: &str, held: Vec<(&str, V)>) -> V {
        V::Rec(name.into(), held.into_iter().map(|(k, v)| (k.to_string(), v)).collect())
    }
}
fn plain_equal(a: &V, b: &V) -> bool {
    match (a, b) {
        (V::None, V::None) => true,
        (V::Bool(a), V::Bool(b)) => a == b,
        (V::Int(a), V::Int(b)) => a == b,
        (V::Str(a), V::Str(b)) => a == b,
        (V::Node(a), V::Node(b)) => a == b,
        (V::List(a), V::List(b)) => a.len() == b.len() && a.iter().zip(b).all(|(a, b)| plain_equal(a, b)),
        _ => false,
    }
}

macro_rules! from { ($($t:ty: $v:ident => $e:expr;)*) => { $(impl From<$t> for V { fn from($v: $t) -> V { $e } })* } }
from! {
    bool: v => V::Bool(v);
    i64: v => V::Int(v);
    i32: v => V::Int(v.into());
    u32: v => V::Int(v.into());
    usize: v => V::Int(v as i64);
    f64: v => V::Float(v);
    &str: v => V::Str(v.into());
    String: v => V::Str(v);
    std::borrow::Cow<'_, str>: v => V::Str(v.into_owned());
    Id: v => V::Node(v);
    (): _v => V::None;
}
impl<T: Into<V>> From<Option<T>> for V {
    fn from(v: Option<T>) -> V {
        v.map_or(V::None, Into::into)
    }
}
impl<T: Into<V>> From<Vec<T>> for V {
    fn from(v: Vec<T>) -> V {
        V::List(v.into_iter().map(Into::into).collect())
    }
}
impl<A: Into<V>, B: Into<V>> From<(A, B)> for V {
    fn from(v: (A, B)) -> V {
        V::List(vec![v.0.into(), v.1.into()])
    }
}
impl<A: Into<V>, B: Into<V>, C: Into<V>> From<(A, B, C)> for V {
    fn from(v: (A, B, C)) -> V {
        V::List(vec![v.0.into(), v.1.into(), v.2.into()])
    }
}
impl<A: Into<V>, B: Into<V>, C: Into<V>, D: Into<V>> From<(A, B, C, D)> for V {
    fn from(v: (A, B, C, D)) -> V {
        V::List(vec![v.0.into(), v.1.into(), v.2.into(), v.3.into()])
    }
}

/// The first place where two values differ.
pub struct Difference {
    /// `[0].kids[3].attrs["class"]`
    pub path: String,
    pub python: String,
    pub rust: String,
}
/// Compares what Rust gave with what Python gave. `open` shows the text; otherwise letters become `x` and digits `9`.
pub struct Compare<'a> {
    pub tree: &'a Tree,
    pub open: bool,
}
type Same = Result<(), Difference>;

impl Compare<'_> {
    fn differ<T>(&self, path: &str, python: impl Into<String>, rust: impl Into<String>) -> Result<T, Difference> {
        Err(Difference { path: path.into(), python: python.into(), rust: rust.into() })
    }
    /// Text as it may be shown. Markup that rules look at (class names, roles) is no page text and stays readable.
    fn veil(&self, path: &str, s: &str) -> String {
        const MARKUP: &[&str] = &["class", "id", "role", "type", "itemprop", "itemtype", "itemscope", "rel", "property", "style", "hidden", "aria-hidden", "aria-expanded", "aria-modal"];
        let name = path.rsplit_once("[\"").map_or("", |x| x.1.trim_end_matches("\"]"));
        if self.open || MARKUP.contains(&name) || path.contains(".styles[") {
            return s.to_string();
        }
        s.chars().map(|c| if py::digit(c) { '9' } else if c.is_ascii_uppercase() { 'X' } else if c.is_ascii_lowercase() { 'x' } else if py::alnum(c) { 'ж' } else { c }).collect()
    }
    pub fn text(&self, path: &str, python: &str, rust: &str) -> Same {
        if python == rust {
            return Ok(());
        }
        let at = python.chars().zip(rust.chars()).take_while(|(a, b)| a == b).count();
        let show = |s: &str| {
            let from = at.saturating_sub(30);
            let codes: Vec<String> = py::cut(s, at, at + 3).chars().map(|c| format!("U+{:04X}", c as u32)).collect();
            format!("{:?} at {at} of {} ({})", self.veil(path, py::cut(s, from, at + 40)), py::chars(s), codes.join(" "))
        };
        self.differ(path, show(python), show(rust))
    }
    fn pairs(&self, path: &str, python: Vec<(&str, &str)>, rust: Vec<(&str, &str)>) -> Same {
        let keys = |p: &[(&str, &str)]| p.iter().map(|a| a.0).collect::<Vec<_>>().join(" ");
        if keys(&python) != keys(&rust) {
            return self.differ(path, keys(&python), keys(&rust));
        }
        python.iter().zip(&rust).try_for_each(|(a, b)| self.text(&format!("{path}[{:?}]", a.0), a.1, b.1))
    }
    pub fn nodes(&self, path: &str, python: Id, rust: Id) -> Same {
        if python == rust {
            return Ok(());
        }
        let t = self.tree;
        if t.name(python) != t.name(rust) || t.kind(python) != t.kind(rust) {
            return self.differ(path, format!("<{}> {:?}", t.name(python), t.kind(python)), format!("<{}> {:?}", t.name(rust), t.kind(rust)));
        }
        let path = &format!("{path}<{}>", t.name(python));
        self.text(&format!("{path}.text"), t.text(python), t.text(rust))?;
        // `distiller._content` writes a node's box into these two as text. Python writes a whole number as "1200" when a unit test (or
        // `code.lines._newline`) made the box of whole numbers, Rust always "1200.0"; every reader turns them into numbers again or drops them.
        let boxed = |k: &str| t.kind(python) != Kind::Dom && matches!(k, "rendered-width" | "rendered-height");
        let same = |a: &str, b: &str| matches!((a.parse::<f64>(), b.parse::<f64>()), (Ok(a), Ok(b)) if a == b);
        let theirs = t.attrs(rust).map(|(k, v)| (k, t.attrs(python).find(|x| x.0 == k && boxed(k) && same(x.1, v)).map_or(v, |x| x.1)));
        self.pairs(&format!("{path}.attrs"), t.attrs(python).collect(), theirs.collect())?;
        self.pairs(&format!("{path}.styles"), t.styles(python).collect(), t.styles(rust).collect())?;
        let rest = |n: Id| format!("box {:?} seen {} shadow {} {:?}", t.rect(n), t.seen(n), t.shadow(n), t.more(n).cloned().unwrap_or_default());
        if rest(python) != rest(rust) {
            return self.differ(path, rest(python), rest(rust));
        }
        let (a, b) = (t.kids(python), t.kids(rust));
        let names = |k: &[Id]| format!("{} children: {}", k.len(), k.iter().map(|n| t.name(*n)).collect::<Vec<_>>().join(" "));
        // The first child that differs says more than two counts.
        for (i, (x, y)) in a.iter().zip(b).enumerate() {
            if a.len() != b.len() && (t.name(*x) != t.name(*y) || t.stats(*x) != t.stats(*y)) {
                return self.differ(&format!("{path}.kids[{i}]"), names(a), names(b));
            }
            self.nodes(&format!("{path}.kids[{i}]"), *x, *y)?;
        }
        if a.len() != b.len() { self.differ(path, names(a), names(b)) } else { Ok(()) }
    }
    pub fn values(&self, path: &str, python: &V, rust: &V) -> Same {
        let list = |a: &[V], b: &[V]| {
            if a.len() != b.len() {
                let first = a.iter().zip(b).enumerate().find_map(|(i, (x, y))| self.values(&format!("{path}[{i}]"), x, y).err());
                let more = first.map_or(String::new(), |d| format!("; first at {}: {}", d.path, d.python));
                return self.differ(path, format!("{} items{more}", a.len()), format!("{} items", b.len()));
            }
            a.iter().zip(b).enumerate().try_for_each(|(i, (x, y))| self.values(&format!("{path}[{i}]"), x, y))
        };
        match (python, rust) {
            (V::Node(a), V::Node(b)) => self.nodes(path, *a, *b),
            (V::Str(a), V::Str(b)) => self.text(path, a, b),
            (V::List(a), V::List(b)) => list(a, b),
            (V::Set(a), V::Set(b) | V::List(b)) => match a.iter().find(|x| !b.iter().any(|y| self.values("", x, y).is_ok())) {
                None if a.len() == b.len() => Ok(()),
                None => self.differ(path, format!("a set of {}", a.len()), format!("a set of {}", b.len())),
                Some(x) => self.differ(path, format!("holds {}", self.show(x)), "does not"),
            },
            (V::Map(a), V::Map(b)) => {
                // `Panels.bodies`: Python fills it in part from a set of addresses and only looks up in it, so its order says nothing.
                let by_node = |m: &[(V, V)]| {
                    let mut m = m.to_vec();
                    m.sort_by_key(|x| x.0.opt_node());
                    m
                };
                let sorted = path.ends_with(".bodies").then(|| (by_node(a), by_node(b)));
                let (a, b) = sorted.as_ref().map_or((a, b), |(a, b)| (a, b));
                let keys = |m: &[(V, V)]| m.iter().map(|x| self.show(&x.0)).collect::<Vec<_>>().join(", ");
                if a.len() != b.len() || a.iter().zip(b).any(|(x, y)| self.values("", &x.0, &y.0).is_err()) {
                    return self.differ(path, format!("keys {}", keys(a)), format!("keys {}", keys(b)));
                }
                a.iter().zip(b).try_for_each(|(x, y)| self.values(&format!("{path}[{}]", self.show(&x.0)), &x.1, &y.1))
            }
            (V::Rec(n, a), V::Rec(m, b)) if n == m => a.iter().try_for_each(|(k, x)| match b.iter().find(|f| f.0 == *k) {
                // `decode_snapshot` reads the clock in Python. A port has none and leaves the time empty; the join puts the capture's time in.
                Some((_, V::Rec(_, time))) if k == "captured_at" && matches!(time.as_slice(), [(_, V::Str(iso))] if iso.is_empty()) => Ok(()),
                Some((_, y)) => self.values(&format!("{path}.{k}"), x, y),
                None => self.differ(&format!("{path}.{k}"), self.show(x), "no such field"),
            }),
            (V::Float(a), V::Float(b)) if a.to_bits() == b.to_bits() => Ok(()),
            (V::Bytes(a), V::Bytes(b)) if a == b => Ok(()),
            (V::Long(a) | V::Raise(a), V::Long(b) | V::Raise(b)) if a == b => Ok(()),
            (a, b) if plain_equal(a, b) => Ok(()),
            (a, b) => self.differ(path, self.show(a), self.show(b)),
        }
    }
    fn show(&self, v: &V) -> String {
        match v {
            V::Str(s) => format!("{:?}", self.veil("", py::head(s, 60))),
            V::Node(n) => format!("<{}> #{}", self.tree.name(*n), n.0),
            V::List(l) | V::Set(l) => format!("{} items", l.len()),
            V::Map(m) => format!("a map of {}", m.len()),
            V::Rec(n, _) => n.clone(),
            other => format!("{other:?}"),
        }
    }    /// A value over several lines, trees indented.
    pub fn outline(&self, v: &V, depth: usize) -> String {
        let pad = "  ".repeat(depth);
        match v {
            V::Node(n) => self.tree_outline(*n, depth),
            V::Rec(name, held) => {
                let parts: String = held.iter().map(|(k, v)| format!("{pad}{k}:\n{}", self.outline(v, depth + 1))).collect();
                format!("{pad}{name}\n{parts}")
            }
            V::List(l) | V::Set(l) if !l.is_empty() => format!("{pad}{} items\n{}", l.len(), l.iter().map(|v| self.outline(v, depth + 1)).collect::<String>()),
            V::Map(m) if !m.is_empty() => m.iter().map(|(k, v)| format!("{pad}{} =>\n{}", self.show(k), self.outline(v, depth + 1))).collect(),
            V::Str(s) => format!("{pad}{:?}\n", self.veil("", s)),
            other => format!("{pad}{}\n", self.show(other)),
        }
    }
    fn tree_outline(&self, n: Id, depth: usize) -> String {
        let t = self.tree;
        let pairs = |held: Vec<(&str, &str)>, what: &str| -> String { held.iter().map(|(k, v)| format!(" {k}={:?}", self.veil(&format!(".{what}[\"{k}\"]"), v))).collect() };
        let size = t.rect(n).map_or(String::new(), |r| format!(" [{}x{} at {},{}]", r.w, r.h, r.x, r.y));
        let style = if t.styles(n).len() > 0 { format!(" {{{} }}", pairs(t.styles(n).collect(), "styles")) } else { String::new() };
        let text = if t.text(n).is_empty() { String::new() } else { format!(" {:?}", self.veil("", t.text(n))) };
        let mut out = format!("{}#{} <{}{}>{style}{size}{text}\n", "  ".repeat(depth), n.0, t.name(n), pairs(t.attrs(n).collect(), "attrs"));
        for k in t.kids(n) {
            out += &self.tree_outline(*k, depth + 1);
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn same(kind: Kind, name: &str, python: &str, rust: &str) -> bool {
        let mut t = Tree::new();
        let a = t.make::<&str, &str>(kind, "p", "", &[(name, python)], &[]);
        let b = t.make::<&str, &str>(kind, "p", "", &[(name, rust)], &[]);
        Compare { tree: &t, open: true }.values("", &V::Node(a), &V::Node(b)).is_ok()
    }
    #[test]
    fn the_text_of_a_box_is_compared_as_a_number() {
        assert!(same(Kind::Inline, "rendered-width", "1200", "1200.0"));
        assert!(same(Kind::Block, "rendered-height", "0", "0.0"));
    }
    #[test]
    fn every_other_whole_number_still_differs_from_a_float() {
        assert!(!same(Kind::Inline, "rendered-width", "1200", "1200.5"));
        assert!(!same(Kind::Inline, "width", "1200", "1200.0"));
        assert!(!same(Kind::Dom, "rendered-width", "1200", "1200.0"));
        let t = Tree::new();
        assert!(Compare { tree: &t, open: true }.values("", &V::Int(1200), &V::Float(1200.0)).is_err());
    }
}
