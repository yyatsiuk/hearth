//! `engine.extract.product.sections` and `engine.extract.product.summaries`
use crate::data::product_sections::{HEADINGS, SLOTS};
use crate::fail::{Fail, R};
use crate::names::t;
use crate::parcels::panels::has_following_body;
use crate::patterns::product_summaries::{PLACE_PRODUCT_SUMMARIES_1, SELLER};
use crate::py::{head, squash, strip};
use crate::tree::{Change, Id, Kind, Tree};
use std::collections::{HashMap, HashSet};

fn children(tree: &Tree, n: Id) -> Vec<Id> {
    let shown = |c: Id| tree.tag(c) != t::COMMENT && (tree.tag(c) != t::TEXT || !strip(tree.text(c)).is_empty());
    tree.kids(n).iter().copied().filter(|&c| shown(c)).collect()
}

fn empty_heading(tree: &Tree, region: Id) -> Option<Id> {
    if tree.tag(region) != t::SECTION && tree.attr(region, "role") != Some("region") {
        return None;
    }
    let contents = children(tree, region);
    if contents.len() != 2 || !SLOTS.has(tree.tag(contents[1])) {
        return None;
    }
    let (mut header, slot) = (contents[0], contents[1]);
    if matches!(tree.tag(header), t::DIV | t::HEADER) {
        let hs = children(tree, header);
        if hs.len() == 1 {
            header = hs[0];
        }
    }
    if !HEADINGS.has(tree.tag(header))
        || strip(&tree.text_content(header)).is_empty()
        || tree.walk(header).any(|n| matches!(tree.tag(n), t::IMG | t::A))
    {
        return None;
    }
    let nodes = tree.all(slot);
    if nodes.iter().any(|&n| !(SLOTS.has(tree.tag(n)) || matches!(tree.tag(n), t::TEXT | t::LABEL | t::COMMENT))) {
        return None;
    }
    let content = tree.text_content(slot);
    let value = strip(&content);
    let empty_output = |n: Id| tree.tag(n) == t::OUTPUT && strip(&tree.text_content(n)).is_empty();
    if !value.is_empty() && !(value.ends_with([':', '\u{ff1a}']) && nodes.iter().any(|&n| empty_output(n))) {
        return None;
    }
    Some(header)
}

fn parents_of(tree: &Tree, nodes: &[Id]) -> HashMap<Id, Id> {
    let mut parents = HashMap::new();
    for &n in nodes {
        for &c in tree.kids(n) {
            parents.insert(c, n);
        }
    }
    parents
}

fn prune(tree: &mut Tree, n: Id, gone: &HashSet<Id>) -> Id {
    let kids = tree.kids(n).to_vec();
    let mut kept = Vec::with_capacity(kids.len());
    for c in kids {
        if !gone.contains(&c) {
            kept.push(prune(tree, c, gone));
        }
    }
    tree.with_kids(n, &kept)
}

pub fn prune_empty_product_sections(tree: &mut Tree, root: Id) -> R<(Id, Vec<String>)> {
    let candidates: Vec<(Id, Id)> = tree.walk(root).filter_map(|n| empty_heading(tree, n).map(|h| (n, h))).collect();
    if candidates.is_empty() {
        return Ok((root, vec![]));
    }
    let parents = parents_of(tree, &tree.all(root));
    let bodies = HashMap::new();
    let mut gone = HashSet::new();
    let mut missing: Vec<(Id, String)> = vec![];
    for (n, h) in candidates {
        if !has_following_body(tree, n, Some(h), &parents, &bodies)? && gone.insert(n) {
            let label = squash(&tree.text_content(h));
            missing.push((n, head(&label, 80).to_string()));
        }
    }
    if missing.is_empty() {
        return Ok((root, vec![]));
    }
    let made = if gone.contains(&root) { tree.element(Kind::Dom, "body", &[]) } else { prune(tree, root, &gone) };
    Ok((made, missing.into_iter().map(|m| m.1).collect()))
}

fn text(tree: &Tree, n: Id) -> String {
    squash(&tree.text_content(n))
}

fn fields(tree: &Tree, nodes: &[Id]) -> Vec<String> {
    let mut out = vec![];
    for &n in nodes {
        if let Some(title) = tree.attr(n, "title").filter(|t| !t.is_empty()) {
            let shown = text(tree, n);
            if squash(title) == shown {
                out.push(shown);
            }
        }
    }
    out
}

fn field_preview(tree: &Tree, short: Id, full: Id) -> R<bool> {
    let earlier = tree.all(short);
    let plain = |n: Id| matches!(tree.tag(n), t::DIV | t::P | t::SPAN | t::SECTION | t::TEXT) || HEADINGS.has(tree.tag(n));
    if earlier.iter().any(|&n| !plain(n)) {
        return Ok(false);
    }
    let preview = fields(tree, &earlier);
    if preview.len() < 4 || preview.len() % 2 != 0 {
        return Ok(false);
    }
    let heading = earlier.iter().copied().find(|&n| HEADINGS.has(tree.tag(n))).ok_or(Fail::Python("a preview without a heading"))?;
    let printed: String = std::iter::once(text(tree, heading)).chain(preview.iter().cloned()).collect();
    if squash(&printed).replace(' ', "") != text(tree, short).replace(' ', "") {
        return Ok(false);
    }
    let fields = fields(tree, &tree.all(full));
    let pairs: HashSet<(&str, &str)> = fields.chunks_exact(2).map(|p| (p[0].as_str(), p[1].as_str())).collect();
    Ok(fields.len() > preview.len() && preview.chunks_exact(2).all(|p| pairs.contains(&(p[0].as_str(), p[1].as_str()))))
}

fn seller_card(tree: &Tree, root: Id, section: Id, before_title: &[Id], parents: &HashMap<Id, Id>) -> Option<Id> {
    let links: HashSet<(&str, String)> = tree
        .walk(section)
        .filter(|&n| tree.tag(n) == t::A && !tree.at(n, "href").trim_matches('#').is_empty())
        .map(|n| (tree.at(n, "href"), text(tree, n)))
        .filter(|l| !l.1.is_empty())
        .collect();
    for &node in before_title {
        if tree.tag(node) != t::A {
            continue;
        }
        let own = text(tree, node);
        if !tree.attr(node, "href").is_some_and(|h| links.contains(&(h, own.clone()))) {
            continue;
        }
        let mut card = node;
        while let Some(&parent) = parents.get(&card) {
            if parent == root {
                break;
            }
            card = parent;
            let nodes = tree.all(card);
            if nodes.iter().any(|&n| tree.tag(n) == t::H1 || HEADINGS.has(tree.tag(n))) {
                break;
            }
            if text(tree, card).starts_with(&own) && nodes.iter().any(|&n| tree.tag(n) == t::A && SELLER.is(&text(tree, n))) {
                return Some(card);
            }
        }
    }
    None
}

fn arrange(tree: &mut Tree, n: Id, removed: &HashSet<Id>, append: &HashMap<Id, Id>) -> Id {
    let kids = tree.kids(n).to_vec();
    let mut kept = Vec::with_capacity(kids.len());
    for c in kids {
        if !removed.contains(&c) {
            kept.push(arrange(tree, c, removed, append));
        }
    }
    let result = tree.with_kids(n, &kept);
    match append.get(&n) {
        Some(&extra) => {
            let mut kids = tree.kids(result).to_vec();
            kids.push(extra);
            tree.replace(result, Change { kids: Some(kids), ..Change::default() })
        }
        None => result,
    }
}

pub fn place_product_summaries(tree: &mut Tree, root: Id) -> R<Id> {
    let nodes = tree.all(root);
    let parents = parents_of(tree, &nodes);
    let mut prior: HashMap<String, Vec<Id>> = HashMap::new();
    let mut removed: HashSet<Id> = HashSet::new();
    let mut append: HashMap<Id, Id> = HashMap::new();
    let mut counts: HashMap<String, (Id, String)> = HashMap::new();
    let title = nodes.iter().position(|&n| tree.tag(n) == t::H1).unwrap_or(0);
    for (index, &heading) in nodes.iter().enumerate() {
        if let &[first, second] = tree.kids(heading) {
            if tree.tag(first) == t::TEXT && tree.tag(second) == t::SPAN {
                let count = text(tree, second);
                if PLACE_PRODUCT_SUMMARIES_1.whole(&count).is_some() && tree.walk(second).all(|n| matches!(tree.tag(n), t::SPAN | t::TEXT)) {
                    counts.insert(strip(tree.text(first)).to_string(), (heading, count));
                }
            }
        }
        if !HEADINGS.has(tree.tag(heading)) {
            continue;
        }
        let name = text(tree, heading);
        let Some(&section) = parents.get(&heading) else { continue };
        if name.is_empty() {
            continue;
        }
        if let Some((summary, count)) = counts.get(&name).cloned() {
            let group = if tree.kids(section).len() > 1 { Some(section) } else { parents.get(&section).copied() };
            let wanted = crate::py::int(count.trim_matches(['(', ')']));
            let matched = group.is_some_and(|group| {
                tree.kids(group).iter().any(|&c| {
                    c != heading
                        && c != section
                        && Some(tree.kids(c).len() as i64) == wanted
                        && tree.kids(c).iter().all(|&row| !text(tree, row).is_empty())
                })
            });
            if matched {
                removed.insert(summary);
                let rect = tree.rect(heading);
                let extra = tree.text_node(Kind::Dom, &format!(" {count}"), rect);
                append.insert(heading, extra);
                counts.remove(&name);
            }
        }
        if SELLER.is(&name)
            && 0 < title
            && title < index
            && tree.kids(section).iter().copied().find(|&c| !text(tree, c).is_empty()) == Some(heading)
        {
            if let Some(card) = seller_card(tree, root, section, &nodes[..title], &parents) {
                if !removed.contains(&card) {
                    removed.insert(card);
                    append.insert(section, card);
                }
            }
        }
        let earlier = prior.entry(name).or_default();
        for &candidate in earlier.iter() {
            if field_preview(tree, candidate, section)? {
                removed.insert(candidate);
            }
        }
        earlier.push(section);
    }
    if removed.is_empty() {
        return Ok(root);
    }
    Ok(arrange(tree, root, &removed, &append))
}
