//! Parcel `article`: what surrounds an article.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. A comment says only what
//! the Rust does differently; the reasons for a rule stay in the Python source.
use crate::fail::{Fail, R};
use crate::tree::{Id, Tree};
use crate::value::V;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let root = || a.get("root").node();
    let page = || crate::page::Page::from(a.get("snapshot"));
    match name {
        "article_chrome.prune_article_chrome" => Some(article_chrome::prune_article_chrome(t, root(), &page(), a.get("base").str()).map(V::from)),
        "article_tail.kept" => Some(Ok(article_tail::kept(t, a.get("node").node(), a.get("title").opt_node()).into())),
        "article_tail.prune_article_tail" => Some(article_tail::prune_article_tail(t, root(), &page()).map(V::from)),
        "page_chrome.prune_page_chrome" => Some(page_chrome::prune_page_chrome(t, root(), &page()).map(V::from)),
        "page_controls.prune_page_controls" => Some(Ok(page_controls::prune_page_controls(t, root()).into())),
        "promoted_links.prune_promoted_links" => Some(promoted_links::prune_promoted_links(t, root(), a.get("page_url").str()).map(V::from)),
        _ => None,
    }
}

/// `urlsplit(url)` where Python would let the ValueError out.
fn split_url(url: &str) -> R<crate::url::Split> {
    crate::url::urlsplit(url)?.ok_or(Fail::Python("an address Python cannot split"))
}

/// `engine.extract.article_chrome`
pub mod article_chrome {
    use super::split_url;
    use crate::data::article_chrome::{ARCHIVE_KEYS, CONTAINERS, KEEP, MENU};
    use crate::fail::R;
    use crate::joint::article_body::{is_article_body, site_names};
    use crate::names::t;
    use crate::page::Page;
    use crate::patterns::article_chrome::{PUBLISHED_TITLES_1, WIDGET, WORDS};
    use crate::py::{chars, fold, lower, split, strip};
    use crate::tree::{Id, Tree};
    use crate::url::{clean_url, parse_qsl};
    use std::collections::HashSet;

    fn title_of(text: &str) -> String {
        strip(&WORDS.put(&fold(text), " ")).to_string()
    }
    /// The generator is only ever asked for two paths, so it stops there.
    fn headlines(tree: &Tree, n: Id, titles: &[String], path: &mut Vec<Id>, found: &mut Vec<Vec<Id>>) {
        if found.len() == 2 || tree.frame_url(n).is_some_and(|f| !f.is_empty()) {
            return;
        }
        path.push(n);
        if matches!(tree.tag(n), t::H1 | t::H2 | t::P) && titles.contains(&title_of(&tree.text_content(n))) {
            found.push(path.clone());
        }
        for k in tree.kids(n) {
            headlines(tree, *k, titles, path, found);
        }
        path.pop();
    }
    fn published_titles(tree: &Tree, root: Id) -> Vec<String> {
        let mut pending = vec![root];
        while let Some(n) = pending.pop() {
            if tree.tag(n) == t::META && lower(tree.at(n, "property")) == "og:title" {
                let title = tree.at(n, "content");
                let headline = PUBLISHED_TITLES_1.search(title).map_or(title, |m| &title[..m.start()]);
                return [title, headline].iter().map(|s| title_of(s)).filter(|v| chars(v) >= 12).collect();
            }
            if !super::framed(tree, n) && (matches!(tree.tag(n), t::HTML | t::HEAD | t::BODY) || tree.name(n) == "#document") {
                pending.extend(tree.kids(n).iter().rev());
            }
        }
        vec![]
    }
    fn story_path(tree: &Tree, root: Id, snapshot: &Page) -> Vec<Id> {
        let titles = published_titles(tree, snapshot.root);
        if titles.is_empty() {
            return vec![];
        }
        let mut found = vec![];
        headlines(tree, root, &titles, &mut vec![], &mut found);
        if found.len() != 1 {
            return vec![];
        }
        let path = found.swap_remove(0);
        let last = path[path.len() - 1];
        for index in (0..path.len().saturating_sub(1)).rev() {
            let region = path[index];
            if matches!(tree.tag(region), t::HTML | t::BODY) || tree.name(region) == "#document" {
                break;
            }
            let prose = |n: Id| {
                n != last
                    && matches!(tree.tag(n), t::P | t::DIV | t::SECTION)
                    && tree.kids(n).iter().any(|c| tree.tag(*c) == t::TEXT && chars(strip(tree.text(*c))) >= 90)
            };
            if tree.walk(region).any(prose) {
                let outer = path[..index].iter().position(|n| tree.tag(*n) == t::ARTICLE || is_article_body(tree, *n));
                return path[..=outer.unwrap_or(index)].to_vec();
            }
        }
        vec![]
    }
    fn preserve(tree: &Tree, n: Id) -> bool {
        super::framed(tree, n)
            || matches!(tree.tag(n), t::ARTICLE | t::PRE | t::CODE | t::MATH | t::TABLE | t::FIGURE | t::DETAILS)
            || matches!(tree.at(n, "role"), "comment" | "feed" | "doc-bibliography" | "doc-endnotes" | "doc-footnote")
            || is_article_body(tree, n)
            || split(&lower(tree.at(n, "itemprop"))).any(|p| p == "comment")
            || split(&lower(&format!("{} {}", tree.at(n, "id"), tree.at(n, "class")))).any(|w| KEEP.contains(&w))
            || (matches!(tree.tag(n), t::H2 | t::H3 | t::H4)
                && matches!(title_of(&tree.text_content(n)).as_str(), "sources" | "references" | "further reading" | "footnotes"))
    }
    fn widget(tree: &Tree, n: Id) -> bool {
        split(tree.at(n, "class")).any(|name| WIDGET.whole(name).is_some())
    }
    fn modal(tree: &Tree, n: Id) -> bool {
        split(&lower(tree.at(n, "class"))).any(|c| matches!(c, "modal" | "modal-window" | "modalwindow"))
    }
    fn site_menu(tree: &Tree, n: Id) -> bool {
        WORDS.split(&fold(&site_names(tree, n, &format!("{} {}", tree.at(n, "class"), tree.at(n, "id"))))).into_iter().flatten().any(|w| MENU.contains(&w))
    }
    fn link_block(tree: &Tree, n: Id, words: &[&str], base: &str, widget: bool) -> R<bool> {
        let has = |w: &str| words.contains(&w);
        let menu = MENU.iter().any(|w| has(w));
        let ticker = has("breaking") && has("news");
        if !(widget || menu || ticker) && tree.kids(n).iter().filter(|c| matches!(tree.tag(**c), t::A | t::LI)).count() < 8 {
            return Ok(false);
        }
        let links: Vec<Id> = tree
            .walk(n)
            .filter(|a| tree.tag(*a) == t::A && !tree.at(*a, "href").is_empty() && !strip(&tree.text_content(*a)).is_empty())
            .collect();
        if links.len() < 3 {
            return Ok(false);
        }
        let size = |n: Id| chars(strip(&tree.text_content(n)));
        let length = size(n);
        let linked: usize = links.iter().map(|a| size(*a)).sum();
        if widget && linked as f64 >= length as f64 * 0.4 {
            return Ok(true);
        }
        let host = split_url(base)?.hostname();
        let mut targets = HashSet::new();
        let mut has_external = false;
        for link in links {
            let href = strip(tree.at(link, "href"));
            if !href.is_empty()
                && !href.starts_with('#')
                && let Some(url) = clean_url(href, base)?.filter(|u| !u.is_empty())
            {
                if split_url(&url)?.hostname() == host {
                    targets.insert(url);
                } else {
                    has_external = true;
                }
            }
        }
        if menu && linked as f64 >= length as f64 * 0.5 && targets.len() >= 4 && site_menu(tree, n) {
            return Ok(true);
        }
        if ticker && targets.len() >= 4 && tree.walk(n).filter(|i| tree.tag(*i) == t::LI).count() >= 4 {
            return Ok(true);
        }
        if has_external || targets.len() < 8 {
            return Ok(false);
        }
        for url in &targets {
            if !parse_qsl(&split_url(url)?.query, false).iter().any(|(k, _)| ARCHIVE_KEYS.contains(&k.as_str())) {
                return Ok(false);
            }
        }
        Ok(linked as f64 >= length as f64 * 0.5)
    }
    fn footer_notice(tree: &Tree, n: Id, words: &[&str]) -> bool {
        if !words.contains(&"footer")
            || words.iter().any(|w| matches!(*w, "post" | "entry" | "article" | "story" | "comment"))
            || tree.kids(n).iter().any(|c| !matches!(tree.tag(*c), t::TEXT | t::A | t::SPAN | t::BR))
        {
            return false;
        }
        let full = tree.text_content(n);
        let text = fold(strip(&full));
        (crate::py::head(&text, 90).contains("customer service") && (text.contains("contact") || text.starts_with('\u{a9}')))
            || (words.contains(&"copyright") && (text.starts_with("copyright") || text.starts_with('\u{a9}')))
    }
    fn shell(tree: &Tree, n: Id, widgets: bool, modals: bool, base: &str) -> R<bool> {
        if !CONTAINERS.has(tree.tag(n)) {
            return Ok(false);
        }
        let named = fold(&format!("{} {}", tree.at(n, "class"), tree.at(n, "id")));
        let words: Vec<&str> = WORDS.split(&named).into_iter().flatten().collect();
        let account_dialog = modals
            && modal(tree, n)
            && words.iter().any(|w| matches!(*w, "register" | "registration" | "account" | "auth" | "login" | "password" | "logout" | "rules"));
        Ok(account_dialog || footer_notice(tree, n, &words) || link_block(tree, n, &words, base, widgets && widget(tree, n))?)
    }
    fn prune(tree: &mut Tree, n: Id, story: Id, spine: &HashSet<Id>, base: &str) -> R<(Id, usize)> {
        let kids = tree.kids(n).to_vec();
        if kids.is_empty() {
            return Ok((n, 0));
        }
        let mut removed = 0;
        let mut children = Vec::with_capacity(kids.len());
        let widgets = kids.iter().filter(|c| widget(tree, **c)).count() >= 2;
        let modals = kids.iter().filter(|c| modal(tree, **c)).count() >= 2;
        for child in kids {
            if child == story || super::framed(tree, child) {
                children.push(child);
                continue;
            }
            if !spine.contains(&child) {
                if preserve(tree, child) {
                    children.push(child);
                    continue;
                }
                if shell(tree, child, widgets, modals, base)? && !tree.walk(child).any(|i| preserve(tree, i)) {
                    removed += 1;
                    continue;
                }
            }
            let (kept, count) = prune(tree, child, story, spine, base)?;
            children.push(kept);
            removed += count;
        }
        Ok((tree.with_kids(n, &children), removed))
    }
    pub fn prune_article_chrome(tree: &mut Tree, root: Id, snapshot: &Page, base: &str) -> R<(Id, usize)> {
        let path = story_path(tree, root, snapshot);
        let Some(&story) = path.last().filter(|s| **s != root) else { return Ok((root, 0)) };
        prune(tree, root, story, &path.iter().copied().collect(), base)
    }
}

/// `node.frame_url` as a truth value.
fn framed(tree: &Tree, n: Id) -> bool {
    tree.frame_url(n).is_some_and(|f| !f.is_empty())
}

/// `engine.extract.article_tail`
pub mod article_tail {
    use super::framed;
    use crate::data::article_tail::{BODY_SHARE, BODY_TAGS, NOTE_ROLES, NOTES, TECHNICAL};
    use crate::data::story_lists::BODY_MIN;
    use crate::fail::R;
    use crate::joint::article_body::{declares_article, is_article_body};
    use crate::joint::story_lists::{may_contain_replies, prose, title};
    use crate::names::t;
    use crate::page::Page;
    use crate::patterns::article_tail::WORDS;
    use crate::py::{lower, strip};
    use crate::tree::{Id, Tree};
    use std::collections::HashSet;

    /// `_kept`
    pub fn kept(tree: &Tree, n: Id, title: Option<Id>) -> bool {
        if framed(tree, n) || TECHNICAL.has(tree.tag(n)) || Some(n) == title {
            return true;
        }
        if NOTE_ROLES.contains(&&*lower(strip(tree.at(n, "role")))) {
            return true;
        }
        let (class, id) = (tree.at(n, "class"), tree.at(n, "id"));
        if !(class.is_empty() && id.is_empty()) {
            let named = format!("{class} {id}");
            if WORDS.split(&lower(&named)).into_iter().flatten().any(|w| NOTES.contains(&w)) {
                return true;
            }
        }
        may_contain_replies(tree, n)
    }
    fn bodies(tree: &Tree, n: Id, found: &mut Vec<Vec<Id>>, path: &mut Vec<Id>) {
        if framed(tree, n) || may_contain_replies(tree, n) {
            return;
        }
        path.push(n);
        if BODY_TAGS.has(tree.tag(n)) && is_article_body(tree, n) {
            found.push(path.clone());
        } else {
            for k in tree.kids(n) {
                bodies(tree, *k, found, path);
            }
        }
        path.pop();
    }
    fn replies(tree: &Tree, root: Id) -> HashSet<Id> {
        let mut found = HashSet::new();
        let mut pending = vec![root];
        while let Some(n) = pending.pop() {
            if may_contain_replies(tree, n) {
                found.insert(n);
            } else {
                pending.extend(tree.kids(n));
            }
        }
        found
    }
    fn prose_of(tree: &Tree, path: &[Id]) -> usize {
        prose(tree, path[path.len() - 1], &HashSet::new())
    }
    fn holds_story(tree: &Tree, root: Id, paths: &[Vec<Id>]) -> bool {
        let held: usize = paths.iter().map(|p| prose_of(tree, p)).sum();
        held as i64 >= BODY_MIN && held as f64 >= prose(tree, root, &replies(tree, root)) as f64 * BODY_SHARE
    }
    fn named_end(tree: &Tree, root: Id) -> Vec<Id> {
        let mut found = vec![];
        bodies(tree, root, &mut found, &mut vec![]);
        if !holds_story(tree, root, &found) {
            return vec![];
        }
        found.into_iter().rev().find(|p| prose_of(tree, p) > 0).unwrap_or_default()
    }
    fn articles(tree: &Tree, n: Id, found: &mut Vec<Vec<Id>>, path: &mut Vec<Id>) {
        if framed(tree, n) || may_contain_replies(tree, n) {
            return;
        }
        path.push(n);
        if tree.tag(n) == t::ARTICLE && !strip(&tree.text_content(n)).is_empty() {
            found.push(path.clone());
        } else {
            for k in tree.kids(n) {
                articles(tree, *k, found, path);
            }
        }
        path.pop();
    }
    fn lone_article_end(tree: &Tree, root: Id, title: Option<Id>) -> Vec<Id> {
        let mut found = vec![];
        articles(tree, root, &mut found, &mut vec![]);
        let Some(title) = title else { return vec![] };
        if found.len() != 1 || !holds_story(tree, root, &found) {
            return vec![];
        }
        let path = found.swap_remove(0);
        if tree.walk(path[path.len() - 1]).any(|n| n == title) { path } else { vec![] }
    }
    fn story_end(tree: &Tree, root: Id, title: Option<Id>) -> Vec<Id> {
        let named = named_end(tree, root);
        if named.is_empty() { lone_article_end(tree, root, title) } else { named }
    }
    fn after(tree: &mut Tree, n: Id, title: Option<Id>) -> (Option<Id>, usize) {
        if tree.tag(n) == t::TEXT {
            return if strip(tree.text(n)).is_empty() { (Some(n), 0) } else { (None, 1) };
        }
        if kept(tree, n, title) {
            return (Some(n), 0);
        }
        if !tree.walk(n).any(|i| kept(tree, i, title)) {
            return (None, 1);
        }
        let mut children = vec![];
        let mut removed = 0;
        for child in tree.kids(n).to_vec() {
            let (held, count) = after(tree, child, title);
            removed += count;
            children.extend(held);
        }
        (Some(tree.with_kids(n, &children)), removed)
    }
    fn cut(tree: &mut Tree, n: Id, path: &[Id], title: Option<Id>) -> (Id, usize) {
        if path.len() == 1 {
            return (n, 0);
        }
        let mut children = vec![];
        let mut removed = 0;
        let mut passed = false;
        for child in tree.kids(n).to_vec() {
            if child == path[1] {
                let (held, count) = cut(tree, child, &path[1..], title);
                children.push(held);
                removed += count;
                passed = true;
            } else if passed {
                let (held, count) = after(tree, child, title);
                removed += count;
                children.extend(held);
            } else {
                children.push(child);
            }
        }
        (tree.with_kids(n, &children), removed)
    }
    pub fn prune_article_tail(tree: &mut Tree, root: Id, snapshot: &Page) -> R<(Id, usize)> {
        if !declares_article(tree, snapshot.root) {
            return Ok((root, 0));
        }
        let title = title(tree, root, &snapshot.title);
        let path = story_end(tree, root, title);
        if path.len() < 2 {
            return Ok((root, 0));
        }
        Ok(cut(tree, root, &path, title))
    }
}

/// `engine.extract.page_chrome`
pub mod page_chrome {
    use super::{framed, split_url};
    use crate::data::page_chrome::{GROUP, HEADINGS, PHRASES};
    use crate::fail::R;
    use crate::names::t;
    use crate::page::Page;
    use crate::parcels::visible::trailing_policy_row;
    use crate::patterns::page_chrome::{BAR_KIND_1, HELP_IMAGE_1, NUMBERED_BODY_1, PRUNE_PAGE_CHROME_1, SITE_LINKS_1, SITE_LINKS_2, UNFILLED_1, UNFILLED_2, UNFILLED_3};
    use crate::py::{chars, fold, lower, split, squash, strip, word};
    use crate::tree::{Kind, Change, Id, Tree};
    use crate::url::clean_url;
    use std::collections::{HashMap, HashSet};
    use std::sync::LazyLock;

    /// One of `_phrases`' patterns, matched by hand: each form is a literal, with `(?<!\w)` and `(?!\w)` around it
    /// unless its language is Japanese or Chinese.
    struct Phrases(Vec<(String, bool)>);
    impl Phrases {
        fn new(kind: &str) -> Phrases {
            let mut forms = vec![];
            let start = format!("{kind}.");
            for line in PHRASES.iter().filter(|l| l.starts_with(&start)) {
                let mut parts = line.split('|');
                let language = parts.next().unwrap_or("");
                let bounded = !matches!(language.rsplit('.').next(), Some("ja" | "zh"));
                forms.extend(parts.map(|p| (fold(p), bounded)));
            }
            Phrases(forms)
        }
        fn whole(&self, text: &str) -> bool {
            self.0.iter().any(|(p, _)| p == text)
        }
        fn ends(text: &str, end: usize, bounded: bool) -> bool {
            !bounded || !text[end..].chars().next().is_some_and(word)
        }
        fn starts(&self, text: &str) -> bool {
            self.0.iter().any(|(p, bounded)| text.starts_with(p.as_str()) && Self::ends(text, p.len(), *bounded))
        }
        fn search(&self, text: &str) -> bool {
            self.0.iter().any(|(p, bounded)| {
                let mut from = 0;
                while let Some(found) = text[from..].find(p.as_str()) {
                    let at = from + found;
                    if (!bounded || !text[..at].chars().next_back().is_some_and(word)) && Self::ends(text, at + p.len(), *bounded) {
                        return true;
                    }
                    let Some(c) = text[at..].chars().next() else { return false };
                    from = at + c.len_utf8();
                }
                false
            })
        }
    }
    static FOOTER: LazyLock<Phrases> = LazyLock::new(|| Phrases::new("footer"));
    static QUALIFIED_FOOTER: LazyLock<Phrases> = LazyLock::new(|| Phrases::new("qualified"));
    static SOCIAL: LazyLock<Phrases> = LazyLock::new(|| Phrases::new("social"));
    static INVITATION: LazyLock<Phrases> = LazyLock::new(|| Phrases::new("prefix"));

    fn label(tree: &Tree, n: Id) -> String {
        squash(&fold(&tree.text_content(n)).replace('\u{2019}', "'"))
    }
    fn only(tree: &Tree, n: Id, tags: &dyn Fn(u16) -> bool) -> bool {
        if tags(tree.tag(n)) {
            return true;
        }
        if framed(tree, n) || matches!(tree.tag(n), t::PRE | t::TABLE | t::FIGURE | t::ARTICLE | t::DETAILS) {
            return false;
        }
        strip(tree.text(n)).is_empty() && tree.kids(n).iter().all(|c| only(tree, *c, tags))
    }
    fn only_links(tree: &Tree, n: Id) -> bool {
        only(tree, n, &|tag| tag == t::A)
    }
    fn anchors(tree: &Tree, n: Id) -> Vec<Id> {
        tree.walk(n).filter(|c| tree.tag(*c) == t::A && !tree.at(*c, "href").is_empty()).collect()
    }
    fn site_links(tree: &Tree, n: Id, base: &str) -> R<bool> {
        if !GROUP.has(tree.tag(n)) || !only_links(tree, n) {
            return Ok(false);
        }
        let anchors = anchors(tree, n);
        if anchors.is_empty() {
            return Ok(false);
        }
        let raw = format!("{} {}", tree.at(n, "id"), tree.at(n, "class"));
        let names = SITE_LINKS_1.sub(&raw, |m, out| {
            out.push_str(m.at(1));
            out.push(' ');
            out.push_str(m.at(2));
        });
        if anchors.len() >= 2 && SITE_LINKS_2.is(&names) {
            return Ok(true);
        }
        for a in anchors {
            if !tree.at(a, "hreflang").is_empty() {
                return Ok(true);
            }
            let Some(url) = clean_url(tree.at(a, "href"), base)?.filter(|u| !u.is_empty()) else { continue };
            let target = split_url(&url)?;
            if target.netloc == split_url(base)?.netloc && matches!(target.path.as_str(), "" | "/") && target.query.is_empty() && target.fragment.is_empty() {
                return Ok(true);
            }
        }
        Ok(false)
    }
    fn same_attrs(tree: &Tree, a: Id, b: Id) -> bool {
        tree.attrs(a).len() == tree.attrs(b).len() && tree.attrs(a).all(|(k, v)| tree.attr(b, k) == Some(v))
    }
    fn empty_search(tree: &Tree, n: Id, snapshot: &Page) -> bool {
        if tree.tag(n) != t::FORM && tree.at(n, "role") != "search" {
            return false;
        }
        if !only(tree, n, &|tag| HEADINGS.has(tag) || matches!(tag, t::LABEL | t::LEGEND | t::A)) {
            return false;
        }
        let mut forms = tree
            .walk(snapshot.root)
            .filter(|c| tree.tag(*c) == tree.tag(n) && same_attrs(tree, *c, n) && tree.backend(*c) == tree.backend(n))
            .peekable();
        forms.peek().is_some() && forms.all(|form| unfilled(tree, form))
    }
    fn unfilled(tree: &Tree, n: Id) -> bool {
        let raw = tree.all(n);
        let searches = tree.at(n, "role") == "search"
            || UNFILLED_1.is(&lower(tree.at(n, "action")))
            || raw.iter().any(|c| tree.at(*c, "type") == "search" || (HEADINGS.has(tree.tag(*c)) && UNFILLED_3.is(&label(tree, *c))));
        if !searches {
            return false;
        }
        let fields: Vec<Id> = raw
            .iter()
            .copied()
            .filter(|c| tree.tag(*c) == t::INPUT && !matches!(tree.attr(*c, "type").unwrap_or("text"), "hidden" | "submit" | "reset" | "button" | "image"))
            .collect();
        let typed = |c: Id| tree.input(c).is_some_and(|v| !v.is_empty());
        if raw.iter().any(|c| tree.tag(*c) == t::TEXTAREA && (typed(*c) || !label(tree, *c).is_empty())) {
            return false;
        }
        for field in fields {
            if matches!(tree.at(field, "type"), "checkbox" | "radio") {
                if tree.has(field, "checked") {
                    return false;
                }
            } else if typed(field) || (tree.input(field).is_none() && !tree.at(field, "value").is_empty()) {
                return false;
            }
        }
        for select in raw.iter().filter(|c| tree.tag(**c) == t::SELECT) {
            for (index, option) in tree.walk(*select).filter(|c| tree.tag(*c) == t::OPTION).enumerate() {
                if !tree.has(option, "selected") {
                    continue;
                }
                if index > 0 {
                    return false;
                }
                let shown = label(tree, option);
                let value = tree.attr(option, "value").unwrap_or(&shown);
                if !value.is_empty() && UNFILLED_2.starts(&shown).is_none() {
                    return false;
                }
            }
        }
        raw.iter().any(|c| matches!(tree.tag(*c), t::LABEL | t::INPUT | t::SELECT))
    }
    fn social_link(tree: &Tree, n: Id) -> bool {
        SOCIAL.search(&label(tree, n))
            || split(tree.at(n, "rel")).any(|r| r == "me")
            || matches!(tree.attr(n, "type"), Some("application/rss+xml" | "application/atom+xml"))
    }
    fn footer(tree: &Tree, n: Id, after_article: bool) -> bool {
        if !GROUP.has(tree.tag(n)) {
            return false;
        }
        let first = tree.walk(n).find(|i| HEADINGS.has(tree.tag(*i)) || !strip(tree.text(*i)).is_empty());
        let heading = first.filter(|f| HEADINGS.has(tree.tag(*f))).map_or(String::new(), |f| label(tree, f));
        let announced = FOOTER.whole(&heading) || QUALIFIED_FOOTER.starts(&heading);
        if announced && after_article && !tree.walk(n).any(|i| framed(tree, i) || matches!(tree.tag(i), t::ARTICLE | t::TABLE | t::PRE | t::DETAILS | t::FORM)) {
            return true;
        }
        if !only(tree, n, &|tag| HEADINGS.has(tag) || tag == t::A) {
            return false;
        }
        let links = anchors(tree, n);
        if announced || (!links.is_empty() && INVITATION.starts(&heading)) {
            return true;
        }
        (after_article || SOCIAL.whole(&heading)) && links.len() >= 2 && links.iter().all(|a| social_link(tree, *a))
    }
    fn trailing_footers(tree: &Tree, n: Id, trailing: &HashSet<Id>, outside: &HashSet<Id>, removed: &mut HashSet<Id>) -> bool {
        if trailing.contains(&n) && footer(tree, n, outside.contains(&n)) {
            removed.insert(n);
            return true;
        }
        if framed(tree, n) || matches!(tree.tag(n), t::FORM | t::PRE | t::TABLE | t::FIGURE | t::DETAILS | t::A | t::IMG) {
            return false;
        }
        strip(tree.text(n)).is_empty() && tree.kids(n).iter().rev().all(|c| trailing_footers(tree, *c, trailing, outside, removed))
    }
    fn help_image(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::A
            && tree.at(n, "href").starts_with('#')
            && label(tree, n).is_empty()
            && tree.kids(n).iter().any(|c| tree.tag(*c) == t::IMG && HELP_IMAGE_1.is(tree.at(*c, "alt")))
    }
    fn bar_kind(tree: &Tree, n: Id) -> &'static str {
        let tablist = tree.at(n, "role") == "tablist";
        if (!matches!(tree.tag(n), t::UL | t::OL) && !tablist) || !only_links(tree, n) {
            return "";
        }
        let links = anchors(tree, n);
        if tablist {
            return if links.iter().any(|a| !tree.at(*a, "href").starts_with('#')) { "tabs" } else { "" };
        }
        if links.iter().any(|a| tree.has(*a, "download") || tree.has(*a, "type") || BAR_KIND_1.is(tree.at(*a, "href"))) {
            return "";
        }
        let labels: Vec<String> = links.iter().map(|a| label(tree, *a).split(':').next().unwrap_or("").to_string()).collect();
        if (1..=2).contains(&links.len())
            && (links.iter().all(|a| split(tree.at(*a, "rel")).any(|r| matches!(r, "next" | "prev"))) || labels == ["previous", "next"])
        {
            return "pager";
        }
        let paired = tree
            .kids(n)
            .iter()
            .filter(|c| {
                if tree.tag(**c) != t::LI {
                    return false;
                }
                let held = anchors(tree, **c);
                held.len() == 2 && help_image(tree, held[1]) && !label(tree, held[0]).is_empty()
            })
            .count();
        let labelled = links.iter().filter(|a| !label(tree, **a).is_empty()).count();
        if labelled >= 2 && paired >= if labelled <= 6 { 1 } else { 2 } { "views" } else { "" }
    }
    fn hrefs(tree: &Tree, n: Id) -> Vec<String> {
        anchors(tree, n).iter().map(|a| tree.at(*a, "href").to_string()).collect()
    }
    fn document_bars(tree: &Tree, leading: &[Id], rest: &[Id]) -> (Vec<Id>, bool, Option<Id>) {
        let found: Vec<(Id, &str)> = leading.iter().map(|n| (*n, bar_kind(tree, *n))).filter(|f| !f.1.is_empty()).collect();
        let pager = found.iter().any(|f| f.1 == "pager");
        let mut bars: Vec<Id> = found.iter().filter(|f| f.1 != "views" || pager).map(|f| f.0).collect();
        let targets: HashSet<Vec<String>> = found.iter().filter(|f| f.1 == "pager").map(|f| hrefs(tree, f.0)).collect();
        let repeated: Vec<Id> = rest
            .iter()
            .copied()
            .filter(|n| !targets.is_empty() && bar_kind(tree, *n) == "pager" && targets.contains(&hrefs(tree, *n)))
            .collect();
        bars.extend(&repeated);
        if pager {
            let pagers: HashSet<Id> = found.iter().filter(|f| f.1 == "pager").map(|f| f.0).collect();
            for &n in leading {
                if tree.tag(n) != t::DIV || !only_links(tree, n) || !tree.walk(n).any(|i| pagers.contains(&i)) {
                    continue;
                }
                for &child in tree.kids(n) {
                    if tree.tag(child) != t::UL {
                        continue;
                    }
                    let held = hrefs(tree, child);
                    if held.iter().any(|h| h.starts_with('?')) && held.iter().all(|h| h.starts_with(['#', '?'])) {
                        bars.push(child);
                    }
                }
            }
        }
        let views = pager && found.iter().any(|f| matches!(f.1, "tabs" | "views"));
        (bars, views, repeated.last().copied())
    }
    fn numbered_body(tree: &Tree, n: Id) -> bool {
        let mut children = tree.kids(n).iter().copied().filter(|c| HEADINGS.has(tree.tag(*c)) || tree.tag(*c) == t::P);
        let (Some(a), Some(b), Some(c)) = (children.next(), children.next(), children.next()) else { return false };
        HEADINGS.has(tree.tag(a))
            && tree.tag(b) == t::P
            && NUMBERED_BODY_1.starts(&label(tree, b)).is_some()
            && tree.tag(c) == t::P
            && label(tree, c).starts_with("(2)")
    }
    fn rewrite(tree: &mut Tree, n: Id, removed: &HashSet<Id>, replaced: &HashMap<Id, Id>) -> Id {
        if let Some(&other) = replaced.get(&n) {
            return other;
        }
        let mut children = Vec::with_capacity(tree.kids(n).len());
        for c in tree.kids(n).to_vec() {
            if !removed.contains(&c) {
                children.push(rewrite(tree, c, removed, replaced));
            }
        }
        tree.with_kids(n, &children)
    }
    fn navigation(tree: &mut Tree, bars: &[Id]) -> Vec<Id> {
        let mut unique: Vec<(String, Id)> = vec![];
        let mut known = HashSet::new();
        for &bar in bars {
            let links: Vec<Id> = anchors(tree, bar).into_iter().filter(|a| !help_image(tree, *a) && !label(tree, *a).is_empty()).collect();
            if links.len() <= 6 && links.iter().all(|a| chars(&label(tree, *a)) <= 48) {
                for a in links {
                    let href = tree.at(a, "href").to_string();
                    if known.insert(href.clone()) {
                        let full = tree.text_content(a);
                        let text = tree.text_node(Kind::Dom, strip(&full), None);
                        let link = tree.replace(a, Change { kids: Some(vec![text]), ..Change::default() });
                        unique.push((href, link));
                    }
                }
            }
        }
        if unique.is_empty() {
            return vec![];
        }
        let text = tree.text_node(Kind::Dom, "Document navigation", None);
        let heading = tree.element(Kind::Dom, "h2", &[text]);
        let items: Vec<Id> = unique.iter().map(|u| tree.element(Kind::Dom, "li", &[u.1])).collect();
        vec![heading, tree.element(Kind::Dom, "ul", &items)]
    }
    fn document_order(tree: &Tree, root: Id) -> (Vec<Id>, HashMap<Id, usize>) {
        fn visit(tree: &Tree, n: Id, nodes: &mut Vec<Id>, ends: &mut HashMap<Id, usize>) {
            if framed(tree, n) {
                return;
            }
            nodes.push(n);
            for c in tree.kids(n) {
                visit(tree, *c, nodes, ends);
            }
            ends.insert(n, nodes.len());
        }
        let (mut nodes, mut ends) = (vec![], HashMap::new());
        visit(tree, root, &mut nodes, &mut ends);
        (nodes, ends)
    }
    fn leading_body(tree: &Tree, nodes: &[Id], drop: &mut HashSet<Id>) -> Option<Id> {
        let mut bodies = nodes.iter().enumerate().filter(|(_, n)| numbered_body(tree, **n));
        let (Some((start, &body)), None) = (bodies.next(), bodies.next()) else { return None };
        let before = &nodes[..start];
        if before
            .iter()
            .any(|&n| tree.tag(n) == t::P && !label(tree, n).is_empty() && !only_links(tree, n) && !tree.walk(n).any(|c| help_image(tree, c)))
        {
            return None;
        }
        drop.extend(before.iter().copied().filter(|n| help_image(tree, *n)));
        drop.insert(body);
        Some(body)
    }
    pub fn prune_page_chrome(tree: &mut Tree, root: Id, snapshot: &Page) -> R<(Id, usize)> {
        let mut root = root;
        let (mut nodes, mut ends) = document_order(tree, root);
        // The other parcel's signature takes node numbers for both sides of `ends`: an end is carried as an `Id`.
        let carried: HashMap<Id, Id> = ends.iter().map(|(n, end)| (*n, Id(*end as u32))).collect();
        let policy = trailing_policy_row(tree, &nodes, &carried, &snapshot.final_url)?;
        if let Some(policy) = policy {
            root = rewrite(tree, root, &HashSet::from([policy]), &HashMap::new());
            (nodes, ends) = document_order(tree, root);
        }
        let policy_count = usize::from(policy.is_some());
        let mut headings = (0..nodes.len()).filter(|&i| tree.tag(nodes[i]) == t::H1 && !label(tree, nodes[i]).is_empty());
        let (Some(title), None) = (headings.next(), headings.next()) else { return Ok((root, policy_count)) };
        let heading = nodes[title];
        let folded = fold(&snapshot.title);
        let shown = label(tree, heading);
        if shown != folded && !PRUNE_PAGE_CHROME_1.split(&folded).into_iter().flatten().any(|p| p == shown) {
            return Ok((root, policy_count));
        }
        let prose: Vec<usize> = (title + 1..nodes.len())
            .filter(|&i| tree.tag(nodes[i]) == t::P && chars(&label(tree, nodes[i])) >= 80 && !only(tree, nodes[i], &|tag| matches!(tag, t::A | t::LABEL)))
            .collect();
        let (Some(&first), Some(&last)) = (prose.first(), prose.last()) else { return Ok((root, policy_count)) };
        let prefix: Vec<Id> = nodes[..title].iter().copied().filter(|n| ends[n] <= title).collect();
        let mut drop = HashSet::new();
        for &n in &prefix {
            if site_links(tree, n, &snapshot.final_url)? || empty_search(tree, n, snapshot) {
                drop.insert(n);
            }
        }
        let article = (0..nodes.len()).find(|&i| tree.tag(nodes[i]) == t::ARTICLE && i < first && first < ends[&nodes[i]]).map(|i| (i, ends[&nodes[i]]));
        if let Some((start, _)) = article
            && title + 1 < start
        {
            drop.extend(nodes[title + 1..start].iter().copied().filter(|&n| ends[&n] <= start && empty_search(tree, n, snapshot)));
        }
        let beyond: HashSet<Id> = article.map_or(HashSet::new(), |(_, end)| nodes[end..].iter().copied().collect());
        let mut trailing: HashSet<Id> = nodes[ends[&nodes[last]]..].iter().copied().collect();
        trailing.extend(&beyond);
        let mut footers = HashSet::new();
        trailing_footers(tree, root, &trailing, &beyond, &mut footers);
        drop.extend(footers);
        let leading: Vec<Id> = prefix.iter().chain(&nodes[title + 1..first]).copied().collect();
        let (bars, document_controls, end_bar) = document_bars(tree, &leading, &nodes[first..]);
        drop.extend(&bars);
        let body = if document_controls { leading_body(tree, &nodes[title + 1..], &mut drop) } else { None };
        if drop.is_empty() {
            return Ok((root, policy_count));
        }
        let mut replaced = HashMap::new();
        if let Some(body) = body {
            replaced.insert(heading, tree.element(Kind::Dom, "div", &[heading, body]));
        }
        let mut navigation = navigation(tree, &bars);
        if let Some(end_bar) = end_bar
            && !navigation.is_empty()
        {
            drop.remove(&end_bar);
            replaced.insert(end_bar, tree.element(Kind::Dom, "div", &navigation));
            navigation = vec![];
        }
        let kept = rewrite(tree, root, &drop, &replaced);
        let mut children = tree.kids(kept).to_vec();
        children.extend(navigation);
        Ok((tree.with_kids(kept, &children), drop.len() + policy_count))
    }
}

/// `engine.extract.page_controls`
pub mod page_controls {
    use crate::data::page_controls::{BOX_SHARE, BOX_TAGS, FOOTERS, HEADINGS, MENU_LINK_SHARE, MENU_NAMES, MENU_SHARE, MENU_TAGS, MIN_MENU_LINKS, NOT_MENU, PART_NAMES, SIGNED};
    use crate::joint::article_body::site_names;
    use crate::joint::story_lists::prose;
    use crate::names::t;
    use crate::patterns::page_controls::{PRICE, WORDS};
    use crate::py::{lower, split, strip};
    use crate::tree::{Id, Tree};
    use std::collections::HashSet;

    /// `SMALL_BOXES.get(name, 0)`: `data.rs` has no dicts.
    fn small_box(name: &str) -> usize {
        match name {
            "signature" | "footer" | "colophon" | "copyright" => 600,
            "newsletter" | "subscribe" | "share" | "sharing" | "follow" | "social" => 100,
            _ => 0,
        }
    }
    fn words(names: &str) -> HashSet<String> {
        WORDS.all(names).into_iter().map(|w| lower(w).into_owned()).collect()
    }
    fn named(tree: &Tree, n: Id) -> String {
        ["class", "id", "aria-label"].map(|k| tree.at(n, k)).join(" ")
    }
    fn names(tree: &Tree, n: Id) -> HashSet<String> {
        if ["class", "id", "aria-label"].iter().all(|k| tree.at(n, k).is_empty()) {
            return HashSet::new();
        }
        words(&named(tree, n))
    }
    /// `_signs_a_message`
    fn signs_a_message(tree: &Tree, n: Id) -> bool {
        split(tree.at(n, "class")).any(|name| {
            let words: HashSet<String> = WORDS.all(name).into_iter().map(|w| lower(w).into_owned()).collect();
            words.contains("signature") && SIGNED.iter().any(|w| words.contains(*w))
        })
    }
    fn real_links(tree: &Tree, n: Id) -> usize {
        tree.walk(n)
            .filter(|a| {
                let href = strip(tree.at(*a, "href"));
                tree.tag(*a) == t::A && !href.is_empty() && !["#", "javascript:", "mailto:", "tel:"].iter().any(|p| href.starts_with(p))
            })
            .count()
    }
    fn has_prose(tree: &Tree, n: Id) -> bool {
        tree.walk(n).any(|i| HEADINGS.has(tree.tag(i))) || prose(tree, n, &HashSet::new()) > 0
    }
    fn is_menu(tree: &Tree, n: Id, parent: Id, total: usize) -> bool {
        if !MENU_TAGS.has(tree.tag(n)) || matches!(tree.at(n, "role"), "tablist" | "tab") {
            return false;
        }
        let names = names(tree, n);
        if !MENU_NAMES.iter().any(|w| names.contains(*w)) || NOT_MENU.iter().any(|w| names.contains(*w)) {
            return false;
        }
        let stats = tree.stats(n);
        let stripped = stats.stripped() as usize;
        real_links(tree, n) as i64 >= MIN_MENU_LINKS
            && stripped > 0
            && (stripped as f64) < total as f64 * MENU_SHARE
            && stats.anchor_chars as f64 >= stripped as f64 * MENU_LINK_SHARE
            && !has_prose(tree, n)
            && !PRICE.is(&tree.text_content(n))
            && prose(tree, parent, &HashSet::from([n])) == 0
            && words(&site_names(tree, n, &named(tree, n))).iter().any(|w| MENU_NAMES.contains(&w.as_str()))
    }
    fn is_small_box(tree: &Tree, n: Id, total: usize) -> bool {
        if !BOX_TAGS.has(tree.tag(n)) {
            return false;
        }
        let mut names = names(tree, n);
        if FOOTERS.iter().any(|w| names.contains(*w)) && PART_NAMES.iter().any(|w| names.contains(*w)) {
            names.retain(|w| !FOOTERS.contains(&w.as_str()));
        }
        if names.contains("signature") && !signs_a_message(tree, n) {
            names.remove("signature");
        }
        let limit = names.iter().map(|w| small_box(w)).max().unwrap_or(0);
        let size = if limit > 0 { tree.stats(n).stripped() as usize } else { 0 };
        size > 0
            && size <= limit
            && (size as f64) < total as f64 * BOX_SHARE
            && !tree.walk(n).any(|i| tree.tag(i) == t::H1 || super::article_tail::kept(tree, i, None))
            && words(&site_names(tree, n, &named(tree, n))).iter().any(|w| names.contains(w) && small_box(w) > 0)
    }
    fn found(tree: &Tree, root: Id) -> HashSet<Id> {
        let total = tree.stats(root).stripped() as usize;
        let mut found = HashSet::new();
        let mut pending = vec![(root, root)];
        while let Some((n, parent)) = pending.pop() {
            if n != root && (is_menu(tree, n, parent, total) || is_small_box(tree, n, total)) {
                found.insert(n);
            } else {
                pending.extend(tree.kids(n).iter().map(|c| (*c, n)));
            }
        }
        found
    }
    fn without(tree: &mut Tree, n: Id, drop: &HashSet<Id>) -> (Id, usize) {
        let mut children = Vec::with_capacity(tree.kids(n).len());
        let mut removed = 0;
        for child in tree.kids(n).to_vec() {
            if drop.contains(&child) {
                removed += 1;
                continue;
            }
            let (kept, count) = without(tree, child, drop);
            children.push(kept);
            removed += count;
        }
        (tree.with_kids(n, &children), removed)
    }
    pub fn prune_page_controls(tree: &mut Tree, root: Id) -> (Id, usize) {
        let drop = found(tree, root);
        if drop.is_empty() { (root, 0) } else { without(tree, root, &drop) }
    }
}

/// `engine.extract.promoted_links`
pub mod promoted_links {
    use super::{framed, split_url};
    use crate::data::promoted_links::{CONTENT, HEADING_WORDS, MIN_LINKS};
    use crate::data::story_lists::BODY_MIN;
    use crate::fail::R;
    use crate::joint::story_lists::{prose, same_site};
    use crate::names::t;
    use crate::py::{lower, partition, split};
    use crate::tree::{Id, Tree};
    use crate::url::{unquote, urlsplit};
    use std::collections::{HashMap, HashSet};

    #[derive(Clone, Copy, Default)]
    struct Tally {
        paid: usize,
        other: usize,
        words: usize,
    }
    fn paid(tree: &Tree, anchor: Id, page: &str, host: &str) -> R<bool> {
        let Some(parts) = urlsplit(tree.at(anchor, "href"))? else { return Ok(false) };
        let target = parts.hostname().unwrap_or_default();
        if !matches!(parts.scheme.as_str(), "http" | "https") || target.is_empty() || same_site(&target, host)? {
            return Ok(false);
        }
        if split(&lower(tree.at(anchor, "rel"))).any(|r| r == "sponsored") {
            return Ok(true);
        }
        Ok(lower(&unquote(&unquote(&format!("{}?{}", parts.path, parts.query)))).contains(page))
    }
    fn linked(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::A && !tree.at(n, "href").is_empty()
    }
    fn tally(tree: &Tree, n: Id, page: &str, host: &str, memo: &mut HashMap<Id, Tally>) -> R<Tally> {
        let words = || split(tree.text(n)).count();
        if tree.tag(n) == t::TEXT {
            return Ok(Tally { words: words(), ..Tally::default() });
        }
        let made = if linked(tree, n) {
            if paid(tree, n, page, host)? { Tally { paid: 1, ..Tally::default() } } else { Tally { other: 1, ..Tally::default() } }
        } else if framed(tree, n) || CONTENT.has(tree.tag(n)) {
            Tally { other: 1, ..Tally::default() }
        } else {
            let mut sum = Tally { words: words(), ..Tally::default() };
            for c in tree.kids(n) {
                let more = tally(tree, *c, page, host, memo)?;
                sum = Tally { paid: sum.paid + more.paid, other: sum.other + more.other, words: sum.words + more.words };
            }
            sum
        };
        memo.insert(n, made);
        Ok(made)
    }
    fn paid_block(tally: Tally) -> bool {
        tally.paid as i64 >= MIN_LINKS && tally.other == 0 && tally.words as i64 <= HEADING_WORDS
    }
    fn prose_of(tree: &Tree, n: Id) -> usize {
        prose(tree, n, &HashSet::new())
    }
    fn prune(tree: &mut Tree, n: Id, memo: &HashMap<Id, Tally>, seen: usize, root: bool) -> (Option<Id>, usize, usize) {
        let Some(&tally) = memo.get(&n).filter(|t| t.paid as i64 >= MIN_LINKS) else { return (Some(n), 0, prose_of(tree, n)) };
        if !root && seen as i64 >= BODY_MIN && paid_block(tally) {
            return (None, 1, 0);
        }
        let mut children = vec![];
        let (mut removed, mut passed) = (0, 0);
        for child in tree.kids(n).to_vec() {
            let (kept, count, prose) = prune(tree, child, memo, seen + passed, false);
            removed += count;
            passed += prose;
            children.extend(kept);
        }
        (Some(tree.with_kids(n, &children)), removed, passed)
    }
    fn enough_paid(tree: &Tree, root: Id, page: &str, host: &str) -> R<bool> {
        let mut found = 0i64;
        for n in tree.walk(root) {
            if linked(tree, n) && paid(tree, n, page, host)? {
                found += 1;
                if found >= MIN_LINKS {
                    return Ok(true);
                }
            }
        }
        Ok(false)
    }
    pub fn prune_promoted_links(tree: &mut Tree, root: Id, page_url: &str) -> R<(Id, usize)> {
        let page = lower(partition(page_url, "#").0).into_owned();
        let host = split_url(page_url)?.hostname().unwrap_or_default();
        if page.is_empty() || host.is_empty() || !enough_paid(tree, root, &page, &host)? {
            return Ok((root, 0));
        }
        let mut memo = HashMap::new();
        tally(tree, root, &page, &host, &mut memo)?;
        let (kept, removed, _) = prune(tree, root, &memo, 0, true);
        Ok((kept.unwrap_or(root), removed))
    }
}
