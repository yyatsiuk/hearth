//! Parcel `tex`: mathematics, superscripts, typography.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. Positions are bytes
//! here and characters in Python: they are turned into characters only where the bench sees them.
use crate::fail::R;
use crate::tree::Id;
use crate::tree::Tree;
use crate::value::V;

/// Renders a content node to Markdown: the emitter hands itself in.
pub type Render<'a> = dyn FnMut(&mut Tree, Id) -> R<String> + 'a;
pub use markdown_math::{equation_blocks, tex};
pub use markdown_scripts::mark_scripts;
pub use markdown_tex::mark_tex;
pub use markdown_typography::typography_marks;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let (module, function) = name.split_once('.')?;
    match module {
        "markdown_math" => markdown_math::call(t, function, a),
        "markdown_scripts" => markdown_scripts::call(t, function, a),
        "markdown_tex" => markdown_tex::call(t, function, a).map(Ok),
        "markdown_typography" => markdown_typography::call(t, function, a).map(Ok),
        "mathml_tex" => mathml_tex::call(t, function, a).map(Ok),
        _ => None,
    }
}

pub mod markdown_math;
pub mod mathml_tex;
pub mod markdown_scripts;
pub mod markdown_tex;
pub mod markdown_typography;
