//! One file for each parcel. The builder of a parcel edits that file and no other.
use crate::bench::Call;
pub mod article;
pub mod chrome;
pub mod code;
pub mod content;
pub mod datelines;
pub mod dates;
pub mod grids;
pub mod join;
pub mod markdown;
pub mod notes;
pub mod options;
pub mod panels;
pub mod place;
pub mod posting;
pub mod repeats;
pub mod shop;
pub mod signs;
pub mod tex;
pub mod tree;
pub mod verdict;
pub mod visible;

pub(crate) fn find(name: &str) -> Option<Call> {
    Some(match name {
        "core" => crate::joint::call::core,
        "shared" => crate::joint::call::shared,
        "basics" => crate::joint::call::basics,
        "tree" => tree::call,
        "visible" => visible::call,
        "panels" => panels::call,
        "chrome" => chrome::call,
        "article" => article::call,
        "repeats" => repeats::call,
        "options" => options::call,
        "grids" => grids::call,
        "code" => code::call,
        "content" => content::call,
        "tex" => tex::call,
        "markdown" => markdown::call,
        "verdict" => verdict::call,
        "signs" => signs::call,
        "dates" => dates::call,
        "datelines" => datelines::call,
        "place" => place::call,
        "posting" => posting::call,
        "shop" => shop::call,
        "notes" => notes::call,
        "join" => join::call,
        _ => return None,
    })
}
