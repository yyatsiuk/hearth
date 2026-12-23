//! `engine.extract.doc_stats`
use super::py;
use crate::patterns::doc_stats::{STATS_1, STATS_2, STATS_3};

pub struct DocStats {
    pub words: usize,
    pub chars: usize,
    pub links: usize,
    pub headings: usize,
    pub code_blocks: usize,
    pub tables: usize,
}
/// The number of matches of a pattern that starts a line with `mark`: none without such a line.
fn lines_with(markdown: &str, mark: char, count: impl FnOnce() -> usize) -> usize {
    let starts = markdown.starts_with(mark) || markdown.as_bytes().windows(2).any(|w| w[0] == b'\n' && w[1] == mark as u8);
    if starts { count() } else { 0 }
}
pub fn stats(markdown: &str, links: usize) -> DocStats {
    DocStats {
        words: py::units(markdown),
        chars: py::chars(markdown),
        links,
        headings: lines_with(markdown, '#', || STATS_1.each(markdown).len()),
        code_blocks: lines_with(markdown, '`', || STATS_3.each(markdown).len()) / 2,
        tables: lines_with(markdown, '|', || STATS_2.each(markdown).len()),
    }
}
