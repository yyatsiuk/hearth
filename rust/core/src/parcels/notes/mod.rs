//! Parcel `notes`: hidden text, completeness, images, tables drawn as pictures.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. A comment says only what
//! the Rust does differently; the reasons for a rule stay in the Python source.
use crate::fail::{Fail, R};
use crate::page::Page;
use crate::py;
use crate::tree::{Id, Tree};
use crate::value::V;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    Some(match name {
        "content_images.content_images" => {
            let tree = a.get("tree");
            let diagrams: Vec<&str> = match tree.get("diagrams") {
                V::Map(held) => held.iter().map(|x| x.0.str()).collect(),
                V::None => vec![],
                other => other.strs(),
            };
            content_images::content_images(t, tree.get("root").node(), &diagrams, a.get("words").int()).map(|found| {
                found.map_or(V::None, |(code, references)| V::List(vec![code.into(), V::Map(vec![("image_references".into(), references.into())])]))
            })
        }
        "doc_stats.stats" => {
            let s = doc_stats::stats(a.get("markdown").str(), a.get("links").list().len());
            let held = [("words", s.words), ("chars", s.chars), ("links", s.links), ("headings", s.headings), ("code_blocks", s.code_blocks), ("tables", s.tables)];
            let mut held = held.map(|(k, v)| (k, v.into())).to_vec();
            // Only a reader of paged files sets `pages`.
            held.push(("pages", V::None));
            Ok(V::rec("DocStats", held))
        }
        "hidden_text.reveals_enough" => Ok(hidden_text::reveals_enough(a.get("few").int(), a.get("shown").int()).into()),
        "hidden_text.enough" => Ok(hidden_text::enough(a.get("few").int(), a.get("more").int(), a.get("prose").int()).into()),
        "hidden_text.prose_units" => Ok(hidden_text::prose_units(t, a.get("root").node()).into()),
        "hidden_text.readings" => {
            let page = Page::from(a.get("snapshot"));
            hidden_text::readings(t, &page).map(|found| {
                let each = |r: hidden_text::HiddenReading| V::rec("HiddenReading", vec![("snapshot", r.snapshot.into()), ("source", r.source.into()), ("words", r.words.into())]);
                V::List(found.into_iter().map(each).collect())
            })
        }
        "page_completeness.missing_content" => Ok(page_completeness::missing_content(t, a.get("root").node(), a.get("reading").str()).into()),
        "table_coverage.drawing_warnings" => table_coverage::drawing_warnings(t, a.get("root").node(), a.get("page_url").str()).map(V::from),
        _ => return None,
    })
}

/// `engine.extract.content_images`
pub mod content_images;

/// Python's `float(text)`; `None` where it raises.
fn parse_float(text: &str) -> Option<f64> {
    let text = py::strip(text);
    if text.is_ascii() && !text.contains('_') {
        return text.parse().ok();
    }
    let letters: Vec<char> = text.chars().collect();
    let mut plain = String::with_capacity(text.len());
    for (i, &c) in letters.iter().enumerate() {
        if c == '_' {
            // Only between two digits.
            let digit = |k: Option<&char>| k.is_some_and(|c| py::decimal(*c));
            if !(i > 0 && digit(letters.get(i - 1)) && digit(letters.get(i + 1))) {
                return None;
            }
        } else if c.is_ascii() {
            plain.push(c);
        } else if py::decimal(c) {
            plain.push(char::from_digit(py::digit_value(c)?, 10)?);
        } else {
            return None;
        }
    }
    plain.parse().ok()
}

/// `engine.extract.doc_stats`
pub mod doc_stats;

/// `engine.extract.hidden_text`
pub mod hidden_text;

/// `engine.extract.page_completeness`; `visible` is in `joint`.
pub mod page_completeness;

/// `engine.table.coverage`
pub mod table_coverage;
