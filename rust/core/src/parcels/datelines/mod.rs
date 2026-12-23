//! Parcel `datelines`: which visible date is the article's own.
mod article;
mod context;
mod labelled;

use crate::fail::R;
use crate::joint::text_period_text::Period;
use crate::tree::Tree;
use crate::value::V;

pub use article::{body_confirms_revision, byline_revision, opening, owned_fields, page_date_text, with_marked_dates};
pub use context::{byline_matches_day, date_context, release_dateline};
pub use labelled::{Stated, labelled, resolve};

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(_t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let (module, function) = name.split_once('.')?;
    match module {
        "text_article_datelines" => article::call(function, a),
        "text_page_date_context" => context::call(function, a),
        "text_period_text" => labelled::call(function, a),
        _ => None,
    }
}

/// Reads a stated date as a period: `temporal._calendar`.
pub type Calendar = fn(&str) -> R<Option<Period>>;
