//! Parcel `grids`: product grids, summaries, duplicate blocks, product data.
//!
//! `data` is `product.data`, `cards` is `product.grids`, `sections` is `product.sections` and `product.summaries`,
//! `blocks` is `duplicate_blocks`, `text_price` is `product.text_price`.
mod blocks;
mod cards;
mod data;
mod sections;
mod text_price;

use crate::fail::R;
use crate::joint::product_price::Decimal;
use crate::page::Page;
use crate::tree::Tree;
use crate::value::V;

pub use data::{ProductData, product_data};
pub use text_price::{declared_unit, item_price};

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let root = || a.get("root").node();
    Some(match name {
        "duplicate_blocks.deduplicate_blocks" => Ok(blocks::deduplicate_blocks(t, root()).into()),
        "product_data.product_data" => product_data(t, &Page::from(a.get("snapshot")), a.get("known_product").bool()).map(V::from),
        "product_grids.product_identity" => cards::product_identity(t, &Page::from(a.get("snapshot"))).map(V::from),
        "product_grids.reorder_and_cap_product_grids" => {
            cards::reorder_and_cap_product_grids(t, root(), a.get("base_url").str(), a.get("declared").bool()).map(V::from)
        }
        "product_sections.prune_empty_product_sections" => sections::prune_empty_product_sections(t, root()).map(V::from),
        "product_summaries.place_product_summaries" => sections::place_product_summaries(t, root()).map(V::from),
        "product_text_price.declared_unit" => {
            let number = Decimal::new(a.get("number").get("text").str());
            declared_unit(t, root(), a.get("heading").opt_node(), &number).map(V::from)
        }
        "product_text_price.item_price" => item_price(t, root(), a.get("heading").opt_node()).map(V::from),
        _ => return None,
    })
}
