//! Parcel `chrome`: page furniture, story lists, choice of the main part.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. A comment says only what
//! the Rust does differently; the reasons for a rule stay in the Python source.
use crate::fail::{Fail, R};
use crate::page::Page;
use crate::tree::Tree;
use crate::url::urlsplit;
use crate::value::V;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let n = |k: &str| a.get(k).node();
    let page = || Page::from(a.get("snapshot"));
    let base = || a.get("base").str();
    Some(match name {
        "appended_pages.prune_appended_pages" => Ok(appended_pages::prune_appended_pages(t, n("root")).into()),
        "distiller.prune_chrome" => {
            let flow = distiller::Flow::from(a.get("flow"));
            distiller::prune_chrome(t, n("node"), &page(), a.get("table_aside").opt_node(), flow, distiller::Around::default()).map(V::from)
        }
        "distiller.select_main" => distiller::select_main(t, n("root"), a.get("url").str()).map(|(root, confidence)| {
            // Python gives the integer 0 for a page with no text, and nowhere else zero.
            V::List(vec![root.into(), if confidence == 0.0 { V::Int(0) } else { V::Float(confidence) }])
        }),
        "distiller.deduplicate_details" => {
            let mut seen = distiller::seen_from(a.get("seen"));
            let (kept, removed) = distiller::deduplicate_details(t, n("node"), base(), &mut seen);
            Ok(V::List(vec![kept.into(), removed.into(), distiller::seen_value(seen)]))
        }
        "fact_boxes.holds_facts" => Ok(fact_boxes::holds_facts(t, n("node")).into()),
        "edge_tables.text_beside" => Ok(edge_tables::text_beside(t, n("table"), n("root")).into()),
        "edge_tables.has_column_headings" => Ok(edge_tables::has_column_headings(t, n("table")).into()),
        "main_table.table_landmark" => Ok(main_table::table_landmark(t, n("root")).into()),
        "outside_main.with_outside_prose" => Ok(outside_main::with_outside_prose(t, n("root"), n("main"), n("selected")).into()),
        "outside_main.with_page_head" => outside_main::with_page_head(t, n("root"), n("main"), a.get("url").str()).map(V::from),
        "side_lists.prune_side_lists" => side_lists::prune_side_lists(t, n("root"), &page(), base()).map(V::from),
        "story_lists.prune_story_lists" => story_lists::prune_story_lists(t, n("root"), &page(), base()).map(V::from),
        _ => return None,
    })
}

/// `urlsplit(url)` where nothing catches its ValueError.
fn split_address(url: &str) -> R<crate::url::Split> {
    urlsplit(url)?.ok_or(Fail::Python("address urlsplit refuses"))
}

pub mod appended_pages;
pub mod distiller;
pub mod edge_tables;
pub mod fact_boxes;
pub mod main_table;
pub mod outside_main;
pub mod side_lists;
pub mod story_lists;
