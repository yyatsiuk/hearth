//! Questions about one element or a small part of the page.

/// `engine.extract.article_body`
pub mod article_body {
    use crate::data::article_body::OPENING;
    use crate::names::t;
    use crate::patterns::article_body::{ARTICLE_TYPES, BODY_NAME, PARTS};
    use crate::py::{alnum, digit, head, lower, lstrip, split, strip};
    use crate::tree::{Id, Tree};

    pub fn element_names(tree: &Tree, n: Id) -> String {
        lower(&format!("{} {}", tree.at(n, "class"), tree.at(n, "id"))).into_owned()
    }
    fn called(name: &str, text: &str) -> bool {
        let mut from = 0;
        while let Some(at) = text[from..].find(name).map(|i| i + from) {
            let (before, after) = (text[..at].chars().next_back(), &text[at + name.len()..]);
            if after.starts_with('(') && !before.is_some_and(|c| alnum(c) || c == '_') {
                return !after[1..].chars().next().is_some_and(digit) && !lower(after).starts_with("(c)");
            }
            let Some(first) = text[at..].chars().next() else { return false };
            from = at + first.len_utf8();
        }
        false
    }
    fn site_part(part: &str, opening: &str) -> String {
        if called(part, opening) {
            return String::new();
        }
        part.split('_').map(|piece| if called(piece, opening) { "" } else { piece }).collect::<Vec<_>>().join("_")
    }
    /// These names of a box without the name of the method whose signature the box holds.
    pub fn site_names(tree: &Tree, n: Id, named: &str) -> String {
        let text = tree.text_content(n);
        let opening = head(lstrip(&text), OPENING as usize);
        PARTS.sub(named, |part, out| out.push_str(&site_part(part.all(), opening))).into_owned()
    }
    pub fn is_article_body(tree: &Tree, n: Id) -> bool {
        tree.attrs(n).len() > 0 && (lower(tree.at(n, "itemprop")) == "articlebody" || BODY_NAME.is(&element_names(tree, n)))
    }
    /// Whether the page's own metadata calls it an article.
    pub fn declares_article(tree: &Tree, root: Id) -> bool {
        tree.walk(root).any(|n| {
            if tree.tag(n) != t::META {
                return tree.attr(n, "itemtype").is_some_and(|i| ARTICLE_TYPES.is(i));
            }
            let key = tree.attr(n, "property").filter(|p| !p.is_empty()).unwrap_or_else(|| tree.at(n, "name"));
            match &*lower(strip(key)) {
                "og:type" => lower(strip(tree.at(n, "content"))) == "article",
                "article:published_time" | "article:modified_time" => true,
                _ => false,
            }
        })
    }
    pub fn is_archive(tree: &Tree, root: Id) -> bool {
        tree.walk(root).any(|n| tree.tag(n) == t::BODY && split(&lower(tree.at(n, "class"))).any(|c| c == "archive"))
    }
}

/// `engine.extract.code.diff`
pub mod code_diff {
    use crate::data::code_diff::CODE_HEADING_CLASSES;
    use crate::names::t;
    use crate::py::{lower, split, strip};
    use crate::tree::{Id, Tree};

    /// A `<ul>` whose non-empty items are all `<section>` or `<article>`.
    pub fn is_section_list(tree: &Tree, n: Id) -> bool {
        if tree.tag(n) != t::UL {
            return false;
        }
        let mut any = false;
        for li in tree.kids(n).iter().filter(|c| tree.tag(**c) == t::LI && !strip(&tree.text_content(**c)).is_empty()) {
            any = true;
            let mut parts = tree.kids(*li).iter().filter(|c| !(tree.tag(**c) == t::TEXT && strip(tree.text(**c)).is_empty()) && !tree.name(**c).starts_with("::")).peekable();
            if parts.peek().is_none() || !parts.all(|e| matches!(tree.tag(*e), t::SECTION | t::ARTICLE)) {
                return false;
            }
        }
        any
    }
    pub fn is_code_heading(tree: &Tree, n: Id) -> bool {
        split(tree.at(n, "class")).any(|c| CODE_HEADING_CLASSES.contains(&&*lower(c)))
    }
}

/// `engine.extract.code.fields`
pub mod code_fields {
    use crate::data::code_fields::{EDITOR_ANCESTOR_CLASSES, SH_OPTIONS};
    use crate::patterns::code_fields::{BRUSH_CLASS, LANG_CLASS, LANGUAGE_FROM_ATTRS_1};
    use crate::py::{lower, split, strip};
    use crate::tree::{Change, Id, Tree, set};

    /// The code language an element declares, or "".
    pub fn language_from_attrs(tree: &Tree, n: Id) -> String {
        for key in ["data-code-lang", "data-language", "data-lang"] {
            let value = strip(tree.at(n, key));
            if !value.is_empty() {
                return value.into();
            }
        }
        let classes = tree.at(n, "class");
        if classes.is_empty() {
            return String::new();
        }
        if let Some(m) = LANG_CLASS.search(classes) {
            return m.at(1).into();
        }
        if let Some(m) = BRUSH_CLASS.search(classes) {
            return lower(m.at(1)).into();
        }
        let lowered: Vec<String> = split(classes).map(|c| lower(c).into_owned()).collect();
        let named = |skip: &dyn Fn(&str) -> bool| {
            split(classes).zip(&lowered).find(|(token, low)| !skip(low) && LANGUAGE_FROM_ATTRS_1.whole(token).is_some()).map(|x| x.1.clone())
        };
        let has = |name: &str| lowered.iter().any(|l| l == name);
        let brush = if has("syntaxhighlighter") { named(&|l| SH_OPTIONS.contains(&l)) } else { None };
        brush.or_else(|| if has("sourcecode") { named(&|l| l == "sourcecode") } else { None }).unwrap_or_default()
    }
    pub fn is_editor_ancestor(tree: &Tree, n: Id) -> bool {
        split(tree.at(n, "class")).any(|c| EDITOR_ANCESTOR_CLASSES.contains(&&*lower(c)))
    }
    pub fn promote_contenteditable(tree: &mut Tree, n: Id) -> Id {
        let mut attrs = tree.attr_pairs(n);
        attrs.retain(|a| a.0 != "contenteditable");
        let lang = language_from_attrs(tree, n);
        if !lang.is_empty() {
            set(&mut attrs, "data-code-lang", &lang);
        }
        tree.replace(n, Change { tag: Some("pre"), attrs: Some(attrs), ..Change::default() })
    }
}

/// `engine.extract.collapsed_panels`
pub mod collapsed_panels {
    use super::page_completeness::promises_text;
    use crate::data::collapsed_panels::{CHROME, ROLES};
    use crate::data::output_warning_text::INCOMPLETE;
    use crate::patterns::collapsed_panels::{FURNITURE, NAVBOX};
    use crate::py::head;
    use crate::tree::{Id, Tree};
    use crate::value::V;
    use std::collections::HashMap;

    pub fn chrome(tree: &Tree, n: Id) -> bool {
        CHROME.has(tree.tag(n))
            || tree.attrs(n).any(|(k, v)| match k {
                "role" => ROLES.contains(&v),
                "aria-modal" => v == "true",
                "popover" => true,
                "class" => FURNITURE.is(v),
                _ => false,
            })
    }
    /// Navigation, menus, dialogs, consent panels and navigation boxes.
    pub fn is_furniture(tree: &Tree, n: Id) -> bool {
        chrome(tree, n) || tree.attr(n, "class").is_some_and(|c| NAVBOX.is(c))
    }
    pub fn missing_names(names: &[String]) -> Vec<String> {
        names.iter().filter(|n| promises_text(n)).map(|n| head(n, 80).to_string()).collect()
    }
    #[derive(Clone, Debug, Default)]
    pub struct Panels {
        /// A replacement enters the visibility pass at the original node's position.
        pub bodies: HashMap<Id, Option<Id>>,
        pub missing: Vec<String>,
        pub tab_warnings: Vec<String>,
    }
    impl Panels {
        pub fn warning(&self, empty_sections: &[String]) -> Option<String> {
            let empty = missing_names(empty_sections);
            let mut missing = empty.clone();
            missing.extend(missing_names(&self.missing));
            let count = missing.len();
            if count == 0 {
                return None;
            }
            let what = if missing.iter().all(|n| n.ends_with(['?', '\u{ff1f}'])) { "answer" } else { "section" };
            let qualifier = if empty.is_empty() { " collapsed" } else { "" };
            let s = if count == 1 { "" } else { "s" };
            let mut unique: Vec<&str> = vec![];
            for name in missing.iter().map(String::as_str).filter(|n| !n.is_empty()) {
                if !unique.contains(&name) {
                    unique.push(name);
                }
            }
            let shown: Vec<String> = unique.iter().take(3).map(|n| format!("\u{201c}{n}\u{201d}")).collect();
            let names = match shown.len() {
                0 => String::new(),
                n if n == count => format!(" ({})", shown.join(", ")),
                n => format!(" ({}, and {} more)", shown.join(", "), count - n),
            };
            Some(format!("{INCOMPLETE}{count}{qualifier} {what}{s} had no text in the captured page{names}."))
        }
    }
    impl From<&V> for Panels {
        fn from(v: &V) -> Panels {
            let V::Map(bodies) = v.get("bodies") else { panic!("Panels without bodies") };
            let texts = |name: &str| v.get(name).strs().iter().map(|s| s.to_string()).collect();
            Panels {
                bodies: bodies.iter().filter_map(|(k, b)| Some((k.opt_node()?, b.opt_node()))).collect(),
                missing: texts("missing"),
                tab_warnings: texts("tab_warnings"),
            }
        }
    }
    impl From<Panels> for V {
        fn from(p: Panels) -> V {
            let mut bodies: Vec<_> = p.bodies.into_iter().collect();
            bodies.sort();
            let bodies = V::Map(bodies.into_iter().map(|(k, b)| (k.into(), b.into())).collect());
            V::rec("Panels", vec![("bodies", bodies), ("missing", p.missing.into()), ("tab_warnings", p.tab_warnings.into())])
        }
    }
}

/// `engine.extract.drawn_tables`
pub mod drawn_tables {
    use crate::data::drawn_tables::GRID;
    use crate::names::t;
    use crate::patterns::drawn_tables::INLINE_NONE;
    use crate::tree::{Id, Tree};

    pub fn is_table(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::TABLE || tree.attr(n, "role").is_some_and(|r| GRID.contains(&r))
    }
    pub fn is_row(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::TR || tree.attr(n, "role") == Some("row")
    }
    pub fn own_hidden(tree: &Tree, n: Id) -> bool {
        !tree.boxed(n) && (tree.has(n, "hidden") || tree.style(n, "display") == Some("none") || tree.attr(n, "style").is_some_and(|s| INLINE_NONE.is(s)))
    }
    pub fn is_cell(tree: &Tree, n: Id) -> bool {
        matches!(tree.tag(n), t::TD | t::TH) || matches!(tree.attr(n, "role"), Some("columnheader" | "rowheader" | "gridcell" | "cell"))
    }
    /// The rows of a table, or the cells of a row, without those of a table inside.
    pub fn parts(tree: &Tree, root: Id, rows: bool) -> Vec<Id> {
        let mut pending: Vec<Id> = tree.kids(root).iter().rev().copied().collect();
        let mut out = vec![];
        while let Some(n) = pending.pop() {
            if is_table(tree, n) || own_hidden(tree, n) {
                continue;
            }
            if if rows { is_row(tree, n) } else { is_cell(tree, n) } {
                out.push(n);
            } else {
                pending.extend(tree.kids(n).iter().rev());
            }
        }
        out
    }
    pub fn table_rows(tree: &Tree, table: Id) -> Vec<Id> {
        parts(tree, table, true)
    }
    pub fn row_cells(tree: &Tree, row: Id) -> Vec<Id> {
        parts(tree, row, false)
    }
    pub fn header_row(tree: &Tree, row: Id) -> bool {
        let cells = row_cells(tree, row);
        let heads = |c: &Id| tree.attr(*c, "role") == Some("columnheader") || (tree.tag(*c) == t::TH && tree.attr(*c, "scope") != Some("row"));
        !cells.is_empty() && cells.iter().all(heads)
    }
    pub fn indexed_window_row(tree: &Tree, n: Id) -> bool {
        tree.has(n, "data-index") && tree.style(n, "position") == Some("absolute") && tree.at(n, "style").contains("translate")
    }
}

/// `engine.detect.subscription`, the part other parcels use
pub mod detect_subscription {
    use crate::names::t;
    use crate::py::lower;
    use crate::tree::{Id, Tree};

    /// Not the article's own visible text. `skip` is `SKIP_TAGS` unless the caller says otherwise.
    pub fn skipped(tree: &Tree, n: Id, skip: impl Fn(u16) -> bool) -> bool {
        skip(tree.tag(n))
            || tree.tag(n) == t::IFRAME
            || tree.frame_url(n).is_some_and(|u| !u.is_empty())
            || tree.attrs(n).any(|(k, v)| match k {
                "id" => lower(v) == "comments",
                "role" => v == "comment",
                "aria-hidden" => lower(v) == "true",
                "hidden" => true,
                _ => false,
            })
            || tree.styles(n).any(|(k, v)| match k {
                "display" => v == "none",
                "visibility" => matches!(v, "hidden" | "collapse"),
                "opacity" => v == "0",
                _ => false,
            })
    }
}

/// `engine.detect.verdict.Verdict`
pub mod detect_verdict {
    use crate::value::V;

    #[derive(Clone, Debug, PartialEq)]
    pub struct Block {
        pub kind: String,
        pub evidence: String,
        pub suggestion: String,
    }
    #[derive(Clone, Debug, PartialEq)]
    pub struct Verdict {
        /// "ok", "blocked", "login_wall", ...
        pub status: String,
        pub block: Option<Block>,
        pub warnings: Vec<String>,
    }
    impl From<Block> for V {
        fn from(b: Block) -> V {
            V::rec("BlockInfo", vec![("kind", b.kind.into()), ("evidence", b.evidence.into()), ("suggestion", b.suggestion.into())])
        }
    }
    impl From<Verdict> for V {
        fn from(v: Verdict) -> V {
            V::rec("Verdict", vec![("status", v.status.into()), ("block", v.block.into()), ("warnings", v.warnings.into())])
        }
    }
    impl From<&V> for Verdict {
        fn from(v: &V) -> Verdict {
            let block = v.get("block");
            let text = |name: &str| block.get(name).str().to_string();
            Verdict {
                status: v.get("status").str().into(),
                block: (!block.is_none()).then(|| Block { kind: text("kind"), evidence: text("evidence"), suggestion: text("suggestion") }),
                warnings: v.get("warnings").strs().iter().map(|s| s.to_string()).collect(),
            }
        }
    }
}

/// `engine.extract.markdown_math`, the part other parcels use
pub mod markdown_math {
    use crate::data::markdown_math::EQUATION_TABLES;
    use crate::names::t;
    use crate::patterns::markdown_math::NUMBER;
    use crate::py::{split, strip};
    use crate::tree::{Id, Tree};

    pub fn is_math_node(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::MATH || tree.name(n) == "mjx-container" || tree.has(n, "data-tex") || split(tree.at(n, "class")).any(|c| c == "katex")
    }
    pub fn inline_math(source: &str) -> String {
        let value = strip(source);
        if NUMBER.whole(value).is_some() { value.into() } else { format!("${source}$") }
    }
    pub fn is_equation_table(tree: &Tree, n: Id) -> bool {
        tree.tag(n) == t::TABLE && split(tree.at(n, "class")).any(|c| EQUATION_TABLES.contains(&c))
    }
}

/// `engine.extract.page_completeness`, the part other parcels use
pub mod page_completeness {
    use crate::data::page_completeness::{CHROME, SCOPE};
    use crate::patterns::page_completeness::{AFTER_COLLECTION, BEFORE_COLLECTION, COUNT};
    use crate::py::{fold, strip_of};
    use crate::tree::{Id, Tree};

    pub fn promises_text(name: &str) -> bool {
        let counts: Vec<&str> = [&COUNT, &AFTER_COLLECTION, &BEFORE_COLLECTION].into_iter().flat_map(|p| p.each(name)).map(|m| m.at(1)).collect();
        counts.is_empty() || counts.iter().any(|c| !matches!(strip_of(&fold(c), "0,"), "" | "zero" | "no" | "none"))
    }
    /// Drawn nodes in document order, without furniture and hidden parts.
    pub fn visible(tree: &Tree, root: Id) -> Vec<Id> {
        let (mut pending, mut out) = (vec![root], vec![]);
        while let Some(n) = pending.pop() {
            let skip = SCOPE.has(tree.tag(n))
                || tree.attrs(n).any(|(k, v)| k == "hidden" || (k == "role" && CHROME.contains(&v)))
                || tree.styles(n).any(|(k, v)| match k {
                    "visibility" => matches!(v, "hidden" | "collapse"),
                    "display" => v == "none",
                    "opacity" => v == "0",
                    _ => false,
                });
            if skip {
                continue;
            }
            if tree.boxed(n) {
                out.push(n);
            }
            pending.extend(tree.kids(n).iter().rev());
        }
        out
    }
}

/// `engine.extract.selection.controls`, the part other parcels use
pub mod selection_controls {
    use crate::tree::{Id, Tree};

    pub fn role(tree: &Tree, n: Id) -> &str {
        tree.at(n, "role")
    }
    pub fn hidden(tree: &Tree, n: Id) -> bool {
        tree.attrs(n).any(|(k, v)| k == "hidden" || k == "inert" || (k == "aria-hidden" && v == "true"))
            || tree.styles(n).any(|(k, v)| match k {
                "display" => v == "none",
                "opacity" => v == "0",
                "visibility" => matches!(v, "hidden" | "collapse"),
                _ => false,
            })
    }
    pub fn visible(tree: &Tree, n: Id) -> bool {
        tree.rect(n).is_some_and(|r| r.w > 0.0 && r.h > 0.0) && !hidden(tree, n)
    }
}

/// `engine.snapshot.selection_values`
pub mod snapshot_selection_values {
    use crate::data::snapshot_selection_values::DATES;
    use crate::patterns::snapshot_selection_values::{CAMEL_CASE, DATE_RANGE, INPUT_VALUE_1, PRIVATE, TOKEN, TRAVEL_TEXT};
    use crate::py::{alpha, chars, every, lower, printable, split, squash};

    pub fn private_field(value: &str) -> bool {
        PRIVATE.is(&CAMEL_CASE.put(value, " ").replace(['_', '-'], " "))
    }
    pub fn short_text(value: &str) -> String {
        let text = squash(value);
        if chars(&text) > 56 || split(&text).count() > 8 || !(text.is_empty() || every(&text, printable)) || TOKEN.is(&text) {
            return String::new();
        }
        text
    }
    /// The kind of value a field holds that may be shown, or "". `attr` answers for the element's attributes.
    pub fn input_kind<'a>(attr: impl Fn(&str) -> Option<&'a str>) -> String {
        let private = |key: &&str| attr(key).is_some_and(private_field);
        if attr("role") == Some("searchbox") || ["id", "name", "autocomplete", "aria-label"].iter().any(private) {
            return String::new();
        }
        let kind = lower(attr("type").unwrap_or("text")).into_owned();
        if DATES.contains(&&*kind) || kind == "text" { kind } else { String::new() }
    }
    pub fn input_value(value: &str, kind: &str) -> String {
        let value = short_text(value);
        let free = kind == "text" && !value.chars().any(alpha) && DATE_RANGE.whole(&value).is_none();
        let odd = DATES.contains(&kind) && INPUT_VALUE_1.whole(&value).is_none();
        if free || odd { String::new() } else { value }
    }
    pub fn scoped_input(label: &str, kind: &str) -> bool {
        DATES.contains(&kind) || (kind == "text" && TRAVEL_TEXT.whole(label).is_some())
    }
}

/// `engine.extract.story_lists`, the part other parcels use
pub mod story_lists {
    use super::article_body::element_names;
    use crate::data::story_lists::{INLINE, PROSE_MIN};
    use crate::fail::R;
    use crate::names::t;
    use crate::patterns::story_lists::COMMENTS;
    use crate::py::{chars, lower, split, squash, strip};
    use crate::tree::{Id, Tree};
    use crate::url::urlsplit;
    use std::collections::HashSet;

    /// The heading that is the page's own title: the one the document title repeats, or else the first.
    pub fn title(tree: &Tree, root: Id, page_title: &str) -> Option<Id> {
        let headings: Vec<Id> = tree.walk(root).filter(|n| tree.tag(*n) == t::H1).collect();
        let named = lower(&squash(page_title)).into_owned();
        let repeats = |h: &&Id| {
            let text = squash(&tree.text_content(**h));
            let text = lower(&text);
            chars(&text) >= 10 && named.contains(&*text)
        };
        headings.iter().find(repeats).or(headings.first()).copied()
    }
    pub fn site(url: &str) -> R<String> {
        let host = urlsplit(url)?.and_then(|p| p.hostname()).unwrap_or_default();
        Ok(host.strip_prefix("www.").unwrap_or(&host).to_string())
    }
    pub fn same_site(first: &str, second: &str) -> R<bool> {
        let (a, b) = (site(first)?, site(second)?);
        Ok(!a.is_empty() && (a == b || a.ends_with(&format!(".{b}")) || b.ends_with(&format!(".{a}"))))
    }
    pub fn may_contain_replies(tree: &Tree, n: Id) -> bool {
        tree.attrs(n).len() > 0
            && (COMMENTS.is(&element_names(tree, n))
                || matches!(&*lower(strip(tree.at(n, "role"))), "feed" | "comment")
                || split(&lower(tree.at(n, "itemprop"))).any(|p| p == "comment")
                || tree.at(n, "itemtype").trim_end_matches('/').ends_with("/Comment"))
    }
    pub fn is_inline(tree: &Tree, n: Id) -> bool {
        INLINE.has(tree.tag(n)) && tree.kids(n).iter().all(|k| is_inline(tree, *k))
    }
    pub fn run_prose(tree: &Tree, run: &[Id]) -> usize {
        let mut text = String::new();
        for n in run {
            tree.text_into(*n, &mut text);
        }
        let size = chars(strip(&text));
        if (size as i64) < PROSE_MIN {
            return 0;
        }
        let linked: usize = run.iter().flat_map(|n| tree.walk(*n)).filter(|a| tree.tag(*a) == t::A).map(|a| tree.stats(a).chars as usize).sum();
        if linked * 2 < size { size } else { 0 }
    }
    /// Characters of running text under `n`: unlinked lines of a paragraph's length. Nothing below `skip` counts.
    pub fn prose(tree: &Tree, n: Id, skip: &HashSet<Id>) -> usize {
        if tree.tag(n) == t::TEXT || skip.contains(&n) {
            return 0;
        }
        let (mut total, mut start) = (0, 0);
        let kids = tree.kids(n);
        for (i, k) in kids.iter().enumerate() {
            if !is_inline(tree, *k) {
                total += run_prose(tree, &kids[start..i]) + prose(tree, *k, skip);
                start = i + 1;
            }
        }
        total + run_prose(tree, &kids[start..])
    }
    pub fn prose_chars(tree: &Tree, n: Id) -> usize {
        prose(tree, n, &HashSet::new())
    }
}
