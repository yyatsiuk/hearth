//! The bench's way in: each recorded function's arguments from the values, its answer as one.
use super::served_tabs::served_tabs;
use super::{Bodies, Key, Missing, Parents, Targets, collapsed_panels, disclosures, react_stream, unread_tabs};
use crate::fail::R;
use crate::tree::Tree;
use crate::value::V;

fn entries(v: &V) -> &[(V, V)] {
    let V::Map(held) = v else { panic!("not a map") };
    held
}
fn parents(v: &V) -> Parents {
    entries(v).iter().filter_map(|(k, p)| Some((k.opt_node()?, p.opt_node()?))).collect()
}
fn bodies(v: &V) -> Bodies {
    entries(v).iter().filter_map(|(k, b)| Some((k.opt_node()?, b.opt_node()))).collect()
}
fn targets(v: &V) -> Targets {
    let mut out = Targets::default();
    for (k, t) in entries(v) {
        let held = (!t.is_none()).then(|| (t.list()[0].node(), t.list()[1].int()));
        out.insert(k.str().to_string(), held);
    }
    out
}
fn missing(v: &V) -> Missing {
    let mut out = Missing::default();
    for (k, name) in entries(v) {
        let key = match k {
            V::Node(n) => Key::Node(*n),
            other => Key::Ident(other.str().to_string()),
        };
        out.insert(key, name.str().to_string());
    }
    out
}

/// An argument the caller may leave out.
fn given<'a>(a: &'a V, name: &str) -> Option<&'a V> {
    let V::Rec(_, held) = a else { return None };
    held.iter().find(|f| f.0 == name).map(|f| &f.1)
}

/// `None` for a function that is not here.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let node = |name: &str| a.get(name).node();
    let text = |name: &str| given(a, name).map_or("", |v| v.str());
    let flag = |name: &str| given(a, name).is_some_and(V::bool);
    Some(match name {
        "collapsed_panels.reading_panels" => {
            collapsed_panels::reading_panels(t, node("root"), text("base"), text("page"), flag("include_images"), flag("product")).map(V::from)
        }
        "collapsed_panels.has_following_body" => collapsed_panels::has_following_body(
            t,
            node("start"),
            a.get("heading").opt_node(),
            &parents(a.get("parents")),
            &bodies(a.get("bodies")),
        )
        .map(V::from),
        "product_disclosures.collapsed_product_table" => disclosures::collapsed_product_table(t, node("node")).map(V::from),
        "product_disclosures.visible_tab_section" => {
            disclosures::visible_tab_section(t, node("tab"), a.get("target").str(), &parents(a.get("parents"))).map(V::from)
        }
        "react_stream.records" => react_stream::records(
            t,
            node("root"),
            given(a, "limit").filter(|v| !v.is_none()).map(|v| v.int() as usize),
            flag("include_frames"),
            flag("include_text"),
        )
        .map(|rows| {
            let held = rows.into_iter().map(|(ident, row)| {
                let value = match row {
                    react_stream::Row::Json(j) => V::from(j),
                    react_stream::Row::Literal(_) => V::Rec("LiteralText".into(), vec![]),
                };
                V::List(vec![V::Str(ident), value])
            });
            V::List(held.collect())
        }),
        "served_tabs.served_tabs" => {
            let wanted = a.get("missing").list().iter().filter_map(V::opt_node).collect();
            served_tabs(t, node("root"), &parents(a.get("parents")), &wanted)
                .map(|made| V::Map(made.iter().map(|(k, v)| (V::Node(*k), V::Node(*v))).collect()))
        }
        "unread_tabs.tab_promises_text" => Ok(unread_tabs::tab_promises_text(t, node("tab"), a.get("label").str()).into()),
        "unread_tabs.tab_warnings" => unread_tabs::tab_warnings(
            t,
            &a.get("groups").nodes(),
            &parents(a.get("parents")),
            &targets(a.get("targets")),
            &missing(a.get("missing")),
            a.get("base").str(),
            a.get("page").str(),
        )
        .map(V::from),
        _ => return None,
    })
}
