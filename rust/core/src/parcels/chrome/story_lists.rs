//! `engine.extract.story_lists`
use super::edge_tables::has_column_headings;
use super::split_address;
use crate::data::story_lists::{BODY_MIN, CARD_MAX_WORDS, CONTAINERS, FLOW, HEADINGS, INTRO_WORDS, LISTS_PAGE, MIN_CARDS, MIN_HEADLINE, MIN_MENU_LINKS, MIN_MENU_WORDS, SUBHEADINGS};
use crate::fail::R;
use crate::joint::article_body::{declares_article, element_names, is_archive, is_article_body};
use crate::joint::story_lists::{is_inline, may_contain_replies, prose, run_prose, same_site, title};
use crate::names::t;
use crate::page::Page;
use crate::patterns::story_lists::{PRICE, RELATED_POSTS, SUGGESTED_POSTS_1};
use crate::py::{chars, lower, split, squash, strip};
use crate::tree::{Id, Tree};
use crate::url::clean_url;
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

struct Link {
    target: String,
    words: usize,
    titled: bool,
}
/// The page being read, and what has been worked out for its nodes so far.
struct Reading {
    url: String,
    base: String,
    key: String,
    in_heading: HashSet<Id>,
    title: Option<Id>,
    words: HashMap<Id, usize>,
    links: HashMap<Id, Option<Rc<Link>>>,
    cards: HashMap<Id, Option<String>>,
    titles: HashMap<Id, bool>,
}
fn open(tree: &Tree, root: Id, snapshot: &Page, base: &str) -> R<Reading> {
    let mut in_heading = HashSet::new();
    for h in tree.walk(root).filter(|h| HEADINGS.has(tree.tag(*h))) {
        in_heading.extend(tree.walk(h).filter(|a| tree.tag(*a) == t::A));
    }
    let url = snapshot.final_url.clone();
    Ok(Reading {
        key: page_key(&url)?,
        url,
        base: base.into(),
        in_heading,
        title: title(tree, root, &snapshot.title),
        words: HashMap::new(),
        links: HashMap::new(),
        cards: HashMap::new(),
        titles: HashMap::new(),
    })
}
fn words(tree: &Tree, node: Id, page: &mut Reading) -> usize {
    *page.words.entry(node).or_insert_with(|| split(&tree.text_content(node)).count())
}
fn page_key(url: &str) -> R<String> {
    let parts = split_address(url)?;
    Ok(format!("{}{}?{}", parts.hostname().unwrap_or_default(), parts.path.trim_end_matches('/'), parts.query))
}
fn link(tree: &Tree, anchor: Id, page: &mut Reading) -> R<Option<Rc<Link>>> {
    if let Some(known) = page.links.get(&anchor) {
        return Ok(known.clone());
    }
    let target = clean_url(tree.at(anchor, "href"), &page.base)?.filter(|u| !u.is_empty());
    let words = words(tree, anchor, page);
    let mut made = None;
    let mime = lower(strip(tree.at(anchor, "type").split(';').next().unwrap_or(""))).into_owned();
    let attachment = tree.has(anchor, "download") || (mime.starts_with("application/") && mime != "application/xhtml+xml");
    if let Some(target) = target
        && words != 0
        && !attachment
        && page_key(&target)? != page.key
    {
        let titled = page.in_heading.contains(&anchor) || tree.walk(anchor).any(|n| HEADINGS.has(tree.tag(n)));
        made = Some(Rc::new(Link { target, words, titled }));
    }
    page.links.insert(anchor, made.clone());
    Ok(made)
}
/// The links under `node` that have text and lead to another page.
fn links(tree: &Tree, node: Id, page: &mut Reading) -> R<Vec<Rc<Link>>> {
    let mut found = vec![];
    for anchor in tree.walk(node).filter(|a| tree.tag(*a) == t::A) {
        found.extend(link(tree, anchor, page)?);
    }
    Ok(found)
}
fn has_title(tree: &Tree, node: Id, page: &mut Reading) -> bool {
    let title = page.title;
    *page.titles.entry(node).or_insert_with(|| tree.walk(node).any(|item| Some(item) == title))
}
fn card(tree: &Tree, node: Id, page: &mut Reading) -> R<Option<String>> {
    if let Some(known) = page.cards.get(&node) {
        return Ok(known.clone());
    }
    let made = read_card(tree, node, page)?;
    page.cards.insert(node, made.clone());
    Ok(made)
}
fn read_card(tree: &Tree, node: Id, page: &mut Reading) -> R<Option<String>> {
    let words = words(tree, node, page);
    if tree.tag(node) == t::TEXT || words < 3 || words as i64 > CARD_MAX_WORDS || has_title(tree, node, page) {
        return Ok(None);
    }
    let mut headlines = links(tree, node, page)?;
    headlines.retain(|link| link.words >= 3);
    let Some(first) = headlines.first() else { return Ok(None) };
    if headlines.iter().any(|link| link.target != first.target) {
        return Ok(None);
    }
    let linked: usize = headlines.iter().map(|link| link.words).sum();
    let pictured = tree.walk(node).any(|item| matches!(tree.tag(item), t::IMG | t::PICTURE));
    let share = if pictured { 15 } else { 50 };
    if headlines.iter().any(|link| link.titled) || linked * 100 >= words * share {
        return Ok(Some(first.target.clone()));
    }
    Ok(None)
}
fn cards(tree: &Tree, node: Id, page: &mut Reading, found: &mut Vec<(Id, String)>) -> R<()> {
    for &child in tree.kids(node) {
        match card(tree, child, page)?.filter(|c| !c.is_empty()) {
            Some(target) => found.push((child, target)),
            None if tree.tag(child) != t::TEXT => cards(tree, child, page, found)?,
            None => {}
        }
    }
    Ok(())
}
/// Whether most cards state a price.
fn offers(tree: &Tree, cards: &[(Id, String)]) -> bool {
    2 * cards.iter().filter(|(card, _)| PRICE.is(&tree.text_content(*card))).count() > cards.len()
}
/// The middle length, in words, of the cards' headlines.
fn headline_words(tree: &Tree, cards: &[(Id, String)], page: &mut Reading) -> R<usize> {
    let mut lengths = vec![];
    for (card, target) in cards {
        let longest = links(tree, *card, page)?.iter().filter(|l| l.target == *target).map(|l| l.words).max();
        lengths.extend(longest);
    }
    lengths.sort_unstable();
    Ok(lengths.get(lengths.len() / 2).copied().unwrap_or(0))
}
fn story_list(tree: &Tree, node: Id, page: &mut Reading) -> R<bool> {
    let mut found = vec![];
    cards(tree, node, page, &mut found)?;
    let targets: HashSet<&str> = found.iter().map(|c| c.1.as_str()).collect();
    if (targets.len() as i64) < MIN_CARDS || has_title(tree, node, page) {
        return Ok(false);
    }
    let mut own = 0;
    for target in &targets {
        own += usize::from(same_site(target, &page.url)?);
    }
    let in_cards: usize = found.iter().map(|c| words(tree, c.0, page)).sum();
    if offers(tree, &found) || (headline_words(tree, &found, page)? as i64) < MIN_HEADLINE {
        return Ok(false);
    }
    Ok(own * 5 >= targets.len() * 4
        && in_cards * 2 >= words(tree, node, page)
        && (prose(tree, node, &found.iter().map(|c| c.0).collect()) as i64) < BODY_MIN)
}
fn menu(tree: &Tree, node: Id, page: &mut Reading) -> R<bool> {
    let all = tree.text_content(node);
    let links = links(tree, node, page)?;
    let targets: HashSet<&str> = links.iter().map(|l| l.target.as_str()).collect();
    if (targets.len() as i64) < MIN_MENU_LINKS || has_title(tree, node, page) {
        return Ok(false);
    }
    let mut own = 0;
    for target in &targets {
        own += usize::from(same_site(target, &page.url)?);
    }
    let linked: usize = tree.walk(node).filter(|a| tree.tag(*a) == t::A).map(|a| chars(strip(&tree.text_content(a)))).sum();
    Ok(own * 5 >= targets.len() * 4
        && links.iter().map(|l| l.words).sum::<usize>() as i64 >= MIN_MENU_WORDS
        && linked * 10 >= chars(strip(&all)) * 6)
}
fn suggested_posts(tree: &Tree, node: Id, page: &mut Reading) -> HashSet<Id> {
    let mut found = HashSet::new();
    let children = tree.kids(node);
    for (i, &heading) in children.iter().enumerate() {
        if !SUBHEADINGS.has(tree.tag(heading)) || !RELATED_POSTS.is(&element_names(tree, heading)) {
            continue;
        }
        let mut posts: HashMap<&str, Id> = HashMap::new();
        for &child in &children[i + 1..] {
            if tree.tag(child) == t::TEXT && strip(tree.text(child)).is_empty() {
                continue;
            }
            let post_id = tree.at(child, "id");
            if tree.tag(child) != t::ARTICLE
                || SUGGESTED_POSTS_1.whole(post_id).is_none()
                || may_contain_replies(tree, child)
                || has_title(tree, child, page)
                || Some(post_id) == tree.attr(node, "id")
                || posts.contains_key(post_id)
            {
                break;
            }
            posts.insert(post_id, child);
        }
        if posts.len() >= 2 {
            found.insert(heading);
            found.extend(posts.values().copied());
        }
    }
    found
}
/// Whether `node` is a table that names its columns: its rows are records, not teasers.
fn data_table(tree: &Tree, node: Id) -> bool {
    tree.tag(node) == t::TABLE && has_column_headings(tree, node)
}
fn sentence(tree: &Tree, node: Id) -> String {
    if tree.tag(node) != t::P || tree.walk(node).any(|i| tree.tag(i) == t::A) {
        return String::new();
    }
    let text = squash(&tree.text_content(node));
    if split(&text).count() as i64 >= INTRO_WORDS { text } else { String::new() }
}
/// The lists under `node` itself between a sentence that ends in a colon and another one,
/// with fewer links as long as a headline than a story list has.
fn sentence_lists(tree: &Tree, node: Id, page: &mut Reading) -> R<Vec<Id>> {
    let parts: Vec<Id> = tree.kids(node).iter().copied().filter(|c| tree.tag(*c) != t::TEXT || !strip(tree.text(*c)).is_empty()).collect();
    let mut found = vec![];
    for w in parts.windows(3) {
        if matches!(tree.tag(w[1]), t::UL | t::OL)
            && sentence(tree, w[0]).ends_with(':')
            && !sentence(tree, w[2]).is_empty()
            && (links(tree, w[1], page)?.iter().filter(|l| l.words as i64 >= MIN_HEADLINE).count() as i64) < MIN_CARDS
        {
            found.push(w[1]);
        }
    }
    Ok(found)
}
/// Whether nearly all links of a block are in such lists of the author's.
fn written(tree: &Tree, node: Id, page: &mut Reading) -> R<bool> {
    let mut lists = vec![];
    for item in tree.walk(node) {
        lists.extend(sentence_lists(tree, item, page)?);
    }
    let mut inside = 0;
    for &part in &lists {
        inside += links(tree, part, page)?.len() as i64;
    }
    Ok(!lists.is_empty() && (links(tree, node, page)?.len() as i64) - inside < MIN_CARDS)
}
/// Whether all of `node` may go: a story list or a menu that holds no table of records and is not the author's.
fn listing(tree: &Tree, node: Id, page: &mut Reading) -> R<bool> {
    let listed = story_list(tree, node, page)? || menu(tree, node, page)?;
    Ok(listed && !tree.walk(node).any(|item| data_table(tree, item)) && !written(tree, node, page)?)
}
/// The largest blocks under `node` that are a story list or a menu.
fn collect(tree: &Tree, node: Id, page: &mut Reading, in_body: bool) -> R<HashSet<Id>> {
    let mut found = suggested_posts(tree, node, page);
    let written = sentence_lists(tree, node, page)?;
    for &child in tree.kids(node) {
        if found.contains(&child) || tree.tag(child) == t::TEXT || may_contain_replies(tree, child) || data_table(tree, child) {
            continue;
        }
        let body = is_article_body(tree, child);
        let candidate = CONTAINERS.has(tree.tag(child)) && !body && !(in_body && FLOW.has(tree.tag(child)));
        let candidate = candidate && !written.contains(&child);
        if candidate && listing(tree, child, page)? {
            found.insert(child);
        } else {
            found.extend(collect(tree, child, page, in_body || body)?);
        }
    }
    Ok(found)
}
/// Whether `node` holds article paragraphs directly.
fn text_flow(tree: &Tree, node: Id) -> bool {
    let kids = tree.kids(node);
    let (mut total, mut start) = (0, 0);
    for (i, &child) in kids.iter().enumerate() {
        if is_inline(tree, child) {
            continue;
        }
        total += run_prose(tree, &kids[start..i]);
        start = i + 1;
        if matches!(tree.tag(child), t::P | t::BLOCKQUOTE | t::PRE) {
            total += prose(tree, child, &HashSet::new());
        }
    }
    (total + run_prose(tree, &kids[start..])) as i64 >= BODY_MIN
}
fn remove(tree: &mut Tree, node: Id, found: &HashSet<Id>, title: Option<Id>) -> (Id, usize) {
    let in_flow = text_flow(tree, node);
    let mut kept: Vec<Id> = Vec::with_capacity(tree.kids(node).len());
    let mut removed = 0;
    for i in 0..tree.kids(node).len() {
        let child = tree.kids(node)[i];
        if found.contains(&child) && !(FLOW.has(tree.tag(child)) && in_flow) {
            removed += 1;
            if !CONTAINERS.has(tree.tag(child)) {
                continue;
            }
            while let Some(&last) = kept.last() {
                let tag = tree.tag(last);
                if !((HEADINGS.has(tag) && Some(last) != title) || (tag == t::TEXT && strip(tree.text(last)).is_empty())) {
                    break;
                }
                kept.pop();
                removed += usize::from(tag != t::TEXT);
            }
            continue;
        }
        if found.contains(&child) || tree.tag(child) == t::TEXT {
            kept.push(child);
            continue;
        }
        let (pruned, count) = remove(tree, child, found, title);
        kept.push(pruned);
        removed += count;
    }
    (tree.with_kids(node, &kept), removed)
}
/// Drop the story lists and menus around an article; any other page is returned as is.
pub fn prune_story_lists(tree: &mut Tree, root: Id, snapshot: &Page, base: &str) -> R<(Id, usize)> {
    if !declares_article(tree, snapshot.root) || is_archive(tree, snapshot.root) {
        return Ok((root, 0));
    }
    let mut page = open(tree, root, snapshot, base)?;
    let found = collect(tree, root, &mut page, false)?;
    let body = if found.is_empty() { 0 } else { prose(tree, root, &found) };
    if (body as i64) < BODY_MIN {
        return Ok((root, 0));
    }
    let listed: usize = tree.walk(root).filter(|n| found.contains(n)).map(|n| chars(strip(&tree.text_content(n)))).sum();
    if listed as i64 > LISTS_PAGE * body as i64 {
        return Ok((root, 0));
    }
    Ok(remove(tree, root, &found, page.title))
}
