//! `engine.detect.login_teaser`
use crate::data::detect_constants::TEASER_UNITS;
use crate::data::detect_login_teaser::{ASIDE_ROLES, ASIDE_TAGS, HOLDERS, LABEL_CHARS, LABEL_NODES};
use crate::fail::R;
use crate::joint::detect_subscription::skipped;
use crate::names::t;
use crate::page::Page;
use crate::parcels::signs::surface;
use crate::patterns::detect_login_teaser::{CUE, PROMPT};
use crate::py::{chars, squash};
use crate::tree::{Id, Tree};
use std::rc::Rc;

fn label(tree: &Tree, node: Id) -> R<Option<String>> {
    let mut parts: Vec<&str> = vec![];
    for (count, (item, _)) in surface(tree, node)?.into_iter().enumerate() {
        if count as i64 >= LABEL_NODES {
            return Ok(None);
        }
        if tree.rect(item).is_some() && !tree.text(item).is_empty() {
            parts.push(tree.text(item));
        }
    }
    let text = squash(&parts.join(" "));
    Ok((chars(&text) as i64 <= LABEL_CHARS).then_some(text))
}
pub fn login_preview(tree: &Tree, snapshot: &Page, read: i64) -> R<bool> {
    if read >= TEASER_UNITS {
        return Ok(false);
    }
    let mut pending: Vec<(Id, Rc<[Id]>)> = vec![(snapshot.root, Rc::from([]))];
    while let Some((node, above)) = pending.pop() {
        if skipped(tree, node, |tag| ASIDE_TAGS.has(tag)) || tree.attr(node, "role").is_some_and(|r| ASIDE_ROLES.contains(&r)) {
            continue;
        }
        if tree.tag(node) == t::TEXT && tree.rect(node).is_some() && CUE.is(tree.text(node)) {
            for holder in std::iter::once(node).chain(above.iter().rev().copied()) {
                if let Some(found) = label(tree, holder)?
                    && PROMPT.whole(found.trim_end_matches([' ', '.', '!'])).is_some()
                {
                    return Ok(true);
                }
            }
        }
        let mut nearest: Vec<Id> = above[above.len().saturating_sub(HOLDERS as usize - 1)..].to_vec();
        nearest.push(node);
        let nearest: Rc<[Id]> = nearest.into();
        pending.extend(tree.kids(node).iter().rev().map(|child| (*child, Rc::clone(&nearest))));
    }
    Ok(false)
}
