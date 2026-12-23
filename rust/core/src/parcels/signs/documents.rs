//! `engine.document.empty_app`, `empty_article`, `engine.extract.document_link` and `wait_notice`.

/// `engine.document.empty_app`
pub mod document_empty_app {
    use crate::data::document_empty_app::{MAP_SHARE, MAX_MAP_WORDS, MAX_WORDS, TYPED};
    use crate::fail::{Fail, R};
    use crate::page::Page;
    use crate::patterns::document_empty_app::{CHOOSE, LOCATOR, NO_RESULTS, PLACE_FIELD, STATED_VALUE};
    use crate::py::{chars, head, lower, squash, strip};
    use crate::tree::{Id, Tree};
    use crate::url::{parse_qsl, urlsplit, Split};
    use crate::value::V;

    pub struct EmptyApp {
        pub line: String,
    }
    impl From<EmptyApp> for V {
        fn from(e: EmptyApp) -> V {
            V::rec("EmptyApp", vec![("line", e.line.into())])
        }
    }
    /// Python does not catch the ValueError of such an address.
    fn parts(url: &str) -> R<Split> {
        urlsplit(url)?.ok_or(Fail::Python("an address urlsplit refuses"))
    }
    fn typed_search(url: &str) -> R<bool> {
        Ok(parse_qsl(&parts(url)?.query, false).iter().any(|(k, v)| TYPED.contains(&lower(k).as_ref()) && !strip(v).is_empty()))
    }
    fn shown(tree: &Tree, n: Id) -> bool {
        tree.rect(n).is_some_and(|r| r.w > 0.0 && r.h > 0.0)
    }
    fn place_field(tree: &Tree, nodes: &[Id]) -> bool {
        nodes.iter().any(|&n| {
            tree.name(n) == "input"
                && shown(tree, n)
                && matches!(lower(tree.attr(n, "type").unwrap_or("text")).as_ref(), "text" | "search" | "")
                && PLACE_FIELD.is(&["placeholder", "aria-label", "name", "type"].map(|k| tree.at(n, k)).join(" "))
        })
    }
    fn map_widget(tree: &Tree, nodes: &[Id], page: &Page) -> bool {
        let (width, height) = page.viewport;
        nodes.iter().any(|&n| {
            matches!(tree.name(n), "canvas" | "iframe") && tree.rect(n).is_some_and(|r| r.w * r.h >= MAP_SHARE * width as f64 * height as f64)
        })
    }
    fn quoted(line: &str) -> String {
        let text = squash(&line.replace("**", "").replace('\\', ""));
        if chars(&text) > 120 { format!("{}...", head(&text, 117)) } else { text }
    }
    pub fn empty_app(tree: &Tree, page: &Page, markdown: &str, words: i64) -> R<Option<EmptyApp>> {
        let url = &page.final_url;
        if words >= MAX_WORDS || typed_search(url)? {
            return Ok(None);
        }
        let nodes: Vec<Id> = tree.walk(page.root).collect();
        let found = NO_RESULTS.search(markdown);
        if let Some(found) = found {
            if LOCATOR.is(&parts(url)?.path) || place_field(tree, &nodes) {
                return Ok(Some(EmptyApp {
                    line: format!(
                        "This page is a search app: it shows results only after a search is entered, and hearth entered nothing, so its \"{}\" line is not an answer. \
                         Next: read a store or location page of this site, or another source.",
                        quoted(found.all())
                    ),
                }));
            }
        }
        if let Some(choice) = CHOOSE.search(markdown) {
            if !STATED_VALUE.is(markdown) {
                return Ok(Some(EmptyApp {
                    line: format!(
                        "This page is a booking app: it shows dates, times or prices only after a choice is made (\"{}\"), and hearth made none, so its text is the \
                         app's controls, not an answer. Next: read the site's prices or visit page, or another source.",
                        quoted(choice.all())
                    ),
                }));
            }
        }
        if words < MAX_MAP_WORDS && map_widget(tree, &nodes, page) && place_field(tree, &nodes) {
            return Ok(Some(EmptyApp {
                line: "This page is a map app: it shows results only after a location is entered, and hearth entered nothing, so its text is the app's controls, not an answer. \
                       Next: read a location page of this site, or another source."
                    .into(),
            }));
        }
        Ok(None)
    }
}

/// `engine.document.empty_article`
pub mod document_empty_article {
    use crate::data::document_empty_article::FURNITURE;
    use crate::joint::detect_verdict::{Block, Verdict};
    use crate::joint::page_completeness::visible;
    use crate::page::Page;
    use crate::patterns::document_empty_article::{INDICATOR, METADATA, REVISION};
    use crate::py::{split, strip, units};
    use crate::tree::{Id, Tree};
    use std::collections::HashSet;

    fn only_furniture(tree: &Tree, n: Id) -> bool {
        if FURNITURE.has(tree.tag(n))
            || matches!(tree.attr(n, "role"), Some("toolbar" | "banner" | "navigation" | "status"))
            || split(tree.at(n, "class")).any(|c| METADATA.is(c))
        {
            return true;
        }
        let text = strip(tree.text(n));
        if !text.is_empty() && REVISION.whole(text).is_none() {
            return false;
        }
        tree.kids(n).iter().all(|c| only_furniture(tree, *c))
    }
    fn loading_screen(tree: &Tree, page: &Page) -> bool {
        let (width, height) = page.viewport;
        visible(tree, page.root).into_iter().any(|n| {
            let covers = tree.rect(n).is_some_and(|r| {
                tree.style(n, "position") == Some("fixed") && r.x <= 0.0 && r.y <= 0.0 && r.x + r.w >= width as f64 && r.y + r.h >= height as f64
            });
            covers
                && visible(tree, n)
                    .into_iter()
                    .any(|k| tree.name(k) == "progress" || tree.attr(k, "role") == Some("progressbar") || INDICATOR.is(tree.at(k, "class")))
        })
    }
    fn article_shell(tree: &Tree, article: Id) -> bool {
        let mut nodes = visible(tree, article).into_iter();
        let mut before: Vec<&str> = vec![];
        while let Some(n) = nodes.next() {
            if tree.name(n) == "h1" {
                let title: HashSet<Id> = visible(tree, n).into_iter().collect();
                return units(&before.join(" ")) <= 30 && !nodes.any(|k| !title.contains(&k) && !strip(tree.text(k)).is_empty());
            }
            if !strip(tree.text(n)).is_empty() {
                before.push(tree.text(n));
            }
        }
        before.is_empty()
    }
    pub fn unrendered_article(tree: &Tree, page: &Page, retained: Id, retained_units: i64) -> Option<Verdict> {
        if retained_units > 120 || !loading_screen(tree, page) {
            return None;
        }
        let main = visible(tree, page.root).into_iter().find(|n| tree.name(*n) == "main" || tree.attr(*n, "role") == Some("main"))?;
        let articles: Vec<Id> = visible(tree, main).into_iter().filter(|n| tree.name(*n) == "article").collect();
        if articles.len() != 1 || !article_shell(tree, articles[0]) || !only_furniture(tree, retained) {
            return None;
        }
        Some(Verdict {
            status: "error".into(),
            block: Some(Block {
                kind: "not_rendered".into(),
                evidence: "A loading screen still covered the page. The article body had no text when reading stopped.".into(),
                suggestion: "Try the page again later.".into(),
            }),
            warnings: vec![],
        })
    }
}

/// `engine.extract.document_link`
pub mod document_link {
    use crate::data::document_link::{LANDING_WORDS, MAX_ADDRESS};
    use crate::patterns::document_link::{LINK, SIZE};
    use crate::py::{chars, partition};

    pub fn document_link(markdown: &str, page_url: &str, words: i64) -> Option<String> {
        if words >= LANDING_WORDS {
            return None;
        }
        let page = partition(page_url, "#").0;
        for found in LINK.each(markdown) {
            let address = found.name("address").unwrap_or("");
            if SIZE.is(found.name("label").unwrap_or("")) && !address.contains('#') && chars(address) as i64 <= MAX_ADDRESS && address != page {
                return Some(address.to_string());
            }
        }
        None
    }
}

/// `engine.extract.wait_notice`
pub mod wait_notice {
    use crate::data::wait_notice::NOTICE_MAX_CHARS;
    use crate::patterns::wait_notice::WAIT;
    use crate::py::{chars, lines, strip};

    pub fn asks_to_wait(markdown: &str) -> bool {
        lines(markdown).into_iter().map(strip).any(|line| chars(line) as i64 <= NOTICE_MAX_CHARS && WAIT.is(line))
    }
}
