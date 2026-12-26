//! Parcel `repeats`, the worked example: repeated blocks and gallery captions.
//!
//! One module for each Python module, its functions in Python's order and under Python's names. A comment says only what
//! the Rust does differently; the reasons for a rule stay in the Python source.
use crate::fail::R;
use crate::tree::Tree;
use crate::value::V;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    match name {
        "gallery_captions.prune_gallery_captions" => Some(gallery_captions::prune_gallery_captions(t, a.get("root").node()).map(V::from)),
        "repeated_blocks.drop_repeated_blocks" => Some(Ok(repeated_blocks::drop_repeated_blocks(t, a.get("root").node()).into())),
        _ => None,
    }
}

/// `engine.extract.gallery_captions`
pub mod gallery_captions {
    use crate::data::gallery_captions::{INLINE, VARIANTS};
    use crate::fail::R;
    use crate::names::t;
    use crate::patterns::gallery_captions::GALLERY;
    use crate::py::{lower, rstrip, split, squash, strip};
    use crate::tree::{Id, Tree};
    use crate::url::clean_url;

    fn has_class(tree: &Tree, n: Id, names: &[&str]) -> bool {
        split(&lower(tree.at(n, "class"))).any(|c| names.contains(&c))
    }
    fn is_gallery(tree: &Tree, n: Id) -> bool {
        ["class", "id"].iter().any(|k| tree.attr(n, k).is_some_and(|v| GALLERY.is(v)))
    }
    fn text_only(tree: &Tree, n: Id) -> bool {
        matches!(tree.tag(n), t::PRE | t::CODE | t::MATH) || tree.name(n) == "mjx-container" || tree.has(n, "data-tex") || has_class(tree, n, &["katex"])
    }
    fn image_alts(tree: &Tree, root: Id) -> R<Vec<String>> {
        let (mut pending, mut alts) = (vec![root], vec![]);
        while let Some(n) = pending.pop() {
            if text_only(tree, n) || (n != root && is_gallery(tree, n)) {
                continue;
            }
            pending.extend(tree.kids(n));
            let drawn = tree.rect(n).is_some_and(|r| r.w.min(r.h) > 1.0);
            if tree.tag(n) != t::IMG || !drawn {
                continue;
            }
            let alt = squash(tree.at(n, "alt"));
            if split(&alt).count() >= 3 && clean_url(tree.at(n, "src"), "https://example.invalid")?.is_some() {
                alts.push(alt);
            }
        }
        Ok(alts)
    }
    fn caption_text(tree: &Tree, n: Id) -> String {
        if !matches!(tree.tag(n), t::DIV | t::P | t::SPAN | t::FIGCAPTION | t::SMALL) {
            return String::new();
        }
        let blank = |k: &Id| tree.tag(*k) == t::TEXT && strip(tree.text(*k)).is_empty();
        let mut kids = tree.kids(n).iter().filter(|k| !blank(k));
        let n = match (kids.next(), kids.next()) {
            (Some(only), None) if tree.tag(*only) == t::P && strip(tree.text(n)).is_empty() => *only,
            _ => n,
        };
        let mut text = tree.text(n).to_string();
        for k in tree.kids(n) {
            let other = |x: Id| !INLINE.has(tree.tag(x)) || (tree.tag(x) == t::A && !tree.at(x, "href").is_empty());
            if tree.walk(*k).any(other) {
                return String::new();
            }
            let label = tree.text_content(*k);
            let word = lower(label.trim_matches([' ', '\u{2026}', '.'])).into_owned();
            if has_class(tree, *k, &["more-caption"]) && matches!(word.as_str(), "more" | "less") {
                continue;
            }
            text.push_str(&label);
        }
        squash(&text)
    }
    fn matches_alt(tree: &Tree, n: Id, variant: &str, alts: &[String]) -> bool {
        let text = caption_text(tree, n);
        let mut text = text.as_str();
        if variant == "caption-truncated" {
            text = text.strip_suffix("...").unwrap_or(text);
            text = rstrip(text.strip_suffix('\u{2026}').unwrap_or(text));
        }
        if text.is_empty() {
            return false;
        }
        if variant == "credit" {
            return alts.iter().any(|a| format!(" {a} ").contains(&format!(" {text} ")));
        }
        alts.iter().any(|a| a.strip_prefix(text).is_some_and(|rest| rest.is_empty() || rest.starts_with(' ')))
    }
    pub fn prune_gallery_captions(tree: &mut Tree, root: Id) -> R<(Id, usize)> {
        let mut removed = 0;
        let kept = visit(tree, root, &[], &[], &mut removed)?;
        Ok((kept.unwrap_or(root), removed))
    }
    fn visit(tree: &mut Tree, n: Id, gallery: &[String], alts: &[String], removed: &mut usize) -> R<Option<Id>> {
        if tree.kids(n).is_empty() || text_only(tree, n) || (tree.tag(n) == t::A && !tree.at(n, "href").is_empty()) {
            return Ok(Some(n));
        }
        let (own_gallery, own_alts);
        let (mut gallery, mut alts) = (gallery, alts);
        if is_gallery(tree, n) {
            own_gallery = image_alts(tree, n)?;
            (gallery, alts) = (&own_gallery, &[]);
        }
        if !gallery.is_empty() {
            if matches!(tree.tag(n), t::FIGURE | t::LI) || has_class(tree, n, &["slide"]) {
                own_alts = image_alts(tree, n)?;
                alts = &own_alts;
            } else if has_class(tree, n, &["control-panel", "caption-remote"]) {
                alts = gallery;
            }
            if !alts.is_empty() && VARIANTS.iter().any(|v| has_class(tree, n, &[v]) && matches_alt(tree, n, v, alts)) {
                *removed += 1;
                return Ok(None);
            }
        }
        let mut kids = Vec::with_capacity(tree.kids(n).len());
        for i in 0..tree.kids(n).len() {
            kids.extend(visit(tree, tree.kids(n)[i], gallery, alts, removed)?);
        }
        Ok(Some(tree.with_kids(n, &kids)))
    }
}

/// `engine.extract.repeated_blocks`
pub mod repeated_blocks {
    use crate::data::repeated_blocks::{BLOCKS, ITEMS, KEPT, MIN_WORDS, SERIES};
    use crate::joint::story_lists::is_inline;
    use crate::joint::text_leaf::bare_text;
    use crate::names::{heading, t};
    use crate::patterns::repeated_blocks::QUOTE;
    use crate::py::{decimal, fold, split, squash, units};
    use crate::tree::{Id, Tree};
    use crate::value::V;
    use std::collections::{HashMap, HashSet};

    /// The page with its copies dropped, and what they were.
    pub struct Repeats {
        pub root: Id,
        pub blocks: usize,
        pub dropped_words: usize,
        pub series_words: usize,
    }
    impl From<Repeats> for V {
        fn from(r: Repeats) -> V {
            let held = vec![("root", r.root.into()), ("blocks", r.blocks.into()), ("dropped_words", r.dropped_words.into()), ("series_words", r.series_words.into())];
            V::rec("Repeats", held)
        }
    }
    #[derive(Clone, Copy)]
    struct First {
        record: Option<Id>,
        whole: bool,
        section: usize,
        wrapped: Option<Id>,
    }
    #[derive(Default)]
    struct Seen {
        first: HashMap<String, First>,
        linked: HashMap<String, String>,
        section: usize,
        dropped_words: usize,
        series_words: usize,
        removed: usize,
    }
    #[derive(Clone, Copy, Default)]
    struct Where {
        record: Option<Id>,
        quote: bool,
        wrapped: Option<Id>,
    }
    #[derive(Clone, Copy, Default)]
    struct Place {
        grouped: bool,
        wrapped: bool,
        alone: bool,
        series: bool,
    }
    fn normalized(tree: &Tree, n: Id) -> String {
        squash(&fold(&tree.text_content(n)))
    }
    fn text(tree: &Tree, n: Id) -> Option<String> {
        if i64::from(tree.stats(n).chars) < MIN_WORDS * 2 {
            return None;
        }
        let mut out = normalized(tree, n);
        if (split(&out).count() as i64) < MIN_WORDS {
            return None;
        }
        for k in tree.walk(n) {
            let target = tree.attr(k, "href").filter(|h| !h.is_empty()).unwrap_or_else(|| tree.at(k, "src"));
            if !target.is_empty() {
                out.push('\0');
                out.push_str(target);
            }
        }
        Some(out)
    }
    /// Shared class words without their numbers, and "" for the tag of an item; each once.
    fn traits(tree: &Tree, n: Id) -> Vec<String> {
        let mut out: Vec<String> = split(tree.at(n, "class")).map(|c| c.replace(decimal, "")).filter(|c| !c.is_empty()).collect();
        if ITEMS.has(tree.tag(n)) {
            out.push(String::new());
        }
        out.sort_unstable();
        out.dedup();
        out
    }
    fn grouped(tree: &Tree, kids: &[Id]) -> HashSet<Id> {
        if kids.len() < 2 {
            return HashSet::new();
        }
        let held: Vec<Vec<String>> = kids.iter().map(|k| traits(tree, *k)).collect();
        let mut counts: HashMap<(u16, &str), usize> = HashMap::new();
        for (k, traits) in kids.iter().zip(&held) {
            for one in traits {
                *counts.entry((tree.tag(*k), one)).or_default() += 1;
            }
        }
        let alike = |k: &Id, traits: &[String]| traits.iter().any(|one| counts[&(tree.tag(*k), one.as_str())] > 1);
        kids.iter().zip(&held).filter(|(k, traits)| alike(k, traits)).map(|x| *x.0).collect()
    }
    /// The bare wrappers whose contents are alike.
    fn wrapped(tree: &Tree, kids: &[Id]) -> HashSet<Id> {
        let mut held: Vec<(Id, Id)> = vec![];
        for &child in kids {
            let mut inner = child;
            while tree.kids(inner).len() == 1 && traits(tree, inner).is_empty() {
                inner = tree.kids(inner)[0];
            }
            if inner != child {
                held.push((child, inner));
            }
        }
        let alike = grouped(tree, &held.iter().map(|h| h.1).collect::<Vec<_>>());
        held.into_iter().filter(|h| alike.contains(&h.1)).map(|h| h.0).collect()
    }
    fn another_record(tree: &Tree, here: Option<Id>, first: Option<Id>) -> bool {
        matches!((here, first), (Some(a), Some(b)) if a != b && normalized(tree, a) != normalized(tree, b))
    }
    fn leaf(tree: &Tree, n: Id) -> bool {
        if matches!(tree.tag(n), t::UL | t::OL) || tree.kids(n).iter().all(|k| is_inline(tree, *k)) {
            return true;
        }
        let mut parts = tree.kids(n).iter().filter(|k| tree.stats(**k).stripped() > 0);
        matches!((parts.next(), parts.next()), (Some(only), None) if leaf(tree, *only))
    }
    fn earlier(key: &str, seen: &Seen) -> Option<First> {
        if let Some(first) = seen.first.get(key) {
            return Some(*first);
        }
        let (text, targets) = key.split_once('\0')?;
        let longer = seen.linked.get(text)?;
        let held: HashSet<&str> = longer.split('\0').skip(1).collect();
        if targets.split('\0').all(|x| held.contains(x)) { seen.first.get(longer).copied() } else { None }
    }
    fn remember(key: String, first: First, seen: &mut Seen) {
        if let Some((text, _)) = key.split_once('\0') {
            if !seen.linked.contains_key(text) {
                seen.linked.insert(text.to_string(), key.clone());
            }
        }
        seen.first.entry(key).or_insert(first);
    }
    fn is_copy(tree: &Tree, n: Id, first: First, seen: &Seen, here: Where) -> bool {
        if !here.quote && first.section != seen.section && leaf(tree, n) {
            return false;
        }
        if here.quote && !first.whole {
            return false;
        }
        if !here.quote && (another_record(tree, here.record, first.record) || another_record(tree, here.wrapped, first.wrapped)) {
            return false;
        }
        !tree.walk(n).any(|k| KEPT.has(tree.tag(k)))
    }
    fn framed(tree: &Tree, n: Id) -> bool {
        tree.frame_url(n).is_some_and(|u| !u.is_empty())
    }
    fn key(tree: &Tree, n: Id) -> Option<String> {
        if BLOCKS.has(tree.tag(n)) && !framed(tree, n) { text(tree, n) } else { None }
    }
    fn read(tree: &mut Tree, n: Id, key_of: Option<String>, seen: &mut Seen, here: Where, place: Place) -> Option<Id> {
        if heading(tree.tag(n)) {
            seen.section += 1;
            return Some(n);
        }
        if KEPT.has(tree.tag(n)) || framed(tree, n) {
            return Some(n);
        }
        if let Some(key) = key_of.as_ref() {
            if place.series && seen.first.contains_key(key) {
                seen.series_words += units(&tree.text_content(n));
                return Some(n);
            }
        }
        if let Some(first) = key_of.as_ref().filter(|_| !place.series).and_then(|k| earlier(k, seen)) {
            if is_copy(tree, n, first, seen, here) {
                seen.dropped_words += units(&tree.text_content(n));
                seen.removed += 1;
                return None;
            }
        }
        let kids = tree.kids(n).to_vec();
        let mut kept = Vec::with_capacity(kids.len());
        if !kids.is_empty() {
            let quote = here.quote || tree.tag(n) == t::BLOCKQUOTE || tree.attr(n, "class").is_some_and(|c| QUOTE.is(c));
            let inner = Where {
                record: if place.grouped { Some(n) } else { here.record },
                quote,
                wrapped: if place.wrapped { Some(n) } else { here.wrapped },
            };
            let (grouped, wrapped) = (grouped(tree, &kids), wrapped(tree, &kids));
            let texts: Vec<bool> = kids.iter().map(|k| tree.stats(*k).stripped() > 0).collect();
            let single = texts.iter().filter(|x| **x).count() == 1;
            let keys: Vec<Option<String>> = kids.iter().map(|k| key(tree, *k)).collect();
            let mut times: HashMap<String, i64> = HashMap::new();
            for own in keys.iter().flatten() {
                *times.entry(own.clone()).or_default() += 1;
            }
            for ((k, own), text) in kids.iter().copied().zip(keys).zip(texts) {
                if bare_text(tree, k) {
                    kept.push(k);
                    continue;
                }
                let series = own.as_ref().is_some_and(|o| times[o] >= SERIES) && leaf(tree, k);
                kept.extend(read(tree, k, own, seen, inner, Place { grouped: grouped.contains(&k), wrapped: wrapped.contains(&k), alone: single && text, series }));
            }
        }
        if let Some(key) = key_of {
            let first = First { record: here.record, whole: place.alone, section: seen.section, wrapped: here.wrapped };
            remember(key, first, seen);
        }
        Some(tree.with_kids(n, &kept))
    }
    pub fn drop_repeated_blocks(tree: &mut Tree, root: Id) -> Repeats {
        let mut seen = Seen::default();
        let own = key(tree, root);
        let kept = read(tree, root, own, &mut seen, Where::default(), Place::default());
        Repeats { root: kept.unwrap_or(root), blocks: seen.removed, dropped_words: seen.dropped_words, series_words: seen.series_words }
    }
}
