//! `engine.extract.product.grids`
use crate::data::product_grids::{CARDS, CONTAINERS, HEADINGS, MAX_CARDS_SHOWN, SKIP};
use crate::data::result_cards::CARD_ITEM;
use crate::fail::{Fail, R};
use crate::joint::json::J;
use crate::joint::page_completeness::visible;
use crate::joint::product_price::money;
use crate::joint::product_text_price::amounts;
use crate::joint::structured_data::schema_types;
use crate::joint::text_links::clean_url;
use crate::names::t;
use crate::page::Page;
use crate::patterns::product_grids::RELATED;
use crate::py::{every, decimal, fold, split, squash, strip};
use crate::tree::{Change, Id, Kind, Tree};
use crate::url::urlsplit;
use std::collections::{HashMap, HashSet};

type Parents = HashMap<Id, Id>;

fn children(tree: &Tree, n: Id) -> Vec<Id> {
    tree.kids(n).iter().copied().filter(|&c| tree.tag(c) != t::TEXT || !strip(tree.text(c)).is_empty()).collect()
}

fn only_content(tree: &Tree, mut n: Id) -> Id {
    while matches!(tree.tag(n), t::DIV | t::SPAN | t::SECTION) {
        let kids = children(tree, n);
        if kids.len() != 1 {
            break;
        }
        n = kids[0];
    }
    n
}

fn has_text(tree: &Tree, n: Id) -> bool {
    !strip(&tree.text_content(n)).is_empty()
}

fn heading_price(tree: &Tree, root: Id) -> bool {
    let headings: Vec<Id> = visible(tree, root).into_iter().filter(|&n| tree.tag(n) == t::H1 && has_text(tree, n)).collect();
    if headings.len() != 1 {
        return false;
    }
    for parent in tree.walk(root) {
        if !(CONTAINERS.has(tree.tag(parent)) || tree.tag(parent) == t::BODY) {
            continue;
        }
        let kids = children(tree, parent);
        for pair in kids.windows(2) {
            let (left, right) = (pair[0], pair[1]);
            let control = |n: Id| SKIP.has(tree.tag(n)) || matches!(tree.tag(n), t::A | t::BUTTON | t::INPUT | t::SELECT);
            if only_content(tree, left) == headings[0]
                && tree.boxed(right)
                && !tree.walk(right).any(control)
                && money(&tree.text_content(right)).is_some()
            {
                return true;
            }
        }
    }
    false
}

pub fn product_identity(tree: &Tree, page: &Page) -> R<Option<&'static str>> {
    let Some(data) = super::data::product_data(tree, page, true)? else { return Ok(None) };
    let source = data.sources.first().map_or("", |s| s.0.as_str());
    if matches!(source, "page heading" | "page title") {
        return Ok((data.unused_reason.is_empty() && heading_price(tree, page.root)).then_some("heading"));
    }
    Ok(Some("metadata"))
}

fn refused() -> Fail {
    Fail::Python("an address that urlsplit refuses")
}

fn target(href: &str, base: &str, declared_product: bool) -> R<String> {
    let Some(url) = clean_url(href, base)? else { return Ok(String::new()) };
    if url.is_empty() || href.starts_with('#') || !(url.starts_with("https://") || url.starts_with("http://")) {
        return Ok(String::new());
    }
    let dest = urlsplit(&url)?.ok_or_else(refused)?;
    let own = urlsplit(base)?.ok_or_else(refused)?;
    let path: Vec<&str> = dest.path.trim_matches('/').split('/').collect();
    let here: Vec<&str> = own.path.trim_matches('/').split('/').collect();
    if dest.netloc == own.netloc && path == here {
        return Ok(String::new());
    }
    fn route<'a, 'b>(p: &'a [&'b str]) -> &'a [&'b str] {
        let drop = if p.len() > 2 && every(p[p.len() - 1], decimal) { 2 } else { 1 };
        &p[..p.len().saturating_sub(drop)]
    }
    let (a, b) = (route(&path), route(&here));
    if !declared_product && (dest.netloc != own.netloc || a.is_empty() || a != b) {
        return Ok(String::new());
    }
    Ok(format!("{}/{}", dest.netloc, dest.path.trim_matches('/')))
}

fn has_word(tree: &Tree, n: Id, attr: &str, word: &str) -> bool {
    split(tree.at(n, attr)).any(|w| w == word)
}

fn choice(tree: &Tree, n: Id) -> bool {
    matches!(tree.attr(n, "role"), Some("radio" | "option")) || has_word(tree, n, "itemprop", "hasVariant")
}

fn card_key(tree: &Tree, n: Id, base: &str) -> R<String> {
    if !CARDS.has(tree.tag(n)) {
        return Ok(String::new());
    }
    let words = J::List(split(tree.at(n, "itemtype")).map(|w| J::Str(w.into())).collect());
    let declared_product = schema_types(&words).contains(&"Product");
    let bound = tree.has(n, CARD_ITEM);
    let mut targets: Option<String> = None;
    let mut pieces: Vec<&str> = vec![];
    for child in tree.walk(n) {
        if tree.tag(child) == t::H1 || SKIP.has(tree.tag(child)) || choice(tree, child) {
            return Ok(String::new());
        }
        let href = tree.attr(child, if tree.tag(child) == t::A { "href" } else { "data-href" });
        if let Some(href) = href.filter(|h| !h.is_empty()) {
            if !(bound && targets.is_some()) {
                let key = target(href, base, declared_product)?;
                if key.is_empty() || targets.as_ref().is_some_and(|held| *held != key) {
                    return Ok(String::new());
                }
                targets = Some(key);
            }
        }
        let text = strip(tree.text(child));
        if !text.is_empty() {
            pieces.push(text);
        }
    }
    Ok(match targets {
        Some(key) if !amounts(&pieces.join(" ")).is_empty() => key,
        _ => String::new(),
    })
}

fn pictured_name(tree: &Tree, card: Id) -> String {
    let nodes = tree.all(card);
    let images: Vec<Id> = nodes.iter().copied().filter(|&n| tree.tag(n) == t::IMG).collect();
    let bad = |n: Id| SKIP.has(tree.tag(n)) || matches!(tree.tag(n), t::BUTTON | t::INPUT | t::H1) || choice(tree, n);
    if !CARDS.has(tree.tag(card)) || images.len() != 1 || nodes.iter().any(|&n| bad(n)) {
        return String::new();
    }
    let name = squash(&fold(tree.at(images[0], "alt")));
    let labels: Vec<String> = nodes.iter().filter(|&&n| !strip(tree.text(n)).is_empty()).map(|&n| squash(&fold(tree.text(n)))).collect();
    if labels.contains(&name) && labels.iter().any(|l| !amounts(l).is_empty()) { name } else { String::new() }
}

fn pictured_carousel(tree: &Tree, n: Id, parents: &Parents) -> R<Vec<Id>> {
    let group = |n: Id| tree.attr(n, "role") == Some("group");
    let all = children(tree, n);
    let mut slides = all.as_slice();
    if slides.len() > 1 && group(slides[1]) && grid_title(tree, slides[0]) {
        slides = &slides[1..];
    }
    if slides.is_empty() || !slides.iter().all(|&s| group(s)) {
        return Ok(vec![]);
    }
    let Some(heading) = heading_before(tree, slides[0], parents)? else { return Ok(vec![]) };
    if !RELATED.is(&tree.text_content(heading)) {
        return Ok(vec![]);
    }
    let mut cards = vec![];
    let mut names: HashSet<String> = HashSet::new();
    for &slide in slides {
        let mut batch = children(tree, slide);
        if let [one] = batch[..] {
            if tree.tag(one) == t::DIV && tree.at(one, "role").is_empty() && !tree.has(one, "itemprop") && pictured_name(tree, one).is_empty() {
                batch = children(tree, one);
            }
        }
        for card in batch {
            if tree.tag(card) == t::DIV && tree.kids(card).is_empty() && ["role", "title", "aria-label"].iter().all(|k| tree.at(card, k).is_empty()) {
                continue;
            }
            let name = pictured_name(tree, card);
            if name.is_empty() || !names.insert(name) {
                return Ok(vec![]);
            }
            cards.push(card);
        }
    }
    Ok(if cards.len() >= 3 { cards } else { vec![] })
}

/// The runs of one node; nothing here reads what the caller claims, so they are made at once.
fn card_runs(tree: &Tree, n: Id, base: &str, parents: &Parents) -> R<Vec<Vec<Id>>> {
    let kids = children(tree, n);
    let pictured = pictured_carousel(tree, n, parents)?;
    if !pictured.is_empty() {
        return Ok(vec![pictured]);
    }
    if !CONTAINERS.has(tree.tag(n)) || kids.len() < 2 {
        return Ok(vec![]);
    }
    let mut out = vec![];
    for peers in kids.chunk_by(|&a, &b| tree.tag(a) == tree.tag(b)) {
        let tag = tree.tag(peers[0]);
        if !(CARDS.has(tag) || matches!(tag, t::UL | t::OL)) || peers.len() < 2 {
            continue;
        }
        let batches: Vec<Vec<Id>> = peers.iter().map(|&s| children(tree, s)).collect();
        if CONTAINERS.has(tag) && batches.iter().all(|b| !b.is_empty()) && batches.iter().any(|b| b.len() > 1) {
            let tiles: Vec<Id> = batches.concat();
            if tiles.iter().all(|&x| tree.tag(x) == tree.tag(tiles[0])) && distinct_cards(tree, &tiles, base)? {
                out.push(tiles);
                continue;
            }
        }
        if distinct_cards(tree, peers, base)? {
            out.push(peers.to_vec());
        }
    }
    Ok(out)
}

fn distinct_cards(tree: &Tree, peers: &[Id], base: &str) -> R<bool> {
    if peers.len() < 3 {
        return Ok(false);
    }
    let mut keys = HashSet::new();
    for &peer in peers {
        keys.insert(card_key(tree, peer, base)?);
    }
    Ok(!keys.contains("") && keys.len() == peers.len())
}

fn without(tree: &mut Tree, n: Id, ids: &HashSet<Id>) -> Id {
    let kids = tree.kids(n).to_vec();
    let mut kept = Vec::with_capacity(kids.len());
    for c in kids {
        if !ids.contains(&c) {
            kept.push(without(tree, c, ids));
        }
    }
    tree.with_kids(n, &kept)
}

fn grid_title(tree: &Tree, n: Id) -> bool {
    let mut headings = tree.walk(n).filter(|&k| HEADINGS.has(tree.tag(k)));
    let (Some(heading), None) = (headings.next(), headings.next()) else { return false };
    if !has_text(tree, heading) {
        return false;
    }
    let mut stack = vec![n];
    while let Some(cur) = stack.pop() {
        if cur == heading {
            continue;
        }
        if !strip(tree.text(cur)).is_empty() || matches!(tree.tag(cur), t::A | t::FORM | t::BUTTON | t::INPUT | t::SELECT) {
            return false;
        }
        if tree.tag(cur) == t::IMG && (!tree.at(cur, "alt").is_empty() || !tree.at(cur, "title").is_empty()) {
            return false;
        }
        stack.extend(tree.kids(cur));
    }
    true
}

fn heading_before(tree: &Tree, mut card: Id, parents: &Parents) -> R<Option<Id>> {
    while let Some(&parent) = parents.get(&card) {
        let siblings = children(tree, parent);
        let index = siblings.iter().position(|&c| c == card).ok_or(Fail::Python("a slide that is blank text"))?;
        for &prev in siblings[..index].iter().rev() {
            if grid_title(tree, prev) {
                return Ok(Some(prev));
            }
            if has_text(tree, prev) || tree.walk(prev).any(|n| tree.tag(n) == t::IMG) {
                return Ok(None);
            }
        }
        card = parent;
    }
    Ok(None)
}

pub fn reorder_and_cap_product_grids(tree: &mut Tree, root: Id, base_url: &str, declared: bool) -> R<Id> {
    let mut parents = Parents::new();
    for parent in tree.walk(root) {
        for &child in tree.kids(parent) {
            parents.insert(child, parent);
        }
    }
    let mut moved: Vec<Id> = vec![];
    let mut claimed: HashSet<Id> = HashSet::new();
    let mut stack = vec![root];
    while let Some(n) = stack.pop() {
        if claimed.contains(&n) || SKIP.has(tree.tag(n)) {
            continue;
        }
        for cards in card_runs(tree, n, base_url, &parents)? {
            let Some(heading) = heading_before(tree, cards[0], &parents)? else { continue };
            if claimed.contains(&heading) || claimed.contains(&cards[0]) {
                continue;
            }
            claimed.extend(&cards);
            claimed.insert(heading);
            moved.push(heading);
            let kept = &cards[..cards.len().min(MAX_CARDS_SHOWN as usize)];
            let tag = if tree.tag(kept[0]) == t::LI { "ul" } else { "div" };
            moved.push(tree.element(Kind::Dom, tag, kept));
            let count = cards.len() - kept.len();
            if count > 0 {
                let noun = if count == 1 { "card" } else { "cards" };
                let note = tree.text_node(Kind::Dom, &format!("{count} more product {noun} not shown."), None);
                moved.push(tree.element(Kind::Dom, "p", &[note]));
            }
        }
        stack.extend(tree.kids(n).iter().rev());
    }
    if moved.is_empty() {
        return Ok(root);
    }
    let stripped = without(tree, root, &claimed);
    if !declared && !tree.walk(stripped).any(|n| HEADINGS.has(tree.tag(n)) && has_text(tree, n)) {
        return Ok(root);
    }
    let mut kids = tree.kids(stripped).to_vec();
    kids.extend(moved);
    Ok(tree.replace(stripped, Change { kids: Some(kids), ..Change::default() }))
}
