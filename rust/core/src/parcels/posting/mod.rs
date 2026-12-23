//! Parcel `posting`: job postings and GitHub pages.
use crate::fail::R;
use crate::tree::Tree;
use crate::value::V;

mod github;
mod html;
mod job;
mod text;

pub use html::{html_fragment, html_tree};

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    match name {
        "html.html_fragment" => Some(html_fragment(t, a.get("text").str()).map(V::from)),
        "html.html_tree" => Some(content_tree(t, a)),
        _ => github::call(t, name, a).or_else(|| job::call(t, name, a)).or_else(|| text::call(name, a)),
    }
}
fn content_tree(t: &mut Tree, a: &V) -> R<V> {
    let base = a.get("base").str();
    let root = html_tree(t, a.get("text").str(), base)?;
    Ok(V::rec("ContentTree", vec![("root", root.into()), ("base_url", base.into()), ("diagrams", V::Map(vec![]))]))
}
