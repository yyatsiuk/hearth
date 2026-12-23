//! The two calls Python makes: a served page (`read_html`) and a Chrome capture (`read_capture`). Both take one line of
//! JSON and then bytes, and give the reply as JSON. engine/core.py is the other side.
use super::document::{Asked, from_snapshot};
use super::stages::{ask, turn};
use crate::fail::{Fail, R};
use crate::joint::json::{J, loads};
use crate::joint::snapshot_dom::flatten_dom;
use crate::page::{Options, Page};
use crate::tree::{Change, Id, Tree};
use crate::value::V;

/// How a page was asked for and what came with it, as `core.py` writes it.
struct Request<'a> {
    head: J,
    /// The bytes after the line, cut by the lengths in `head["parts"]`.
    parts: Vec<&'a [u8]>,
}
fn request(data: &[u8]) -> Result<Request<'_>, String> {
    let end = data.iter().position(|b| *b == b'\n').ok_or("no first line")?;
    let line = std::str::from_utf8(&data[..end]).map_err(|e| e.to_string())?;
    let head = loads(line).ok().flatten().ok_or("the first line is no JSON")?;
    let (mut parts, mut rest) = (vec![], &data[end + 1..]);
    for size in field(&head, "parts").each() {
        let (part, left) = rest.split_at_checked(int(size) as usize).ok_or("fewer bytes than announced")?;
        parts.push(part);
        rest = left;
    }
    Ok(Request { head, parts })
}
fn field<'a>(j: &'a J, name: &str) -> &'a J {
    j.get(name).unwrap_or(&J::Null)
}
fn int(j: &J) -> i64 {
    j.scalar().parse().unwrap_or(0)
}
fn text(j: &J, name: &str) -> String {
    field(j, name).str().unwrap_or("").to_string()
}
fn is(j: &J, name: &str) -> bool {
    field(j, name).truth()
}
fn pairs(j: &J) -> Vec<(String, String)> {
    let J::Map(held) = j else { return vec![] };
    held.iter().map(|(k, v)| (k.clone(), v.str().unwrap_or("").to_string())).collect()
}
fn number(j: &J, name: &str) -> Option<i64> {
    (!matches!(field(j, name), J::Null)).then(|| int(field(j, name)))
}
fn asked(head: &J) -> Asked {
    let options = Options { full: is(head, "full"), links: is(head, "links"), images: is(head, "images"), screenshots: is(head, "screenshots") };
    Asked { options, settle_ms: number(head, "settle_ms"), product_root: None, include_selections: is(head, "selections") }
}
fn page(head: &J, root: Id, viewport: (i64, i64), scroll: (i64, i64)) -> Page {
    Page {
        url: text(head, "url"),
        final_url: text(head, "final_url"),
        root,
        status: number(head, "status"),
        headers: pairs(field(head, "headers")),
        title: text(head, "title"),
        viewport,
        scroll,
        captured_at: text(head, "captured_at"),
        diagrams: pairs(field(head, "diagrams")),
        number_warnings: field(head, "number_warnings").each().iter().filter_map(J::str).map(Into::into).collect(),
    }
}
fn page_tree() -> Tree {
    #[cfg(feature = "trial")]
    super::by_python::begin();
    Tree::new()
}
/// "waiting" keeps its own reason, so that core.py counts it apart from pages Rust leaves to Python for good.
fn reason(why: Fail) -> String {
    match why {
        Fail::Python(why) => why.into(),
        Fail::Waiting(who) => format!("not ported: {who}"),
    }
}

/// A served page: `parts[0]` is lxml's tree as XML; `linked` in the first line holds the linked style sheets.
pub fn read_html(data: &[u8]) -> Result<Vec<u8>, String> {
    let r = request(data)?;
    let xml = r.parts.first().ok_or("no page")?;
    let t = &mut page_tree();
    let mut read = || -> R<Vec<u8>> {
        let linked = V::List(field(&r.head, "linked").each().iter().filter_map(J::str).map(V::from).collect());
        let built = ask(t, "tree: http_first_extract.build", vec![("root", V::Bytes(xml.to_vec())), ("linked", linked)])?.node();
        let root = flatten_dom(t, built);
        // Tall enough that no box sits on the page-bottom edge band.
        reply(t, &page(&r.head, root, VIEWPORT, (1280, 100_000)), asked(&r.head))
    };
    read().map_err(reason)
}

/// `PageSnapshot.viewport` when nobody says otherwise.
const VIEWPORT: (i64, i64) = (1280, 900);
/// `restore_hidden_styles` with the styles Chrome gave.
fn hide(t: &mut Tree, root: Id, hidden: &J) -> R<Id> {
    let J::Map(held) = hidden else { return Ok(root) };
    if held.is_empty() {
        return Ok(root);
    }
    let styles = |v: &J| V::Map(pairs(v).into_iter().map(|(k, v)| (k.into(), v.into())).collect());
    let values = held.iter().map(|(id, v)| (V::Int(id.parse().unwrap_or(-1)), styles(v))).collect();
    turn(t, "tree: snapshot_deferred.mark_hidden", "root", root, vec![("values", V::Map(values))])
}
fn decode(t: &mut Tree, reply: &[u8], head: &J, controls: bool) -> R<Page> {
    let map = V::Map(pairs(field(head, "headers")).into_iter().map(|(k, v)| (k.into(), v.into())).collect());
    // A frame has none of its own: `decode_snapshot`'s default.
    let viewport = field(head, "viewport").list().map_or(vec![VIEWPORT.0, VIEWPORT.1], |v| v.iter().map(int).collect());
    let given = vec![
        ("raw", V::Bytes(reply.to_vec())), ("url", text(head, "url").into()), ("final_url", text(head, "final_url").into()),
        ("http_status", number(head, "status").into()), ("headers", map), ("viewport", viewport.into()), ("read_controls", controls.into()),
    ];
    let mut made = Page::from(&ask(t, "tree: snapshot_page.decode_snapshot", given)?);
    made.captured_at = text(head, "captured_at");
    Ok(made)
}
/// A Chrome capture: `parts[0]` is the reply of DOMSnapshot.captureSnapshot, then one for each frame with a target of its own.
/// `hidden`, `seen`, `numbers` and `frames` are what `snapshot.page.capture` asked Chrome for in between.
pub fn read_capture(data: &[u8]) -> Result<Vec<u8>, String> {
    let r = request(data)?;
    let t = &mut page_tree();
    let mut read = || -> R<Vec<u8>> {
        let main = r.parts.first().ok_or(Fail::Python("a capture without a reply"))?;
        let decoded = decode(t, main, &r.head, true)?;
        let root = hide(t, decoded.root, field(&r.head, "hidden"))?;
        let seen = V::Set(field(&r.head, "seen").each().iter().map(|n| V::Int(int(n))).collect());
        let numbers = field(&r.head, "numbers").each().iter().map(|n| {
            let held = vec![("node_id", V::Int(int(field(n, "node_id")))), ("text", text(n, "text").into()), ("warning", text(n, "warning").into())];
            (V::Int(int(field(n, "node_id"))), V::rec("NumberReading", held))
        });
        let rest = vec![("identifiers", seen), ("readings", V::Map(numbers.collect())), ("observed_parent", false.into())];
        let mut roots = vec![turn(t, "tree: snapshot_page.mark_visible", "root", root, rest)?];
        let frames = field(&r.head, "frames").each();
        for (frame, reply) in frames.iter().zip(&r.parts[1..]) {
            let made = decode(t, reply, &J::Map(vec![("url".into(), field(frame, "url").clone())]), false)?;
            let root = hide(t, made.root, field(frame, "hidden"))?;
            let root = named(t, root, &text(frame, "url"));
            roots.push(root);
        }
        // The last frames first: a frame's own frames are in it before it goes into its parent.
        for at in (0..roots.len()).rev() {
            let inside = |(i, f): (usize, &J)| (int(field(f, "parent")) == at as i64).then(|| (V::Int(int(field(f, "owner"))), V::Node(roots[i + 1])));
            let children: Vec<_> = frames.iter().enumerate().filter_map(inside).collect();
            if !children.is_empty() {
                roots[at] = turn(t, "tree: snapshot_frames.attach", "root", roots[at], vec![("frames", V::Map(children))])?;
            }
        }
        let asked_page = Page { diagrams: pairs(field(&r.head, "diagrams")), ..page(&r.head, roots[0], decoded.viewport, decoded.scroll) };
        let title = if decoded.title.is_empty() { asked_page.title.clone() } else { decoded.title };
        reply(t, &Page { title, ..asked_page }, asked(&r.head))
    };
    read().map_err(reason)
}
/// `replace(root, frame_url=url)`
fn named(t: &mut Tree, root: Id, url: &str) -> Id {
    let mut more = t.more(root).cloned().unwrap_or_default();
    more.frame_url = Some(url.into());
    let made = t.replace(root, Change::default());
    t.set_more(made, more);
    made
}

pub(super) fn quoted(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
}
/// A reply's value as JSON. Only the kinds a `Document` holds.
fn write(v: &V, out: &mut String) {
    let separated = |out: &mut String, first: bool| out.push_str(if first { "" } else { "," });
    match v {
        V::None => out.push_str("null"),
        V::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        V::Int(n) => out.push_str(&n.to_string()),
        // Rust writes the shortest digits that give the number back, as JSON needs them.
        V::Float(x) => out.push_str(&format!("{x:?}")),
        V::Str(s) => quoted(s, out),
        V::List(l) => {
            out.push('[');
            l.iter().enumerate().for_each(|(i, v)| {
                separated(out, i == 0);
                write(v, out);
            });
            out.push(']');
        }
        V::Map(m) => {
            out.push('{');
            for (i, (k, v)) in m.iter().enumerate() {
                separated(out, i == 0);
                quoted(k.str(), out);
                out.push(':');
                write(v, out);
            }
            out.push('}');
        }
        V::Rec(_, held) => {
            out.push('{');
            for (i, (k, v)) in held.iter().enumerate() {
                separated(out, i == 0);
                quoted(k, out);
                out.push(':');
                write(v, out);
            }
            out.push('}');
        }
        other => panic!("a reply cannot hold {other:?}"),
    }
}
fn reply(t: &mut Tree, page: &Page, asked: Asked) -> R<Vec<u8>> {
    let made = from_snapshot(t, page, asked)?;
    let V::Rec(name, held) = made.document(page, asked.settle_ms) else { unreachable!() };
    // The time and the address are Python's own; the rest is the whole reply.
    let mut out = String::with_capacity(made.markdown.len() + 4096);
    write(&V::Rec(name, held.into_iter().filter(|f| f.0 != "fetched_at").collect()), &mut out);
    Ok(out.into_bytes())
}
