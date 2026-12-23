//! `engine.extract.markdown_headings`
use super::{filled, is_text, kids_with, replace_kids};
use crate::data::inline_text::BLOCK_TAGS;
use crate::data::markdown_headings::{HEADINGS, INLINE_WRAPPERS, MARKS, NOTE_ROLES, PERMALINK_CLASSES, PROSE_BLOCKS};
use crate::fail::{Fail, R};
use crate::joint::markdown_headings::page_address;
use crate::names::t;
use crate::patterns::markdown_headings::SUFFIX;
use crate::py::{partition, rstrip, split, strip, strip_of};
use crate::tree::{Change, Id, Kind, Tree};
use crate::url::{clean_url, parse_qsl, unquote, urlsplit};
use std::collections::HashSet;

const BAD_ADDRESS: Fail = Fail::Python("an address Python raises on");

fn words<'t>(tree: &'t Tree, n: Id, name: &str) -> impl Iterator<Item = &'t str> {
    split(tree.at(n, name))
}
fn is_mark(label: &str) -> bool {
    MARKS.contains(&label)
}
/// `plain(node)` without zero width spaces, stripped.
fn label_of(text: &str) -> String {
    strip(&text.replace('\u{200b}', "")).to_string()
}
fn is_title(tree: &Tree, n: Id) -> bool {
    HEADINGS.has(tree.tag(n)) || (tree.tag(n) == t::DT && words(tree, n, "class").any(|c| c == "sig"))
}
fn target(tree: &Tree, n: Id, base: &str, page: &str) -> R<(Option<String>, bool)> {
    let Some(raw) = tree.attr(n, "href") else { return Ok((None, false)) };
    let raw = strip(raw);
    let Some(href) = clean_url(if raw.is_empty() { base } else { raw }, base)?.filter(|h| !h.is_empty()) else {
        return Ok((None, false));
    };
    if tree.attr(n, "role").is_some_and(|r| NOTE_ROLES.contains(&r)) {
        return Ok((None, false));
    }
    let (path, _, fragment) = partition(&href, "#");
    let mut path = path.to_string();
    let mut edit = false;
    if path.contains('?') {
        path = page_address(&path)?.ok_or(BAD_ADDRESS)?;
        let parts = urlsplit(&path)?.ok_or(BAD_ADDRESS)?;
        let fields = parse_qsl(&parts.query, false);
        let get = |name: &str| fields.iter().rev().find(|f| f.0 == name).map(|f| f.1.as_str());
        edit = get("action") == Some("edit")
            && parts.netloc == urlsplit(page)?.ok_or(BAD_ADDRESS)?.netloc
            && (parts.path.ends_with("/index.php") || partition(&path, "?").0 == partition(page, "?").0 || get("section").is_some());
    }
    let same = path == page || page_address(&path)?.ok_or(BAD_ADDRESS)? == page;
    Ok((same.then(|| unquote(fragment)), edit))
}
fn anchors<'t>(tree: &'t Tree, n: Id) -> impl Iterator<Item = &'t str> {
    tree.walk(n).flat_map(move |k| ["id", "name"].into_iter().filter_map(move |key| tree.attr(k, key).filter(|a| !a.is_empty())))
}
fn mark_text(tree: &Tree, n: Id, out: &mut String) {
    let tag = tree.tag(n);
    if tag == t::TEXT {
        out.push_str(tree.text(n));
    } else if is_break(tree, n) {
        out.push(' ');
    } else if INLINE_WRAPPERS.has(tag) || matches!(tag, t::CODE | t::KBD | t::SAMP) {
        for c in tree.kids(n) {
            mark_text(tree, *c, out);
        }
    } else {
        out.push('\u{fffc}');
    }
}
fn is_break(tree: &Tree, n: Id) -> bool {
    tree.tag(n) == t::BR || tree.name(n) == "wbr"
}
/// None for whitespace only, otherwise the block with a single edge permalink removed.
fn trim_block_edge(tree: &mut Tree, n: Id, base: &str, page: &str, step: i32) -> R<Option<Id>> {
    let count = tree.kids(n).len();
    for k in 0..count {
        let i = if step > 0 { k } else { count - 1 - k };
        let child = tree.kids(n)[i];
        if is_break(tree, child) || !filled(tree, child) {
            continue;
        }
        if INLINE_WRAPPERS.has(tree.tag(child)) || (tree.tag(child) == t::A && !tree.has(child, "href")) {
            let Some(trimmed) = trim_block_edge(tree, child, base, page, step)? else { continue };
            if trimmed == child {
                return Ok(Some(n));
            }
            let kids = kids_with(tree, n, i, trimmed);
            return Ok(Some(replace_kids(tree, n, kids)));
        }
        if tree.tag(child) == t::A {
            let mut text = String::new();
            for c in tree.kids(child) {
                mark_text(tree, *c, &mut text);
            }
            if is_mark(&label_of(&text)) && tree.at(child, "href").contains('#') && target(tree, child, base, page)?.0.is_some() {
                let mut kids = tree.kids(n).to_vec();
                kids.remove(i);
                return Ok(Some(replace_kids(tree, n, kids)));
            }
        }
        return Ok(Some(n));
    }
    Ok(None)
}
fn empty_inline(tree: &mut Tree) -> Id {
    tree.element(Kind::Inline, "#text", &[])
}
fn title_inline(tree: &mut Tree, n: Id, ids: &HashSet<String>, base: &str, page: &str, title: &str) -> R<Id> {
    if tree.tag(n) == t::A {
        let (fragment, edit) = target(tree, n, base, page)?;
        let label = label_of(&tree.text_content(n));
        if edit || (fragment.is_some() && is_mark(&label)) {
            return Ok(empty_inline(tree));
        }
        if fragment.is_some_and(|f| f.is_empty() || ids.contains(&f)) {
            if label.is_empty()
                || (label != title
                    && label != strip_of(title, " \u{b6}#\u{a7}\u{1f517}\u{fe0e}\u{fe0f}")
                    && words(tree, n, "class").any(|c| PERMALINK_CLASSES.contains(&c)))
            {
                return Ok(empty_inline(tree));
            }
            return Ok(tree.replace(n, Change { tag: Some("span"), ..Change::default() }));
        }
    }
    if tree.kids(n).is_empty() || matches!(tree.tag(n), t::SUP | t::SUB | t::CODE | t::PRE) {
        return Ok(n);
    }
    let mut kids = tree.kids(n).to_vec();
    for k in &mut kids {
        *k = title_inline(tree, *k, ids, base, page, title)?;
    }
    Ok(replace_kids(tree, n, kids))
}
fn trim_suffix(tree: &mut Tree, n: Id) -> Id {
    if is_text(tree, n) {
        let text = tree.text(n);
        if is_mark(strip(text)) {
            return empty_inline(tree);
        }
        if let Some(found) = SUFFIX.search(rstrip(text)) {
            let short = rstrip(&text[..found.start()]).to_string();
            return tree.replace(n, Change { text: Some(short), ..Change::default() });
        }
        return n;
    }
    let tag = tree.tag(n);
    if !HEADINGS.has(tag) && !matches!(tag, t::DT | t::SPAN | t::B | t::STRONG | t::I | t::EM) {
        return n;
    }
    for i in (0..tree.kids(n).len()).rev() {
        let child = tree.kids(n)[i];
        if !filled(tree, child) {
            continue;
        }
        let trimmed = trim_suffix(tree, child);
        if trimmed != child {
            let kids = kids_with(tree, n, i, trimmed);
            return replace_kids(tree, n, kids);
        }
        break;
    }
    n
}
fn control(tree: &Tree, mut n: Id, ids: &HashSet<String>, base: &str, page: &str) -> R<bool> {
    let paragraph = tree.tag(n) == t::P;
    while matches!(tree.tag(n), t::SPAN | t::P) {
        let mut parts = tree.kids(n).iter().filter(|c| filled(tree, **c));
        match (parts.next(), parts.next()) {
            (Some(only), None) => n = *only,
            _ => return Ok(false),
        }
    }
    if tree.tag(n) != t::A {
        return Ok(false);
    }
    let (fragment, edit) = target(tree, n, base, page)?;
    Ok(edit
        || (!paragraph && fragment.is_some_and(|f| f.is_empty() || ids.contains(&f) || is_mark(strip(&tree.text_content(n))))))
}
/// Standalone controls beside a heading. A link starting a sentence is body content.
fn adjacent(tree: &Tree, children: &[Id], i: usize, step: isize, ids: &HashSet<String>, base: &str, page: &str) -> R<Vec<usize>> {
    let mut found = vec![];
    let mut j = i as isize + step;
    while j >= 0 && (j as usize) < children.len() {
        let node = children[j as usize];
        if control(tree, node, ids, base, page)? {
            found.push(j as usize);
            if tree.tag(node) == t::P {
                break;
            }
        } else if BLOCK_TAGS.has(tree.tag(node)) {
            break;
        } else if filled(tree, node) {
            return Ok(vec![]);
        }
        j += step;
    }
    Ok(found)
}
pub fn clean_block_controls(tree: &mut Tree, mut n: Id, base: &str, page: &str) -> R<Id> {
    if tree.kids(n).is_empty() {
        return Ok(n);
    }
    if PROSE_BLOCKS.has(tree.tag(n)) {
        for step in [1, -1] {
            n = trim_block_edge(tree, n, base, page, step)?.unwrap_or(n);
        }
    } else if tree.tag(n) == t::DIV
        && let Some(anchor) = tree.attr(n, "id").filter(|a| !a.is_empty())
    {
        let mut parts = tree.kids(n).iter().copied().filter(|c| filled(tree, *c));
        if let (Some(pre), Some(link), None) = (parts.next(), parts.next(), parts.next())
            && tree.tag(pre) == t::PRE
            && tree.tag(link) == t::A
            && target(tree, link, base, page)?.0.as_deref() == Some(anchor)
        {
            return Ok(trim_block_edge(tree, n, base, page, -1)?.unwrap_or(n));
        }
    }
    let edit_section = |tree: &Tree, c: Id| tree.has(c, "class") && words(tree, c, "class").any(|w| w == "mw-editsection");
    let titled = tree.kids(n).iter().any(|c| is_title(tree, *c));
    let dropping = tree.kids(n).iter().any(|c| edit_section(tree, *c));
    if !titled && !dropping {
        return Ok(n);
    }
    let mut children: Vec<Id> = tree.kids(n).iter().copied().filter(|c| !edit_section(tree, *c)).collect();
    let mut changed = dropping;
    let mut dropped = HashSet::new();
    let mut section = matches!(tree.tag(n), t::SECTION | t::DIV | t::ARTICLE | t::HEADER)
        .then(|| tree.attr(n, "id").filter(|a| !a.is_empty()).map(str::to_string))
        .flatten();
    for i in 0..children.len() {
        let child = children[i];
        if !is_title(tree, child) {
            continue;
        }
        let mut ids: HashSet<String> = anchors(tree, child).map(str::to_string).collect();
        ids.extend(section.take());
        for step in [-1, 1] {
            dropped.extend(adjacent(tree, &children, i, step, &ids, base, page)?);
        }
        let text = tree.text_content(child);
        let title = title_inline(tree, child, &ids, base, page, strip(&text))?;
        let joined = tree.text_content(title);
        let label = strip(&joined);
        children[i] = if !is_mark(label) && SUFFIX.is(label) { trim_suffix(tree, title) } else { title };
        changed = true;
    }
    if !changed {
        return Ok(n);
    }
    if tree.tag(n) == t::A && children.iter().any(|c| HEADINGS.has(tree.tag(*c))) {
        let (fragment, _) = target(tree, n, base, page)?;
        if fragment.is_some_and(|f| f.is_empty() || anchors(tree, n).any(|a| a == f)) {
            n = tree.replace(n, Change { tag: Some("span"), ..Change::default() });
        }
    }
    let kept = children.into_iter().enumerate().filter(|(i, _)| !dropped.contains(i)).map(|x| x.1).collect();
    Ok(replace_kids(tree, n, kept))
}
pub fn heading_fragment(tree: &mut Tree, mut n: Id, base: &str, page: &str) -> R<Id> {
    if !tree.kids(n).is_empty() {
        let mut kids = tree.kids(n).to_vec();
        for k in &mut kids {
            *k = heading_fragment(tree, *k, base, page)?;
        }
        n = tree.with_kids(n, &kids);
    }
    clean_block_controls(tree, n, base, page)
}
