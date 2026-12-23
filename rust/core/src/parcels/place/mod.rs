//! Parcel `place`: facts of a business or place.
mod call;
mod closures;
mod facts;
mod fields;
mod hours;
mod micro;
mod own;
mod own_words;
mod text;

pub use call::call;
pub use facts::{PlaceReading, place_reading};
pub use own::{own_place_page, withhold_own_place, withhold_text};
pub use own_words::{place_label, place_runs, statements, widget_places};
pub use text::{link_phone, page_lines, per_site_ratings, stated_status, written_hours};

/// `place.own_words.Span`: positions in characters, as Python has them.
#[derive(Clone, Debug, PartialEq)]
pub struct Span {
    pub start: usize,
    pub end: usize,
    pub kind: String,
}
/// `place.text.Line`.
#[derive(Clone, Debug, PartialEq)]
pub struct Line {
    pub text: String,
    pub heading: bool,
    /// The nearest heading above, or "".
    pub section: String,
}
