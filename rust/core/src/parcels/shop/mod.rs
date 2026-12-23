//! Parcel `shop`: facts of a product.
//!
//! `fulfillment` is `product.fulfillment`, `reading` is `product.reading`, `item` is `product.shop_item`, `origin` is
//! `hearth.origin`; `engine.archive.wayback` has one function here and stands below.
use crate::fail::R;
use crate::page::Page;
use crate::tree::Tree;
use crate::value::V;

pub mod fulfillment;
pub mod item;
pub mod origin;
pub mod reading;

pub use fulfillment::stated_sku;
pub use item::{matches_page, shop_item};
pub use origin::normalize_origin;

/// `engine.archive.wayback.unwrap`: archive links back to the page's own URLs.
pub fn unwrap(text: &str) -> String {
    crate::patterns::archive_wayback::ARCHIVE_LINK.put(text, "").into_owned()
}

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    Some(match name {
        "archive_wayback.unwrap" => Ok(unwrap(a.get("text").str()).into()),
        "origin.normalize_origin" => normalize_origin(a.get("value").str()).map(|o| o.map_or_else(|| V::Raise("ValueError".into()), V::from)),
        "product_fulfillment.stated_sku" => stated_sku(t, a.get("root").node()).map(V::from),
        "product_fulfillment.location_line" => fulfillment::location_line(t, a.get("root").node(), a.get("layout").str()).map(V::from),
        "product_fulfillment.fulfillment_fields" => fulfillment::fulfillment_fields(t, a.get("root").node(), a.get("layout").str())
            .map(|f| V::Map(f.into_iter().map(|(k, v)| (k.into(), v.into())).collect())),
        "product_shop_item.matches_page" => matches_page(
            a.get("link").str(),
            a.get("url").str(),
            a.get("canonical").str(),
            a.get("product").bool(),
            a.get("sku").str(),
            a.get("page_sku").str(),
        )
        .map(V::from),
        "product_shop_item.shop_item" => shop_item(t, a.get("url").str(), &a.get("nodes").nodes())
            .map(|found| found.map(|(source, item)| (source, V::from(item))).into()),
        "product_reading.product_reading" => {
            let page = Page::from(a.get("snapshot"));
            reading::product_reading(t, &page, a.get("known_product").bool(), a.get("text").str()).map(V::from)
        }
        _ => return None,
    })
}
