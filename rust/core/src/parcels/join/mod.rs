//! Parcel `join`: the order of the stages and the reply.
//!
//! `entry` takes a page from Python, `document` is `from_snapshot`, `distill` and `markdown` are the two long middle parts,
//! `stages` calls the other parcels.
use crate::fail::R;
use crate::page::{Options, Page};
use crate::tree::{Id, Tree};
use crate::value::V;

#[cfg(feature = "trial")]
pub mod by_python;
mod distill;
mod document;
pub mod entry;
mod markdown;
mod stages;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let flag = |name: &str| a.get(name).bool();
    Some(match name {
        "document_assemble.from_snapshot" => {
            let page = Page::from(a.get("snapshot"));
            let settle_ms = Some(a.get("settle_ms")).filter(|v| !v.is_none()).map(V::int);
            let asked = document::Asked {
                options: a.get("options").into(),
                settle_ms,
                product_root: a.get("product_root").opt_node(),
                include_selections: flag("include_selections"),
            };
            document::from_snapshot(t, &page, asked).map(|r| r.document(&page, settle_ms))
        }
        "document_snapshot_reading.reading_warnings" => {
            let (p, image) = (a.get("page"), a.get("image_warning").opt_str().map(Into::into));
            let reading = document::Reading {
                page: p.get("snapshot").into(),
                nodes: vec![],
                visible: String::new(),
                result: p.get("result").into(),
                readable: p.get("readable").str().into(),
                words: p.get("words").int(),
                prompt: None,
                withheld: p.get("withheld").int(),
                verdict: p.get("verdict").into(),
                hidden_source: String::new(),
            };
            document::reading_warnings(t, &reading, a.get("markdown").str(), flag("unfilled"), image).map(V::from)
        }
        "distiller.distill" => {
            let main = Options { full: a.get("mode").str() == "full", links: true, images: flag("include_images"), screenshots: false };
            distill::distill(t, &a.get("snapshot").into(), main, flag("include_selections")).map(V::from)
        }
        "markdown.page_markdown" | "markdown.to_markdown" => {
            let (tree, language) = (a.get("tree"), a.get("language").str());
            let diagrams: Vec<_> = tree.get("diagrams").pairs().into_iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
            let given = a.get("options");
            let options = if given.is_none() { Options { full: false, links: true, images: false, screenshots: false } } else { given.into() };
            let (root, base) = (tree.get("root").node(), tree.get("base_url").str());
            if name == "markdown.to_markdown" {
                to_markdown(t, root, base, &diagrams, options, language).map(V::from)
            } else {
                markdown::page_markdown(t, root, base, &diagrams, options, language).map(V::from)
            }
        }
        _ => return None,
    })
}

/// `markdown.to_markdown`
pub fn to_markdown(t: &mut Tree, root: Id, base: &str, diagrams: &[(String, String)], options: Options, language: &str) -> R<String> {
    markdown::to_markdown(t, root, base, diagrams, options, language)
}
