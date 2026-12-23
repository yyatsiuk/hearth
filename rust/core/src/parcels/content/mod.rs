//! Parcel `content`: the kept tree to content nodes: spacing, headings, key-value rows, links.
use crate::fail::R;
use crate::url::clean_url;
use crate::tree::{Change, Id, Kind, Tree};
use crate::value::V;

pub mod distiller;
pub mod inline_text;
pub mod key_value_rows;
pub mod markdown_headings;
pub mod statute_headings;
pub mod time_dates;
pub mod time_text;
pub mod match_text;
pub mod statute;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let made = match name {
        "distiller.base" => distiller::base(t, a.get("root").node(), a.get("url").str()).map(V::from),
        "distiller.content" => {
            let (node, base, page) = (a.get("node").node(), a.get("base_url").str(), a.get("page_url").str());
            distiller::content(t, node, base, page, &mut recorded(a.get("clean"))).map(V::from)
        }
        "distiller.links" => distiller::links(t, a.get("root").node(), a.get("base").str(), &mut recorded(a.get("clean"))).map(V::from),
        "inline_text.spaced" => Ok(inline_text::spaced(t, a.get("node").node(), a.get("in_code").bool()).into()),
        "key_value_rows.normalize_key_value_rows" => {
            Ok(key_value_rows::normalize_key_value_rows(t, a.get("node").node(), a.get("product").bool()).into())
        }
        "markdown_headings.clean_block_controls" => {
            markdown_headings::clean_block_controls(t, a.get("node").node(), a.get("base").str(), a.get("page").str()).map(V::from)
        }
        "markdown_headings.heading_fragment" => heading_fragment(t, a.get("node").node(), a.get("base").str(), a.get("page").str()).map(V::from),
        "statute_headings.as_heading" => statute_headings::as_heading(t, a.get("node").node()).map(V::from),
        "statute_headings.with_adjacent_heading" => with_adjacent_heading(t, a.get("root").node(), a.get("selected").node()).map(V::from),
        "text_match_text.compatible" => Ok(match_text::compatible(a.get("text").str()).into()),
        "text_statute.caption_level" => statute::caption_level(a.get("label").str()).map(V::from),
        "text_statute.heading_id" => Ok(statute::heading_id(a.get("title").str(), a.get("top").bool()).into()),
        "time_dates.with_stated_days" => Ok(time_dates::with_stated_days(t, a.get("node").node(), a.get("skip").bool()).into()),
        "time_text.has_year" => Ok(time_text::has_year(a.get("text").str()).into()),
        "time_text.stated_day" => Ok(time_text::stated_day(a.get("value").str()).into()),
        _ => return None,
    };
    Some(made)
}

/// The handed-in link cleaner as the recording answered it.
fn recorded(clean: &V) -> impl FnMut(&str, &str) -> R<Option<String>> {
    |value, base| match clean {
        V::Answers(_) => Ok(clean.answer(&[V::Str(value.into()), V::Str(base.into())]).opt_str().map(str::to_string)),
        // `link_cleaner()` is recorded by name only: it answers as `clean_url` does.
        _ => clean_url(value, base),
    }
}

/// `markdown_headings.heading_fragment`
pub fn heading_fragment(t: &mut Tree, n: Id, base: &str, page: &str) -> R<Id> {
    markdown_headings::heading_fragment(t, n, base, page)
}
/// `statute_headings.with_adjacent_heading`
pub fn with_adjacent_heading(t: &mut Tree, root: Id, selected: Id) -> R<Id> {
    Ok(statute_headings::with_adjacent_heading(t, root, selected))
}

/// A new node of the kind with these children and no attributes.
fn new_node(t: &mut Tree, kind: Kind, tag: &str, kids: &[Id]) -> Id {
    t.element(kind, tag, kids)
}
/// `replace(node, children=kids)`: always a new node.
fn replace_kids(t: &mut Tree, n: Id, kids: Vec<Id>) -> Id {
    t.replace(n, Change { kids: Some(kids), ..Change::default() })
}
/// The children with the one at `i` changed.
fn kids_with(t: &Tree, n: Id, i: usize, child: Id) -> Vec<Id> {
    let mut kids = t.kids(n).to_vec();
    kids[i] = child;
    kids
}
fn is_text(t: &Tree, n: Id) -> bool {
    t.tag(n) == crate::names::t::TEXT
}
/// `node.tag != "#text" or node.text.strip()`
fn filled(t: &Tree, n: Id) -> bool {
    !is_text(t, n) || !crate::py::strip(t.text(n)).is_empty()
}
