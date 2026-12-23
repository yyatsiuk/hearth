//! `engine.extract.distiller`: `_content`, `_base`, `_links`.
use super::{markdown_headings, statute_headings};
use crate::data::distiller::BLOCKS;
use crate::fail::R;
use crate::joint::text_leaf::bare_text;
use crate::joint::markdown_headings::document_page;
use crate::names::t;
use crate::parcels::code::code_lines;
use crate::py::{float_text, rstrip, split, strip};
use crate::tree::{Id, Kind, Tree, set};
use crate::url::clean_url;
use std::collections::HashSet;

type Clean<'a> = dyn FnMut(&str, &str) -> R<Option<String>> + 'a;

fn frame(tree: &Tree, n: Id) -> Option<&str> {
    tree.frame_url(n).filter(|u| !u.is_empty())
}
fn size_of(tree: &Tree, n: Id) -> Option<(String, String)> {
    tree.rect(n).map(|r| (float_text(r.w), float_text(r.h)))
}
fn text_content(tree: &mut Tree, n: Id) -> Id {
    let text = tree.text(n).to_string();
    match size_of(tree, n) {
        None => tree.make::<&str, &str>(Kind::Inline, "#text", &text, &[], &[]),
        Some((w, h)) => tree.make(Kind::Inline, "#text", &text, &[("rendered-width", w.as_str()), ("rendered-height", h.as_str())], &[]),
    }
}
pub fn content(tree: &mut Tree, n: Id, base_url: &str, page_url: &str, clean: &mut Clean) -> R<Id> {
    if bare_text(tree, n) && frame(tree, n).is_none() {
        return Ok(text_content(tree, n));
    }
    let word = tree.at(n, "data-tit");
    if !word.is_empty() && split(tree.at(n, "class")).any(|c| c == "new-words-blog") && strip(&tree.text_content(n)) == word {
        let word = word.to_string();
        return Ok(tree.make::<&str, &str>(Kind::Inline, "#text", &word, &[], &[]));
    }
    let framed = frame(tree, n).map(str::to_string);
    let (own_base, own_page);
    let (mut base_url, mut page_url) = (base_url, page_url);
    if let Some(url) = &framed {
        own_base = base(tree, n, url)?;
        own_page = document_page(url)?;
        (base_url, page_url) = (&own_base, &own_page);
    }
    let mut attrs = tree.attr_pairs(n);
    if let Some((w, h)) = size_of(tree, n) {
        set(&mut attrs, "rendered-width", &w);
        set(&mut attrs, "rendered-height", &h);
    }
    for key in ["href", "src"] {
        if let Some(at) = attrs.iter().position(|a| a.0 == key) {
            let raw = &attrs[at].1;
            let mut cleaned = clean(raw, base_url)?.unwrap_or_default();
            if key == "href" && !cleaned.is_empty() && rstrip(raw).ends_with('#') && !cleaned.contains('#') {
                cleaned.push('#');
            }
            attrs[at].1 = cleaned;
        }
    }
    let n = if tree.tag(n) == t::P { statute_headings::as_heading(tree, n)? } else { n };
    let kind = if BLOCKS.has(tree.tag(n)) { Kind::Block } else { Kind::Inline };
    let source = if tree.tag(n) == t::PRE { code_lines(tree, n)? } else { n };
    let mut inner = Vec::with_capacity(tree.kids(source).len());
    for i in 0..tree.kids(source).len() {
        let child = tree.kids(source)[i];
        inner.push(content(tree, child, base_url, page_url, clean)?);
    }
    let (tag, text) = (tree.name(n).to_string(), tree.text(n).to_string());
    let made = tree.make(kind, &tag, &text, &attrs, &inner);
    markdown_headings::clean_block_controls(tree, made, base_url, page_url)
}
pub fn base(tree: &Tree, root: Id, url: &str) -> R<String> {
    let mut pending = vec![root];
    while let Some(n) = pending.pop() {
        if n != root && frame(tree, n).is_some() {
            continue;
        }
        if tree.tag(n) == t::BASE {
            return Ok(clean_url(tree.at(n, "href"), url)?.filter(|u| !u.is_empty()).unwrap_or_else(|| url.to_string()));
        }
        pending.extend(tree.kids(n).iter().rev());
    }
    Ok(url.to_string())
}
pub fn links(tree: &Tree, root: Id, base_url: &str, clean: &mut Clean) -> R<Vec<String>> {
    let (mut seen, mut result) = (HashSet::new(), vec![]);
    let mut bases = vec![base_url.to_string()];
    let mut pending = vec![(root, 0)];
    while let Some((n, inherited)) = pending.pop() {
        let resolved = match frame(tree, n) {
            Some(url) => {
                let made = base(tree, n, url)?;
                bases.push(made);
                bases.len() - 1
            }
            None => inherited,
        };
        if tree.tag(n) == t::A
            && let Some(url) = clean(tree.at(n, "href"), &bases[resolved])?
            && (url.starts_with("http://") || url.starts_with("https://"))
            && seen.insert(url.clone())
        {
            result.push(url);
        }
        let held = tree.kids(n).iter().rev().filter(|c| !tree.kids(**c).is_empty() || tree.tag(**c) == t::A);
        pending.extend(held.map(|c| (*c, resolved)));
    }
    Ok(result)
}
