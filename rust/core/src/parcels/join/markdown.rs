//! The ends of `engine.extract.markdown`: scripts, formulas and data first, then the emitter, then the tidying.
use super::stages::{ask, emit, turn};
use crate::fail::R;
use crate::page::Options;
use crate::tree::{Id, Tree};

type Diagrams = [(String, String)];

/// `_emit`. After the scripts: raw TeX stays TeX and is not turned into x² like a rendered atom.
fn emitted(t: &mut Tree, root: Id, base: &str, diagrams: &Diagrams, options: Options, language: &str) -> R<String> {
    let root = turn(t, "tex: markdown_scripts.mark_scripts", "root", root, vec![("language", language.into())])?;
    let mut root = turn(t, "tex: markdown_tex.mark_tex", "root", root, vec![])?;
    if !options.full {
        root = turn(t, "code: data_dumps.mark_dumps", "root", root, vec![])?;
    }
    emit(t, root, base, diagrams, options)
}
fn tidied(t: &mut Tree, emitted: &str) -> R<String> {
    let kept = ask(t, "markdown: markdown.without_templates", vec![("text", emitted.into())])?;
    Ok(ask(t, "markdown: markdown.tidy", vec![("text", kept)])?.str().into())
}
/// `page_markdown`: displayed fields are checked before standalone template lines are removed.
pub fn page_markdown(t: &mut Tree, root: Id, base: &str, diagrams: &Diagrams, options: Options, language: &str) -> R<(String, bool)> {
    let made = emitted(t, root, base, diagrams, options, language)?;
    let unfilled = ask(t, "markdown: value_slots.unfilled_value", vec![("markdown", made.as_str().into())])?.bool();
    Ok((tidied(t, &made)?, unfilled))
}
/// `to_markdown`
pub fn to_markdown(t: &mut Tree, root: Id, base: &str, diagrams: &Diagrams, options: Options, language: &str) -> R<String> {
    let made = emitted(t, root, base, diagrams, options, language)?;
    tidied(t, &made)
}
