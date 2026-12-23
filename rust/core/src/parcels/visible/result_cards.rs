//! `engine.extract.result_cards`
use crate::data::result_cards::{CARD_ITEM, CARD_LIST, LISTS, RECORDS, SCOPE};
use crate::fail::{Fail, R};
use crate::joint::config_connected_browser_catalog::{product_target, public_shop};
use crate::joint::page_completeness::visible;
use crate::joint::product_price::money;
use crate::names::t;
use crate::parcels::options;
use crate::patterns::result_cards::{AMOUNT, AUX_LINK, CLOCK, COUNT, COUNT_ONLY, DAY, DISPLAY_VALUE_1, HEADING, RESULT_MARK, SCHEDULE_LABEL_1, SPONSOR, STARS, TIME};
use crate::py::{alpha, chars, lower, split, squash, strip};
use crate::tree::{Change, Id, Kind, Tree, set};
use crate::url::{clean_url, parse_qsl, urlsplit};
use std::collections::{HashMap, HashSet};

fn label(tree: &Tree, n: Id) -> String {
    squash(&tree.text_content(n))
}
pub fn rating_label(tree: &Tree, n: Id) -> String {
    let label = squash(tree.attr(n, "aria-label").unwrap_or_else(|| tree.at(n, "title")));
    if let Some(found) = STARS.starts(&label) {
        return match COUNT.search_from(&label, found.end()) {
            Some(count) => format!("{}, {}", found.all(), count.all()),
            None => found.all().to_string(),
        };
    }
    if COUNT.whole(&label).is_some() {
        return label;
    }
    String::new()
}
/// The shown text nodes, each stripped.
fn shown_texts<'t>(tree: &'t Tree, n: Id) -> impl Iterator<Item = &'t str> {
    visible(tree, n).into_iter().filter(|i| tree.tag(*i) == t::TEXT).map(|i| strip(tree.text(i)))
}
fn replaced(tree: &mut Tree, n: Id, tag: &str, value: &str) -> Id {
    let rect = tree.rect(n);
    let text = tree.text_node(Kind::Dom, value, rect);
    tree.replace(n, Change { tag: Some(tag), text: Some(String::new()), kids: Some(vec![text]), ..Change::default() })
}
/// Materialize a displayed split price or labelled graphical rating before pruning.
pub fn display_value(tree: &mut Tree, n: Id, schedule: &str, in_link: bool) -> R<Option<Id>> {
    if !schedule.is_empty() {
        return Ok(Some(replaced(tree, n, if in_link { "span" } else { "p" }, schedule)));
    }
    if tree.tag(n) == t::MARK
        && tree.boxed(n)
        && split(tree.at(n, "class")).any(|c| c == "price" || c == "prices")
        && DISPLAY_VALUE_1.split(&label(tree, n)).into_iter().all(|part| money(part.unwrap_or("")).is_some())
    {
        return Ok(Some(tree.replace(n, Change { tag: Some("p"), ..Change::default() })));
    }
    if !tree.rect(n).is_some_and(|r| r.w != 0.0) || !matches!(tree.tag(n), t::A | t::I | t::SPAN | t::DIV | t::IMG) {
        return Ok(None);
    }
    let mut value = rating_label(tree, n);
    if !value.is_empty() {
        let joined = shown_texts(tree, n).collect::<Vec<_>>().join(" ");
        let original = strip(&joined);
        if !original.is_empty()
            && !(COUNT_ONLY.whole(original).is_some() || STARS.whole(original).is_some() || COUNT.whole(original).is_some() || original == value)
        {
            return Ok(None);
        }
    }
    if value.is_empty()
        && let Some(price) = options::split_price(tree, n)?
    {
        value = price.text;
    }
    if value.is_empty() {
        value = options::labelled_price(tree, n)?;
    }
    if value.is_empty() {
        return Ok(None);
    }
    let tag = if tree.tag(n) == t::A { "a" } else { "span" };
    Ok(Some(replaced(tree, n, tag, &value)))
}
fn unspaced(label: &str) -> String {
    SCHEDULE_LABEL_1.sub(label, |m, out| out.push_str(m.at(1))).into_owned()
}
/// Showtimes may be written in ticket buttons, store hours in day tabs.
pub fn schedule_label(tree: &Tree, n: Id, in_link: bool) -> String {
    if tree.tag(n) != t::BUTTON || !tree.boxed(n) {
        return String::new();
    }
    let label = shown_texts(tree, n).filter(|s| !s.is_empty()).collect::<Vec<_>>().join(" ");
    if in_link && TIME.whole(&label).is_some() {
        return label;
    }
    if tree.attr(n, "role") == Some("tab") && DAY.starts(&label).is_some() && (TIME.is(&label) || lower(&label).ends_with(" closed")) {
        return label;
    }
    if AMOUNT.is(&label) && CLOCK.is(&label) {
        return unspaced(&label);
    }
    String::new()
}
/// `_Card`
struct Card {
    anchor: Id,
    name: String,
    url: String,
}
fn name(tree: &Tree, anchor: Id) -> String {
    let name = label(tree, anchor);
    if !(2..=400).contains(&chars(&name))
        || !name.chars().any(alpha)
        || STARS.starts(&name).is_some()
        || COUNT.whole(&name).is_some()
        || AUX_LINK.whole(&name).is_some()
        || TIME.whole(&name).is_some()
        || SPONSOR.whole(&name).is_some()
    {
        return String::new();
    }
    name
}
fn link(href: &str, base: &str) -> R<Option<String>> {
    let url = if href.is_empty() { None } else { clean_url(href, base)? };
    let Some(url) = url else { return Ok(None) };
    if url.is_empty() || public_shop(&url)? != Some("amazon") {
        return Ok(Some(url));
    }
    let parts = urlsplit(&url)?.ok_or(Fail::Python("an address Python refuses"))?;
    let origin = format!("{}://{}", parts.scheme, parts.netloc);
    if parts.path == "/sspa/click" {
        // The sponsored card holds the product path in its click address.
        let targets: Vec<String> = parse_qsl(&parts.query, false).into_iter().filter(|p| p.0 == "url").map(|p| p.1).collect();
        if targets.len() == 1 && targets[0].starts_with('/') && !targets[0].starts_with("//") {
            let target = clean_url(&targets[0], &origin)?;
            return Ok(Some(target.and_then(|t| product_target(&origin, "amazon", &t)).unwrap_or(url)));
        }
    }
    Ok(Some(product_target(&origin, "amazon", &url).unwrap_or(url)))
}
fn anchors(tree: &Tree, nodes: &[Id], base: &str) -> R<Vec<(Id, String, String)>> {
    let mut links = vec![];
    for &n in nodes {
        if tree.tag(n) != t::A {
            continue;
        }
        let name = name(tree, n);
        if name.is_empty() {
            continue;
        }
        let href = tree.at(n, "href");
        if href.is_empty() || href.starts_with('#') {
            continue;
        }
        if let Some(url) = link(href, base)?.filter(|u| !u.is_empty()) {
            links.push((n, name, url));
        }
    }
    Ok(links)
}
fn entry(tree: &Tree, n: Id, base: &str) -> R<Option<Card>> {
    if !RECORDS.has(tree.tag(n)) || tree.frame_url(n).is_some_and(|u| !u.is_empty()) || !tree.boxed(n) {
        return Ok(None);
    }
    let text = label(tree, n);
    if !(8..=3000).contains(&chars(&text)) {
        return Ok(None);
    }
    let nodes = tree.all(n);
    if !(AMOUNT.is(&text)
        || STARS.is(&text)
        || (TIME.is(&text) && nodes.iter().any(|i| tree.tag(*i) == t::A))
        || nodes.iter().any(|i| tree.tag(*i) == t::ADDRESS || tree.attr(*i, "itemprop") == Some("address")))
    {
        return Ok(None);
    }
    let links = anchors(tree, &nodes, base)?;
    if links.is_empty() {
        return Ok(None);
    }
    let is_heading = |i: Id| HEADING.whole(tree.name(i)).is_some();
    let heading_links: HashSet<Id> = nodes
        .iter()
        .filter(|i| is_heading(**i) || tree.attr(**i, "itemprop") == Some("name"))
        .flat_map(|h| tree.walk(*h).filter(|i| tree.tag(*i) == t::A))
        .collect();
    let mut choices: Vec<&(Id, String, String)> = links.iter().filter(|l| heading_links.contains(&l.0) || tree.walk(l.0).any(is_heading)).collect();
    if choices.is_empty() {
        choices = links.iter().collect();
    }
    if choices.iter().any(|c| c.2 != choices[0].2) {
        return Ok(None);
    }
    let (anchor, name, url) = choices[0].clone();
    Ok(Some(Card { anchor, name, url }))
}
fn shape(tree: &Tree, n: Id) -> HashSet<String> {
    let tag = tree.name(n);
    if matches!(tree.tag(n), t::LI | t::ARTICLE) || tree.attr(n, "role") == Some("listitem") {
        return HashSet::from([tag.to_string()]);
    }
    if tree.has(n, "data-item-id") || tree.has(n, "data-result-id") {
        return HashSet::from([format!("{tag}:identified-item")]);
    }
    let classes = split(tree.at(n, "class")).filter(|c| RESULT_MARK.is(c) || (chars(c) >= 8 && !c.contains('-')));
    let marks = ["data-component-type", "data-testid", "data-test", "data-test-id"].into_iter().map(|k| tree.at(n, k)).filter(|v| RESULT_MARK.is(v));
    classes.chain(marks).map(|v| format!("{tag}:{v}")).collect()
}
fn tail(tree: &mut Tree, n: Id, card: &Card, base: &str, images: bool) -> R<Option<Id>> {
    if n == card.anchor || (tree.tag(n) == t::TEXT && SPONSOR.whole(strip(tree.text(n))).is_some()) {
        return Ok(None);
    }
    if tree.tag(n) == t::A && link(tree.at(n, "href"), base)?.as_deref() == Some(card.url.as_str()) {
        let text = label(tree, n);
        if money(&text).is_some() {
            return Ok(Some(tree.replace(n, Change { tag: Some("span"), attrs: Some(vec![]), ..Change::default() })));
        }
        if !images && text.is_empty() {
            let alts: Vec<&str> = tree.walk(n).filter(|i| tree.tag(*i) == t::IMG).map(|i| tree.at(i, "alt")).collect();
            if !alts.is_empty() && alts.iter().all(|alt| duplicate_alt(alt, &card.name)) {
                return Ok(None);
            }
        }
    }
    let children = tails(tree, n, card, base, images)?;
    if HEADING.whole(tree.name(n)).is_some() && children.iter().all(|c| label(tree, *c).is_empty()) && tree.text(n).is_empty() {
        return Ok(None);
    }
    Ok(Some(tree.with_kids(n, &children)))
}
/// `_tail` over the children of `n`, without those it drops.
fn tails(tree: &mut Tree, n: Id, card: &Card, base: &str, images: bool) -> R<Vec<Id>> {
    let mut out = vec![];
    for raw in tree.kids(n).to_vec() {
        out.extend(tail(tree, raw, card, base, images)?);
    }
    Ok(out)
}
fn duplicate_alt(alt: &str, title: &str) -> bool {
    let alt = lower(alt);
    let text = squash(alt.strip_prefix("sponsored ad - ").unwrap_or(&alt).trim_end_matches(['.', '\u{2026}']));
    let name = lower(title);
    !text.is_empty() && (name.starts_with(&text) || text.starts_with(name.as_ref()))
}
fn row(tree: &mut Tree, original: Id, card: &Card, base: &str, images: bool) -> R<Id> {
    let rect = tree.rect(original);
    let named = tree.text_node(Kind::Dom, &card.name, rect);
    let anchor = tree.make(Kind::Dom, "a", "", &[("href", card.url.as_str())], &[named]);
    let anchor = tree.replace(anchor, Change { rect: Some(rect), ..Change::default() });
    let labelled = tree.walk(original).any(|i| tree.tag(i) == t::TEXT && SPONSOR.whole(strip(tree.text(i))).is_some());
    let mut title = vec![anchor];
    if labelled {
        title.push(tree.text_node(Kind::Dom, " \u{b7} Sponsored", rect));
    }
    let details = tails(tree, original, card, base, images)?;
    let mut attrs = tree.attr_pairs(original);
    set(&mut attrs, CARD_ITEM, "true");
    let mut children = vec![tree.element(Kind::Dom, "p", &title)];
    children.extend(details);
    Ok(tree.replace(original, Change { tag: Some("li"), attrs: Some(attrs), kids: Some(children), ..Change::default() }))
}
fn list_of(tree: &mut Tree, rows: &[Id]) -> Id {
    tree.make(Kind::Dom, "ul", "", &[(CARD_LIST, "true")], rows)
}
fn runs(tree: &mut Tree, root: Id, cards: &HashMap<Id, Card>, base: &str, images: bool) -> R<Id> {
    let kids = tree.kids(root).to_vec();
    let in_list = LISTS.has(tree.tag(root));
    if in_list && kids.iter().all(|c| tree.tag(*c) == t::LI || label(tree, *c).is_empty()) {
        let mut made = vec![];
        for node in kids {
            made.push(match cards.get(&node) {
                Some(card) => row(tree, node, card, base, images)?,
                None => node,
            });
        }
        return Ok(tree.with_kids(root, &made));
    }
    let (mut children, mut rows) = (vec![], vec![]);
    for child in kids {
        if let Some(card) = cards.get(&child) {
            rows.push(row(tree, child, card, base, images)?);
        } else if tree.tag(child) != t::TEXT || !strip(tree.text(child)).is_empty() {
            if !rows.is_empty() {
                children.push(list_of(tree, &rows));
                rows.clear();
            }
            children.push(child);
        }
    }
    if !rows.is_empty() {
        children.push(list_of(tree, &rows));
    }
    let result = tree.with_kids(root, &children);
    Ok(if in_list { tree.replace(result, Change { tag: Some("div"), ..Change::default() }) } else { result })
}
pub fn bind_result_cards(tree: &mut Tree, root: Id, base: &str, images: bool) -> R<Id> {
    if SCOPE.has(tree.tag(root)) || tree.frame_url(root).is_some_and(|u| !u.is_empty()) || tree.kids(root).is_empty() {
        return Ok(root);
    }
    let mut made = vec![];
    for child in tree.kids(root).to_vec() {
        made.push(bind_result_cards(tree, child, base, images)?);
    }
    let root = tree.with_kids(root, &made);
    // Same-shaped adjacent records are the comparison unit.
    let shaped: Vec<(Id, HashSet<String>)> =
        tree.kids(root).iter().filter(|c| RECORDS.has(tree.tag(**c))).map(|&c| (c, shape(tree, c))).collect();
    if shaped.is_empty() {
        return Ok(root);
    }
    let mut repeats: HashMap<&str, usize> = HashMap::new();
    for shape in shaped.iter().flat_map(|s| &s.1) {
        *repeats.entry(shape).or_default() += 1;
    }
    let threshold = if LISTS.has(tree.tag(root)) || matches!(tree.attr(root, "role"), Some("list" | "grid")) { 2 } else { 3 };
    let mut cards = HashMap::new();
    for (node, shapes) in &shaped {
        if shapes.iter().any(|s| repeats[s.as_str()] >= threshold)
            && let Some(card) = entry(tree, *node, base)?
        {
            cards.insert(*node, card);
        }
    }
    if cards.values().map(|c| c.url.as_str()).collect::<HashSet<_>>().len() < threshold {
        return Ok(root);
    }
    runs(tree, root, &cards, base, images)
}
