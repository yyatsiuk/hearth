//! `engine.extract.statute_headings`
use super::{is_text, new_node, statute};
use crate::fail::R;
use crate::names::t;
use crate::py::{chars, squash, strip};
use crate::tree::{Change, Id, Kind, Tree};

fn bold(tree: &Tree, n: Id) -> bool {
    matches!(tree.tag(n), t::STRONG | t::B)
}
/// A bold provision label on its own line followed by its short caption.
pub fn paragraph_level(tree: &Tree, n: Id) -> R<Option<i64>> {
    if tree.tag(n) != t::P {
        return Ok(None);
    }
    let mut children = tree.kids(n);
    if children.len() == 1 && bold(tree, children[0]) {
        children = tree.kids(children[0]);
    } else if !matches!(tree.style(n, "font-weight").unwrap_or(""), "bold" | "700" | "800" | "900") {
        return Ok(None);
    }
    if tree.walk(n).any(|c| tree.tag(c) == t::A && !tree.at(c, "href").is_empty()) {
        return Ok(None);
    }
    let breaks = children.iter().filter(|c| tree.tag(**c) == t::BR).count();
    if breaks != 1 {
        return Ok(None);
    }
    let (mut label, mut caption) = (String::new(), String::new());
    let mut second = false;
    for &child in children {
        if tree.tag(child) == t::BR {
            second = true;
        } else {
            tree.text_into(child, if second { &mut caption } else { &mut label });
        }
    }
    if !(1..=240).contains(&chars(strip(&caption))) {
        return Ok(None);
    }
    statute::caption_level(&label)
}
/// A dense body can start immediately after the page's own provision heading.
pub fn with_adjacent_heading(tree: &mut Tree, root: Id, selected: Id) -> Id {
    if root == selected || tree.walk(selected).any(|n| tree.tag(n) == t::H1) {
        return selected;
    }
    let (mut heading, mut last_text) = (None, None);
    for n in tree.walk(root) {
        if n == selected {
            break;
        }
        if tree.tag(n) == t::H1 {
            heading = Some(n);
        }
        if is_text(tree, n) && !strip(tree.text(n)).is_empty() {
            last_text = Some(n);
        }
    }
    let Some(heading) = heading else { return selected };
    if !tree.walk(heading).any(|n| Some(n) == last_text) {
        return selected;
    }
    let texts: Vec<&str> = tree.walk(heading).map(|n| tree.text(n)).collect();
    let title = squash(&texts.join(" "));
    if !statute::heading_id(&title, true).is_some_and(|r| !r.0.is_empty()) {
        return selected;
    }
    new_node(tree, Kind::Dom, "div", &[heading, selected])
}
pub fn as_heading(tree: &mut Tree, n: Id) -> R<Id> {
    let Some(level) = paragraph_level(tree, n)? else { return Ok(n) };
    let mut children = tree.kids(n);
    if children.len() == 1 && bold(tree, children[0]) {
        children = tree.kids(children[0]);
    }
    let kids = children.to_vec();
    Ok(tree.replace(n, Change { tag: Some(&format!("h{level}")), kids: Some(kids), ..Change::default() }))
}
