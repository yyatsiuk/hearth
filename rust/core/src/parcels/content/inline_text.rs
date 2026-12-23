//! `engine.extract.inline_text`
use crate::data::inline_text::{BLOCK_TAGS, BLOCKY, CODE, FLEX, GAP, GAP_SHARE, LETTER, LINE, MARKS, NUMBER_GAP, ONE_LINE, SPACED_SCRIPT_END};
use super::is_text;
use crate::names::t;
use crate::patterns::inline_text::{DIGITS_1, NUMBER, UNSPACED};
use crate::py::{alnum, chars, digit, head, lower, partition, squash, strip, tail};
use crate::tree::{Id, Kind, Rect, Tree};
use crate::url::unquote;

fn edge_text(tree: &Tree, n: Id, last: bool) -> &str {
    let text = tree.text(n);
    if last { text.trim_end_matches('\n') } else { text.trim_start_matches('\n') }
}
fn edge(tree: &Tree, n: Id, last: bool) -> Option<char> {
    if is_text(tree, n) {
        let text = edge_text(tree, n, last);
        return if last { text.chars().next_back() } else { text.chars().next() };
    }
    let kids = tree.kids(n);
    if last { kids.iter().rev().find_map(|k| edge(tree, *k, last)) } else { kids.iter().find_map(|k| edge(tree, *k, last)) }
}
fn touch(left: Option<char>, right: Option<char>) -> bool {
    match (left, right) {
        (Some(l), Some(r)) if alnum(l) && alnum(r) => i64::from(u32::from(l.max(r))) < SPACED_SCRIPT_END,
        _ => false,
    }
}
fn inline(tree: &Tree, n: Id) -> bool {
    is_text(tree, n) || !BLOCK_TAGS.has(tree.tag(n))
}
/// The nodes from the text that holds the edge character up to this one.
fn chain(tree: &Tree, n: Id, last: bool, found: &mut Vec<Id>) -> bool {
    let held = if is_text(tree, n) {
        !edge_text(tree, n, last).is_empty()
    } else if last {
        tree.kids(n).iter().rev().any(|k| chain(tree, *k, last, found))
    } else {
        tree.kids(n).iter().any(|k| chain(tree, *k, last, found))
    };
    if held {
        found.push(n);
    }
    held
}
fn real(tree: &Tree, n: Id) -> Option<Rect> {
    let rect = tree.rect(n)?;
    if rect.h <= 0.0 {
        return None;
    }
    let letters = chars(strip(tree.text(n))).min(4);
    (rect.w >= LETTER * rect.h * letters as f64).then_some(rect)
}
fn shown_apart(tree: &Tree, left: Id, right: Id, numbers: bool) -> bool {
    let (mut first, mut second) = (vec![], vec![]);
    chain(tree, left, true, &mut first);
    chain(tree, right, false, &mut second);
    // The text node was found first.
    let a = first.first().and_then(|n| real(tree, *n));
    let b = second.first().and_then(|n| real(tree, *n));
    let (Some(a), Some(b)) = (a, b) else { return false };
    let mut buffer = [0; 4];
    if edge(tree, right, false).is_some_and(|c| UNSPACED.starts(c.encode_utf8(&mut buffer)).is_some()) {
        return false;
    }
    let mut nodes = first.iter().chain(&second);
    if nodes.clone().any(|n| MARKS.has(tree.tag(*n))) {
        return false;
    }
    if a.h < ONE_LINE * b.h && b.y >= a.y + LINE * a.h {
        return true;
    }
    if nodes.any(|n| tree.style(*n, "display").is_some_and(|d| BLOCKY.contains(&d))) {
        return false;
    }
    let share = if numbers { NUMBER_GAP } else { GAP_SHARE };
    b.x - (a.x + a.w) > GAP.max(share * a.h.min(b.h))
}
fn apart(tree: &Tree, left: Id, right: Id, flex: bool, numbers: bool) -> bool {
    (flex && !numbers) || shown_apart(tree, left, right, numbers)
}
/// The children with the spaces put in, or None when none is needed.
fn gapped(tree: &mut Tree, children: &[Id], flex: bool) -> Option<Vec<Id>> {
    let mut result: Option<Vec<Id>> = None;
    let mut previous: Option<Id> = None;
    for (i, &child) in children.iter().enumerate() {
        if let Some(before) = previous
            && inline(tree, before)
            && inline(tree, child)
        {
            let (end, start) = (edge(tree, before, true), edge(tree, child, false));
            if touch(end, start) {
                let numbers = end.is_some_and(digit) && start.is_some_and(digit);
                if apart(tree, before, child, flex, numbers) {
                    let rect = tree.rect(child);
                    let gap = tree.text_node(Kind::Dom, " ", rect);
                    result.get_or_insert_with(|| children[..i].to_vec()).push(gap);
                }
            }
        }
        if let Some(made) = result.as_mut() {
            made.push(child);
        }
        if tree.name(child) != "#comment" {
            previous = Some(child);
        }
    }
    result
}
fn phone_number(tree: &Tree, n: Id) -> String {
    let href = tree.at(n, "href");
    if tree.tag(n) != t::A || lower(head(href, 4)) != "tel:" {
        return String::new();
    }
    let decoded = unquote(crate::py::from(href, 4));
    let number = squash(partition(&decoded, ";").0);
    if NUMBER.starts(&number).is_some() { number } else { String::new() }
}
fn digits(text: &str) -> String {
    DIGITS_1.put(text, "").into_owned()
}
fn with_number(tree: &mut Tree, n: Id, mut children: Vec<Id>) -> Vec<Id> {
    let number = phone_number(tree, n);
    if number.is_empty() {
        return children;
    }
    let all = tree.text_content(n);
    let label = strip(&all);
    if label.is_empty() || digits(label).contains(tail(&digits(&number), 7)) {
        return children;
    }
    let rect = tree.rect(n);
    children.push(tree.text_node(Kind::Dom, &format!(" {number}"), rect));
    children
}
pub fn spaced(tree: &mut Tree, n: Id, in_code: bool) -> Id {
    let in_code = in_code || CODE.has(tree.tag(n));
    let mut children = tree.kids(n).to_vec();
    for child in &mut children {
        *child = spaced(tree, *child, in_code);
    }
    if !in_code {
        let flex = tree.style(n, "display").is_some_and(|d| FLEX.contains(&d));
        if let Some(made) = gapped(tree, &children, flex) {
            children = made;
        }
    }
    let children = with_number(tree, n, children);
    tree.with_kids(n, &children)
}
