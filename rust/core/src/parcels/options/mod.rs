//! Parcel `options`: product choices, prices in the tree, selected state.
//!
//! One file for each Python module, its functions in Python's order and under Python's names (a leading `_` dropped).
use crate::fail::R;
use crate::joint::product_price::Price;
use crate::page::Page;
use crate::tree::{Id, Tree};
use crate::value::V;
use selection_controls::{Choice, Labels, Named, Position};
use selection_items::ItemScopes;
use std::rc::Rc;

pub mod product_options;
pub mod product_price;
pub mod selection_controls;
pub mod selection_disclosure;
pub mod selection_items;
pub mod selection_selected;

fn nodes(held: &[Id]) -> V {
    V::List(held.iter().map(|n| V::Node(*n)).collect())
}
fn optional<T: Into<V>>(held: Option<T>) -> V {
    held.map_or(V::None, Into::into)
}
impl From<Choice> for V {
    fn from(c: Choice) -> V {
        let remove = nodes(&c.remove);
        let held = vec![("label", c.label.into()), ("value", c.value.into()), ("target", c.target.into()), ("remove", remove), ("needs_target", c.needs_target.into())];
        V::rec("Choice", held)
    }
}
impl From<Position> for V {
    fn from(p: Position) -> V {
        V::rec("Position", vec![("node", V::Node(p.node)), ("parents", nodes(&p.parents)), ("order", (p.order as i64).into())])
    }
}
fn position(v: &V) -> Position {
    Position { node: v.get("node").node(), parents: Rc::from(v.get("parents").nodes()), order: v.get("order").int() as usize }
}
fn named(v: &V) -> Named {
    let V::Map(held) = v else { panic!("not a map") };
    held.iter().map(|(k, v)| (k.str().to_string(), v.opt_node())).collect()
}
fn labels(v: &V) -> Labels {
    Labels { ids: named(v.get("ids")), targets: named(v.get("targets")) }
}
/// `ItemScopes` as recorded: dicts and sets keyed by `id(node)`.
fn scopes(v: &V) -> ItemScopes {
    let map = |name: &str| match v.get(name) {
        V::Map(held) => held.as_slice(),
        _ => panic!("not a map"),
    };
    let ids = |v: &V| v.list().iter().filter_map(V::opt_node).collect();
    ItemScopes {
        addresses: map("addresses").iter().filter_map(|(k, v)| Some((k.opt_node()?, position(v)))).collect(),
        owners: map("owners").iter().map(|(k, v)| (k.str().to_string(), v.list().iter().map(position).collect())).collect(),
        repeated: map("repeated").iter().filter_map(|(k, v)| Some((k.opt_node()?, ids(v)))).collect(),
        rendered_items: ids(v.get("rendered_items")),
    }
}
/// A constructor that was recorded as a call: the record of what it was given.
fn made(kind: &str, a: &V, fields: &[&str]) -> V {
    V::rec(kind, fields.iter().map(|f| (*f, a.get(f).clone())).collect())
}

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let node = |key: &str| a.get(key).node();
    let found: V = match name {
        "product_options.explicit_option_group" => {
            let (caption, images) = (a.get("caption").str(), a.get("include_images").bool());
            optional(product_options::explicit_option_group(t, node("node"), caption, images).map(V::Node))
        }
        "product_options.with_option_groups" => {
            V::Node(product_options::with_option_groups(t, node("node"), a.get("include_images").bool()))
        }
        "product_price.buy_box_price" => optional(product_price::buy_box_price(t, node("root"))),
        "product_price.labelled_price" => product_price::labelled_price(t, node("node")).into(),
        "product_price.split_price" => optional(product_price::split_price(t, node("node"))),
        "product_price.visible_price" => optional(product_price::visible_price(t, node("root"), &a.get("headings").nodes())),
        "product_price.without_duplicate_prices" => nodes(&product_price::without_duplicate_prices(t, &a.get("children").nodes())),
        "selection_controls.Choice" => made("Choice", a, &["label", "value", "target", "remove", "needs_target"]),
        "selection_controls.Labels" => made("Labels", a, &["ids", "targets"]),
        "selection_controls.Labels.element" => {
            let found = labels(a.get("self")).element(t, node("node"), &a.get("parents").nodes());
            optional(found.map(V::Node))
        }
        "selection_controls.Labels.name" => {
            let held = labels(a.get("self"));
            held.name(t, node("node"), &a.get("parents").nodes(), a.get("fallback").str()).into()
        }
        "selection_controls.Position" => made("Position", a, &["node", "parents", "order"]),
        "selection_controls.group" => {
            optional(selection_controls::group(t, node("node"), &labels(a.get("labels")), a.get("collapsed").bool()))
        }
        "selection_controls.text" => selection_controls::text(t, node("node"), a.get("label_only").bool()).into(),
        "selection_controls.chrome" => selection_controls::chrome(t, node("node")).into(),
        "selection_controls.control" => selection_controls::control(t, node("node")).into(),
        "selection_controls.positions" => V::List(selection_controls::positions(t, node("root")).into_iter().map(V::from).collect()),
        "selection_controls.read_choice" => {
            let read = selection_controls::read_choice(t, &position(a.get("position")), &labels(a.get("labels")));
            optional(read.map(|(c, p)| V::List(vec![c.into(), p.into()])))
        }
        "selection_disclosure.disclosed_choice" => {
            optional(selection_disclosure::disclosed_choice(t, &position(a.get("at")), &labels(a.get("labels"))))
        }
        "selection_items.ItemScopes" => made("ItemScopes", a, &["addresses", "owners", "repeated", "rendered_items"]),
        "selection_items.ItemScopes.record" => {
            scopes(a.get("self")).record(t, &position(a.get("position")));
            V::None
        }
        "selection_items.ItemScopes.within" => {
            scopes(a.get("self")).within(t, &position(a.get("position")), a.get("disclosure").bool()).into()
        }
        "selection_items.ItemScopes.refers_to_item" => {
            let V::Map(results) = a.get("result_ids") else { panic!("not a map") };
            let held = |id: &str| results.iter().any(|(k, _)| k.opt_str() == Some(id));
            let (place, ids) = (position(a.get("position")), named(a.get("ids")));
            let (label, target) = (a.get("label").opt_node(), a.get("target").str());
            let disclosure = a.get("disclosure").bool();
            scopes(a.get("self")).refers_to_item(t, &place, &ids, label, target, &held, disclosure).into()
        }
        "selection_items.disclosure_button" => selection_items::disclosure_button(t, node("node")).into(),
        "selection_selected.with_selected_state" => {
            V::Node(selection_selected::with_selected_state(t, &Page::from(a.get("snapshot")), node("retained")))
        }
        _ => return None,
    };
    Some(Ok(found))
}

/// `product_options.explicit_option_group`
pub fn explicit_option_group(t: &mut Tree, n: Id, caption: &str, include_images: bool) -> R<Option<Id>> {
    Ok(product_options::explicit_option_group(t, n, caption, include_images))
}
/// `product_options.with_option_groups`
pub fn with_option_groups(t: &mut Tree, n: Id, include_images: bool) -> R<Id> {
    Ok(product_options::with_option_groups(t, n, include_images))
}
/// `product_price.buy_box_price`
pub fn buy_box_price(t: &Tree, root: Id) -> R<Option<Price>> {
    Ok(product_price::buy_box_price(t, root))
}
/// `product_price.labelled_price`
pub fn labelled_price(t: &Tree, n: Id) -> R<String> {
    Ok(product_price::labelled_price(t, n))
}
/// `product_price.split_price`
pub fn split_price(t: &Tree, n: Id) -> R<Option<Price>> {
    Ok(product_price::split_price(t, n))
}
/// `product_price.visible_price`
pub fn visible_price(t: &Tree, root: Id, headings: &[Id]) -> R<Option<Price>> {
    Ok(product_price::visible_price(t, root, headings))
}
/// `product_price.without_duplicate_prices`
pub fn without_duplicate_prices(t: &Tree, children: &[Id]) -> R<Vec<Id>> {
    Ok(product_price::without_duplicate_prices(t, children))
}
/// `selection_controls.chrome`
pub fn chrome(t: &Tree, n: Id) -> R<bool> {
    Ok(selection_controls::chrome(t, n))
}
