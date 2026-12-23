//! The stages, each called by the name and the arguments Python knows them by.
//!
//! Through the parcels' `call` the join needs no parcel's own signatures: a stage that is not ported yet answers
//! `Waiting`, and works from the moment its parcel lands. Turning arguments into `V` costs microseconds; a stage that
//! shows up in a profile is called directly instead.
use crate::fail::{Fail, R, waiting};
use crate::page::{Options, Page};
use crate::tree::{Id, Tree};
use crate::url::Cleaner;
use crate::value::V;

/// `stage` is "parcel: module.function".
pub fn ask(t: &mut Tree, stage: &'static str, given: Vec<(&str, V)>) -> R<V> {
    let (parcel, function) = stage.split_once(": ").expect("parcel: module.function");
    let call = crate::parcels::find(parcel).expect("a parcel of parcels/mod.rs");
    let given = V::rec("call", given);
    match call(t, function, &given).unwrap_or(waiting(stage)) {
        Ok(V::Raise(_)) => Err(Fail::Python("a stage raises an error")),
        Err(Fail::Waiting(who)) => by_python(t, stage, &given).unwrap_or(Err(Fail::Waiting(who))),
        answer => answer,
    }
}
#[cfg(feature = "trial")]
use super::by_python::answer as by_python;
#[cfg(not(feature = "trial"))]
fn by_python(_t: &mut Tree, _stage: &str, _given: &V) -> Option<R<V>> {
    None
}
/// A stage that is called directly: its own answer, or in a trial Python's when it waits for another parcel.
fn or_python<T>(t: &mut Tree, stage: &'static str, made: R<T>, given: impl FnOnce() -> Vec<(&'static str, V)>, read: impl Fn(&V) -> T) -> R<T> {
    match made {
        Err(Fail::Waiting(who)) => by_python(t, stage, &V::rec("call", given())).unwrap_or(Err(Fail::Waiting(who))).map(|v| read(&v)),
        made => made,
    }
}
/// A tree and how many parts were removed; `None` when nothing of the tree is left.
fn pruned(answer: V) -> (Option<Id>, i64) {
    (answer.list()[0].opt_node(), answer.list()[1].int())
}
/// For the stages that take the root and the page address or the page, and give the root and a count.
pub fn prune(t: &mut Tree, stage: &'static str, root: Id, rest: Vec<(&str, V)>) -> R<(Id, i64)> {
    let (left, removed) = prune_or_drop(t, stage, vec![("root", root.into())].into_iter().chain(rest).collect())?;
    Ok((left.expect("this stage keeps the root"), removed))
}
pub fn prune_or_drop(t: &mut Tree, stage: &'static str, given: Vec<(&str, V)>) -> R<(Option<Id>, i64)> {
    ask(t, stage, given).map(pruned)
}
/// For the stages that give a new tree.
pub fn turn(t: &mut Tree, stage: &'static str, name: &str, root: Id, rest: Vec<(&str, V)>) -> R<Id> {
    ask(t, stage, vec![(name, root.into())].into_iter().chain(rest).collect()).map(|v| v.node())
}
pub fn text(v: &V) -> Option<String> {
    v.opt_str().map(Into::into)
}
pub fn texts(v: &V) -> Vec<String> {
    v.strs().into_iter().map(Into::into).collect()
}
/// `ContentTree`
pub fn content_tree(root: Id, base: &str, diagrams: &[(String, String)]) -> V {
    let diagrams = V::Map(diagrams.iter().map(|(k, v)| (k.as_str().into(), v.as_str().into())).collect());
    V::rec("ContentTree", vec![("root", root.into()), ("base_url", base.into()), ("diagrams", diagrams)])
}
pub fn page(p: &Page) -> V {
    p.clone().into()
}

// Three stages are handed a function or an object, so they are called directly. When the parcel has landed, the line after
// "lands:" takes the place of the `waiting` above it (mkjoin.sh does that for a trial).

/// `distiller._links`: every link of the page, resolved, in order.
pub fn links(t: &mut Tree, root: Id, base: &str, clean: &mut Cleaner) -> R<Vec<String>> {
    let made = links_here(t, root, base, clean);
    or_python(t, "content: distiller.links", made, || vec![("root", root.into()), ("base", base.into())], texts)
}
/// `distiller._content`
pub fn content(t: &mut Tree, root: Id, base: &str, page: &str, clean: &mut Cleaner) -> R<Id> {
    let made = content_here(t, root, base, page, clean);
    let given = || vec![("node", root.into()), ("base_url", base.into()), ("page_url", page.into())];
    or_python(t, "content: distiller.content", made, given, V::node)
}
/// `markdown._Emitter(ContentTree(root, base, diagrams), options).render(root)`
pub fn emit(t: &mut Tree, root: Id, base: &str, diagrams: &[(String, String)], options: Options) -> R<String> {
    let made = emit_here(t, root, base, diagrams, options);
    let given = || vec![("tree", content_tree(root, base, diagrams)), ("options", options.into())];
    or_python(t, "markdown: markdown.Emitter", made, given, |v| v.str().to_string())
}
#[allow(unused_variables)]
fn links_here(t: &mut Tree, root: Id, base: &str, clean: &mut Cleaner) -> R<Vec<String>> {
    super::super::content::distiller::links(t, root, base, &mut |url, base| Ok(clean.clean(url, base)?.map(String::from)))
}
#[allow(unused_variables)]
fn content_here(t: &mut Tree, root: Id, base: &str, page: &str, clean: &mut Cleaner) -> R<Id> {
    super::super::content::distiller::content(t, root, base, page, &mut |url, base| Ok(clean.clean(url, base)?.map(String::from)))
}
#[allow(unused_variables)]
fn emit_here(t: &mut Tree, root: Id, base: &str, diagrams: &[(String, String)], options: Options) -> R<String> {
    super::super::markdown::emitter::Emitter::new(t, root, base, diagrams.to_vec(), options)?.render(t, root, false)
}
