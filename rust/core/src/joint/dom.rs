//! Reading and rewriting the page tree.

/// `engine.extract.text_leaf`
pub mod text_leaf {
    use crate::names::t;
    use crate::tree::{Id, Tree};
    use std::collections::HashMap;

    pub fn bare_text(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::TEXT && tree.attrs(n).len() == 0 && tree.kids(n).is_empty()
    }
    /// Whether the visibility walk has nothing to ask of the children but which are shown.
    pub fn only_text<T>(tree: &Tree, n: Id, named: &HashMap<Id, T>) -> bool {
        tree.kids(n).iter().all(|k| bare_text(tree, *k) && (named.is_empty() || !named.contains_key(k)))
    }
    pub fn shown_texts(tree: &Tree, n: Id, reveal: bool, deferred: bool) -> Vec<Id> {
        tree.kids(n).iter().copied().filter(|k| text_shows(tree, *k, reveal, deferred)).collect()
    }
    /// Whether the node's own computed style keeps it from being seen.
    pub fn hidden_by_style(tree: &Tree, n: Id) -> bool {
        tree.styles(n).any(|(k, v)| match k {
            "visibility" => matches!(v, "hidden" | "collapse"),
            "display" => v == "none",
            "opacity" => v == "0" && !tree.seen(n),
            _ => false,
        })
    }
    pub fn text_shows(tree: &Tree, n: Id, reveal: bool, deferred: bool) -> bool {
        reveal || (!hidden_by_style(tree, n) && (tree.boxed(n) || deferred || tree.style(n, "content-visibility") == Some("auto")))
    }
}

/// `engine.snapshot.collapsed_tables`
pub mod snapshot_collapsed_tables {
    use crate::data::snapshot_collapsed_tables::CONTROL_TAGS;
    use crate::names::t;
    use crate::py::{split, squash};
    use crate::tree::{Id, Tree};
    use std::collections::HashSet;

    /// The words under a node, whitespace folded.
    pub fn text(tree: &Tree, n: Id) -> String {
        squash(&tree.text_content(n))
    }
    pub fn hidden(tree: &Tree, n: Id, laid_out: bool) -> bool {
        tree.style(n, "display") == Some("none")
            || matches!(tree.style(n, "visibility"), Some("hidden" | "collapse"))
            || tree.has(n, "hidden")
            || tree.attr(n, "aria-hidden") == Some("true")
            || (laid_out && !tree.boxed(n))
            || tree.attr(n, "style").is_some_and(|s| s.replace(' ', "").contains("display:none"))
    }
    /// The table's own rows, and whether each is hidden, itself or by its row group.
    pub fn rows(tree: &Tree, table: Id, laid_out: bool) -> Vec<(Id, bool)> {
        let mut pending: Vec<(Id, bool)> = tree.kids(table).iter().rev().map(|k| (*k, false)).collect();
        let mut out = vec![];
        while let Some((n, outer)) = pending.pop() {
            if tree.tag(n) == t::TABLE {
                continue;
            }
            let hides = outer || hidden(tree, n, laid_out);
            if tree.tag(n) == t::TR {
                out.push((n, hides));
            } else {
                pending.extend(tree.kids(n).iter().rev().map(|k| (*k, hides)));
            }
        }
        out
    }
    pub fn ids(tree: &Tree, table: Id) -> HashSet<&str> {
        tree.walk(table).filter_map(|n| tree.attr(n, "id")).filter(|i| !i.is_empty()).collect()
    }
    pub fn descendants(tree: &Tree, zone: Id) -> Vec<Id> {
        let (mut pending, mut out) = (vec![zone], vec![]);
        while let Some(n) = pending.pop() {
            if tree.tag(n) != t::TABLE || n == zone {
                out.push(n);
                pending.extend(tree.kids(n).iter().rev());
            }
        }
        out
    }
    pub fn closed_control(tree: &Tree, n: Id, inside: &HashSet<&str>, laid_out: bool) -> bool {
        tree.attr(n, "aria-expanded") == Some("false")
            && (CONTROL_TAGS.has(tree.tag(n)) || tree.attr(n, "role") == Some("button"))
            && tree.attr(n, "aria-haspopup").unwrap_or("false") == "false"
            && !hidden(tree, n, laid_out)
            && split(tree.at(n, "aria-controls")).all(|i| inside.contains(i))
    }
    /// The control that holds back this table's other rows, and the caption or row it stands in.
    pub fn collapsed_table(tree: &Tree, n: Id) -> Option<(Id, Id)> {
        if tree.tag(n) != t::TABLE {
            return None;
        }
        let laid_out = tree.boxed(n);
        let rows = rows(tree, n, laid_out);
        let shown: Vec<Id> = rows.iter().filter(|r| !r.1).map(|r| r.0).collect();
        if shown.len() > 1 || !rows.iter().any(|r| r.1 && !text(tree, r.0).is_empty()) {
            return None;
        }
        let captions = tree.kids(n).iter().copied().filter(|c| tree.tag(*c) == t::CAPTION && !hidden(tree, *c, laid_out));
        let inside = ids(tree, n);
        captions.chain(shown).find_map(|zone| {
            descendants(tree, zone).into_iter().find(|i| closed_control(tree, *i, &inside, laid_out)).map(|i| (i, zone))
        })
    }
    /// The tree without `target`; a node above it is always a new one, as in Python.
    pub fn without(tree: &mut Tree, n: Id, target: Id) -> Id {
        let kids = tree.kids(n).to_vec();
        if kids.contains(&target) {
            let rest: Vec<Id> = kids.into_iter().filter(|k| *k != target).collect();
            return tree.with_kids(n, &rest);
        }
        let made: Vec<Id> = kids.into_iter().map(|k| without(tree, k, target)).collect();
        tree.with_kids(n, &made)
    }
    /// The table without its toggle, or None when its rows are not behind a control.
    pub fn opened_table(tree: &mut Tree, n: Id) -> Option<Id> {
        let (control, zone) = collapsed_table(tree, n)?;
        let label = text(tree, control);
        if label.is_empty() || label == text(tree, zone) {
            return Some(n);
        }
        Some(without(tree, n, control))
    }
}

/// `engine.snapshot.dom`. `text_content` and `with_children` are methods of the tree.
pub mod snapshot_dom {
    use super::snapshot_collapsed_tables::collapsed_table;
    use crate::data::snapshot_dom::MAX_DEPTH;
    use crate::names::t;
    use crate::py::lower;
    use crate::tree::{Change, Id, Tree};

    /// The texts below a node as bare nodes, without hidden or script text.
    pub fn flat_text(tree: &mut Tree, root: Id) -> Vec<Id> {
        let (mut out, mut pending) = (vec![], vec![(root, false)]);
        while let Some((n, reveal)) = pending.pop() {
            let reveal = reveal || tree.tag(n) == t::DETAILS || tree.attr(n, "role") == Some("tabpanel");
            if matches!(tree.tag(n), t::SCRIPT | t::STYLE | t::TEMPLATE | t::NOSCRIPT | t::HEAD) {
                continue;
            }
            if super::text_leaf::hidden_by_style(tree, n) && !reveal {
                continue;
            }
            pending.extend(tree.kids(n).iter().rev().map(|k| (*k, reveal)));
            if !tree.text(n).is_empty() {
                out.push(tree.replace(n, Change { tag: Some("#text"), kids: Some(vec![]), ..Change::default() }));
            }
        }
        out
    }
    /// Whether any node at the depth limit still has children.
    pub fn too_deep(tree: &Tree, root: Id) -> bool {
        let mut level = vec![root];
        for _ in 0..MAX_DEPTH {
            level = level.iter().flat_map(|n| tree.kids(*n)).copied().collect();
            if level.is_empty() {
                return false;
            }
        }
        level.iter().any(|n| !tree.kids(*n).is_empty())
    }
    pub fn flatten_dom(tree: &mut Tree, root: Id) -> Id {
        if too_deep(tree, root) { flat(tree, root, 0) } else { root }
    }
    fn flat(tree: &mut Tree, n: Id, depth: i64) -> Id {
        let kids = tree.kids(n).to_vec();
        if depth >= MAX_DEPTH && !kids.is_empty() {
            let texts = kids.into_iter().flat_map(|k| flat_text(tree, k)).collect();
            return tree.replace(n, Change { kids: Some(texts), ..Change::default() });
        }
        let made: Vec<Id> = kids.into_iter().map(|k| flat(tree, k, depth + 1)).collect();
        tree.with_kids(n, &made)
    }
    pub fn revealable(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::DETAILS
            || tree.attr(n, "role") == Some("tabpanel")
            || tree.attr(n, "class").is_some_and(|c| lower(c).contains("accordion"))
            || collapsed_table(tree, n).is_some()
    }
}

/// `engine.extract.page_share`
pub mod page_share {
    use super::super::story_lists::prose_chars;
    use crate::data::page_share::DROPPED_LINKS;
    use crate::data::story_lists::BODY_MIN;
    use crate::names::t;
    use crate::py::{chars, strip};
    use crate::tree::{Id, Tree};

    /// Characters of text under `n`, blanks around each piece left out. `boxed`: only text that was drawn.
    pub fn shown_chars(tree: &Tree, n: Id, boxed: bool) -> usize {
        tree.walk(n).filter(|k| !boxed || tree.boxed(*k)).map(|k| chars(strip(tree.text(k)))).sum()
    }
    pub fn link_chars(tree: &Tree, n: Id) -> usize {
        if tree.tag(n) == t::A {
            return shown_chars(tree, n, false);
        }
        tree.kids(n).iter().map(|k| link_chars(tree, *k)).sum()
    }
    pub fn story_kept(tree: &Tree, shown: Id, selected: Id) -> bool {
        if (prose_chars(tree, selected) as i64) < BODY_MIN {
            return false;
        }
        let dropped = shown_chars(tree, shown, false) as i64 - shown_chars(tree, selected, false) as i64;
        let links = link_chars(tree, shown) as i64 - link_chars(tree, selected) as i64;
        dropped > 0 && links as f64 >= dropped as f64 * DROPPED_LINKS
    }
}

/// `engine.content`. `plain` is `tree.text_content`, `content_units` is `py::units`.
pub mod content {
    use crate::names::t;
    use crate::tree::{Id, Tree};

    /// The text with a blank on each side of a block or line break.
    pub fn readable_text(tree: &Tree, n: Id) -> String {
        let mut out = String::new();
        readable_into(tree, n, &mut out);
        out
    }
    fn readable_into(tree: &Tree, n: Id, out: &mut String) {
        let apart = tree.is_block(n) || tree.tag(n) == t::BR;
        if apart {
            out.push(' ');
        }
        out.push_str(tree.text(n));
        for k in tree.kids(n) {
            readable_into(tree, *k, out);
        }
        if apart {
            out.push(' ');
        }
    }
}
