//! Parcel `dates`: dates a page states about itself.
mod article_time;
mod page_dates;
mod temporal;
mod text_dates;
mod visible_dates;

use crate::fail::R;
use crate::tree::Tree;
use crate::value::V;

pub use temporal::{calendar, lines_kept, span};
pub use text_dates::{on_read_day, parse_when, plausible};
pub use temporal::year_first;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let (module, function) = name.split_once('.')?;
    match module {
        "article_time" => article_time::call(t, function, a),
        "page_dates" => page_dates::call(t, function, a),
        "visible_dates" => visible_dates::call(t, function, a),
        "temporal" | "temporal_projection" | "text_period_text" => temporal::call(name, a),
        "text_dates" => text_dates::call(function, a),
        _ => None,
    }
}
