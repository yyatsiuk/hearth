//! For trials only (feature `trial`): a stage that is not ported yet is answered by Python in the middle of the read.
//!
//! So the join is checked on whole pages before every parcel has landed, and a new parcel at once in its real place.
//! Python holds the page's nodes under the numbers of the arena, because stages look nodes up by identity;
//! bench/by_python.py is the other side.
use crate::fail::{Fail, R};
use crate::joint::json::{J, loads};
use crate::tree::{Id, Kind, More, Rect, Tree};
use crate::value::V;
use std::cell::Cell;
use std::sync::atomic::{AtomicUsize, Ordering};

type Oracle = unsafe extern "C" fn(*const u8, usize, *mut *const u8, *mut usize);
static ORACLE: AtomicUsize = AtomicUsize::new(0);
thread_local! {
    /// How many nodes of this page Python has.
    static SENT: Cell<usize> = const { Cell::new(0) };
}

/// The command "by_python": the address of the function to ask, as eight bytes.
pub fn register(data: &[u8]) -> Result<Vec<u8>, String> {
    let address = usize::from_le_bytes(data.try_into().map_err(|_| "not an address")?);
    ORACLE.store(address, Ordering::Relaxed);
    Ok(vec![])
}
/// A new page: Python forgets the last one's nodes.
pub fn begin() {
    SENT.set(0);
}

/// Python's answer to a stage, or `None` when nobody is registered.
pub fn answer(t: &mut Tree, stage: &str, given: &V) -> Option<R<V>> {
    let address = ORACLE.load(Ordering::Relaxed);
    if address == 0 {
        return None;
    }
    let mut asked = format!("{{\"from\":{},\"stage\":", SENT.get());
    put_text(stage, &mut asked);
    asked.push_str(",\"rows\":[");
    for i in SENT.get()..t.len() {
        asked.push_str(if i > SENT.get() { "," } else { "" });
        put_node(t, Id(i as u32), &mut asked);
    }
    asked.push_str("],\"given\":");
    put(given, &mut asked);
    asked.push('}');
    let (mut place, mut size) = (std::ptr::null(), 0);
    // The address is one that Python registered for as long as the process lives; the reply stays until the next question.
    let reply = unsafe {
        std::mem::transmute::<usize, Oracle>(address)(asked.as_ptr(), asked.len(), &mut place, &mut size);
        std::slice::from_raw_parts(place, size)
    };
    let held = loads(std::str::from_utf8(reply).expect("JSON")).expect("Python's answer").expect("Python's answer is JSON");
    for row in held.get("rows").expect("rows").each() {
        load(t, row.list().expect("a row"));
    }
    SENT.set(t.len());
    Some(match value(held.get("answer").expect("an answer")) {
        V::Raise(_) => Err(Fail::Python("a stage raises an error")),
        v => Ok(v),
    })
}

fn put_text(s: &str, out: &mut String) {
    super::entry::quoted(s, out);
}
fn put_all<T>(held: impl IntoIterator<Item = T>, out: &mut String, mut one: impl FnMut(T, &mut String)) {
    out.push('[');
    for (i, x) in held.into_iter().enumerate() {
        out.push_str(if i > 0 { "," } else { "" });
        one(x, out);
    }
    out.push(']');
}
fn put_pairs<'a>(held: impl Iterator<Item = (&'a str, &'a str)>, out: &mut String) {
    put_all(held, out, |(k, v), out| {
        out.push('[');
        put_text(k, out);
        out.push(',');
        put_text(v, out);
        out.push(']');
    });
}
fn put_node(t: &Tree, n: Id, out: &mut String) {
    out.push_str(&format!("[{},", t.kind(n) as u8));
    put_text(t.name(n), out);
    out.push(',');
    put_text(t.text(n), out);
    out.push(',');
    put_pairs(t.attrs(n), out);
    out.push(',');
    put_pairs(t.styles(n), out);
    out.push_str(&t.rect(n).map_or(",null".into(), |r| format!(",[{:?},{:?},{:?},{:?}]", r.x, r.y, r.w, r.h)));
    out.push_str(&format!(",{},{},", t.shadow(n), t.seen(n)));
    for text in [t.frame_url(n), t.input(n)] {
        match text {
            None => out.push_str("null"),
            Some(s) => put_text(s, out),
        }
        out.push(',');
    }
    out.push_str(&t.backend(n).map_or("null,".into(), |b| format!("{b},")));
    put_all(t.kids(n), out, |k, out| out.push_str(&k.0.to_string()));
    out.push(']');
}
/// Python's kinds of value: plain ones as they are, the rest as an object with one key.
fn put(v: &V, out: &mut String) {
    match v {
        V::None => out.push_str("null"),
        V::Bool(b) => out.push_str(&b.to_string()),
        V::Int(n) => out.push_str(&n.to_string()),
        V::Float(x) => out.push_str(&format!("{{\"f\":\"{x:?}\"}}")),
        V::Str(s) => put_text(s, out),
        V::Node(n) => out.push_str(&format!("{{\"n\":{}}}", n.0)),
        V::List(l) | V::Set(l) => {
            out.push_str(if matches!(v, V::List(_)) { "{\"l\":" } else { "{\"s\":" });
            put_all(l, out, put);
            out.push('}');
        }
        V::Map(m) => {
            out.push_str("{\"m\":");
            put_all(m, out, |(k, v), out| {
                out.push('[');
                put(k, out);
                out.push(',');
                put(v, out);
                out.push(']');
            });
            out.push('}');
        }
        V::Rec(name, held) => {
            out.push_str("{\"r\":[");
            put_text(name, out);
            out.push(',');
            put_all(held, out, |(k, v), out| {
                out.push('[');
                put_text(k, out);
                out.push(',');
                put(v, out);
                out.push(']');
            });
            out.push_str("]}");
        }
        other => panic!("Python is not asked about {other:?}"),
    }
}

fn int(j: &J) -> i64 {
    if let J::Int(n) = j { *n } else { panic!("not a number: {j:?}") }
}
fn float(j: &J) -> f64 {
    match j {
        J::Float(x) => *x,
        J::Int(n) => *n as f64,
        J::Str(s) => s.parse().expect("a number"),
        _ => panic!("not a number: {j:?}"),
    }
}
fn pairs(j: &J) -> Vec<(&str, &str)> {
    j.each().iter().map(|p| (p.each()[0].str().unwrap(), p.each()[1].str().unwrap())).collect()
}
fn load(t: &mut Tree, row: &[J]) {
    let kind = [Kind::Dom, Kind::Plain, Kind::Inline, Kind::Block, Kind::Script][int(&row[0]) as usize];
    let rect = row[5].list().map(|r| Rect { x: float(&r[0]), y: float(&r[1]), w: float(&r[2]), h: float(&r[3]) });
    let owned = |j: &J| j.str().map(String::from);
    let more = More { frame_url: owned(&row[8]), input: owned(&row[9]), backend: matches!(row[10], J::Int(_)).then(|| int(&row[10])) };
    let kids: Vec<Id> = row[11].each().iter().map(|k| Id(int(k) as u32)).collect();
    let (tag, text) = (row[1].str().unwrap(), row[2].str().unwrap());
    t.load(kind, tag, text, &pairs(&row[3]), &pairs(&row[4]), &kids, rect, row[6].truth(), row[7].truth(), more);
}
fn value(j: &J) -> V {
    let J::Map(held) = j else {
        return match j {
            J::Null => V::None,
            J::Bool(b) => V::Bool(*b),
            J::Int(n) => V::Int(*n),
            J::Str(s) => V::Str(s.clone()),
            other => panic!("not a value: {other:?}"),
        };
    };
    let (key, inner) = &held[0];
    let all = || inner.each().iter().map(value).collect();
    match key.as_str() {
        "f" => V::Float(float(inner)),
        "n" => V::Node(Id(int(inner) as u32)),
        "l" => V::List(all()),
        "s" => V::Set(all()),
        "m" => V::Map(inner.each().iter().map(|p| (value(&p.each()[0]), value(&p.each()[1]))).collect()),
        "r" => {
            let fields = inner.each()[1].each().iter().map(|p| (p.each()[0].str().unwrap().to_string(), value(&p.each()[1]))).collect();
            V::Rec(inner.each()[0].str().unwrap().to_string(), fields)
        }
        "raise" => V::Raise(inner.str().unwrap().to_string()),
        other => panic!("no value of kind {other}"),
    }
}
