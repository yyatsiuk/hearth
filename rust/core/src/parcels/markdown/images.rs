//! `image_alts` and `twin_links`: which pictures' descriptions the text already holds.
use crate::fail::{Fail, R};
use crate::py;
use crate::tree::{Id, Tree};

/// `float(node.attrs.get(name, "0"))`: `Ok(None)` where Python raises ValueError.
pub fn number(tree: &Tree, n: Id, name: &str) -> R<Option<f64>> {
    let Some(value) = tree.attr(n, name) else { return Ok(Some(0.0)) };
    let text = py::strip(value);
    if !text.is_ascii() {
        return Err(Fail::Python("a size attribute in other characters"));
    }
    let bytes = text.as_bytes();
    let spaced = |i: usize| i > 0 && i + 1 < bytes.len() && bytes[i - 1].is_ascii_digit() && bytes[i + 1].is_ascii_digit();
    if (0..bytes.len()).any(|i| bytes[i] == b'_' && !spaced(i)) {
        return Ok(None);
    }
    Ok(text.replace('_', "").parse().ok())
}

/// `width > 1 and height > 1`, and the two sizes.
pub fn size(tree: &Tree, n: Id) -> R<Option<(f64, f64)>> {
    let Some(width) = number(tree, n, "rendered-width")? else { return Ok(None) };
    Ok(number(tree, n, "rendered-height")?.map(|height| (width, height)))
}

/// `engine.extract.image_alts`
pub mod image_alts {
    use super::size;
    use crate::data::image_alts::{FIGURE_MIN, ITEM_MAX, ITEM_TAGS, LINK_MAX, LONG, MIN_WORDS, NAMED_MIN, NEAR, SERIES_GAP, SERIES_MIN};
    use crate::fail::R;
    use crate::names::t;
    use crate::patterns::image_alts::{CARD, PHOTO_NUMBER, RATING, SQUASH_1, WORD};
    use crate::py;
    use crate::tree::{Id, Tree};
    use std::collections::{HashMap, HashSet};

    fn words(text: &str) -> String {
        WORD.all(&py::fold(text)).join(" ")
    }
    fn shown(tree: &Tree, n: Id) -> R<bool> {
        Ok(size(tree, n)?.is_some_and(|(w, h)| w > 1.0 && h > 1.0))
    }

    enum Item {
        Word(String),
        Picture(Id),
    }

    fn stream(tree: &Tree, n: Id, out: &mut Vec<Item>) {
        if tree.tag(n) == t::IMG {
            out.push(Item::Picture(n));
        }
        let text = tree.text(n);
        if !text.is_empty() {
            out.extend(WORD.all(&py::fold(text)).into_iter().map(|w| Item::Word(w.to_string())));
        }
        for &c in tree.kids(n) {
            stream(tree, c, out);
        }
    }

    fn only_words(items: &[Item]) -> String {
        let held: Vec<&str> = items.iter().filter_map(|i| if let Item::Word(w) = i { Some(w.as_str()) } else { None }).collect();
        held.join(" ")
    }

    pub fn repeated_descriptions(tree: &Tree, root: Id) -> R<HashSet<Id>> {
        let mut all = vec![];
        stream(tree, root, &mut all);
        let (mut said, mut repeated) = (HashSet::new(), HashSet::new());
        for (index, item) in all.iter().enumerate() {
            let Item::Picture(n) = *item else { continue };
            if !shown(tree, n)? {
                continue;
            }
            let alt = words(tree.at(n, "alt"));
            if (py::split(&alt).count() as i64) < MIN_WORDS {
                continue;
            }
            let before = only_words(&all[index.saturating_sub(NEAR as usize)..index]);
            let after = only_words(&all[index + 1..all.len().min(index + 1 + NEAR as usize)]);
            if said.contains(&alt) || format!(" {before} | {after} ").contains(&format!(" {alt} ")) {
                repeated.insert(n);
            }
            said.insert(alt);
        }
        Ok(repeated)
    }

    fn item(tree: &Tree, n: Id) -> bool {
        ITEM_TAGS.has(tree.tag(n)) || CARD.is(tree.at(n, "class"))
    }

    fn text_words(tree: &Tree, n: Id, seen: &mut HashMap<Id, i64>) -> i64 {
        if let Some(&count) = seen.get(&n) {
            return count;
        }
        let text = tree.text(n);
        let mut count = if text.is_empty() { 0 } else { WORD.all(text).len() as i64 };
        for &c in tree.kids(n) {
            count += text_words(tree, c, seen);
        }
        seen.insert(n, count);
        count
    }

    pub fn named_pictures(tree: &Tree, root: Id) -> HashSet<Id> {
        let (mut seen, mut named) = (HashMap::new(), HashSet::new());
        let mut stack: Vec<(Id, Option<Id>, Option<Id>, bool)> = vec![(root, None, None, false)];
        while let Some((n, link, held, in_figure)) = stack.pop() {
            if tree.tag(n) == t::IMG {
                if in_figure {
                    continue;
                }
                if let Some(owner) = link.or(held) {
                    let count = text_words(tree, owner, &mut seen);
                    if NAMED_MIN <= count && count <= if link.is_none() { ITEM_MAX } else { LINK_MAX } {
                        named.insert(n);
                    }
                }
                continue;
            }
            let link = if tree.tag(n) == t::A { Some(n) } else { link };
            let held = if item(tree, n) { Some(n) } else { held };
            let in_figure = in_figure || tree.tag(n) == t::FIGURE;
            stack.extend(tree.kids(n).iter().map(|&c| (c, link, held, in_figure)));
        }
        named
    }

    pub fn long_descriptions(tree: &Tree, root: Id) -> HashSet<Id> {
        let mut found = HashSet::new();
        let mut stack = vec![(root, false)];
        while let Some((n, covered)) = stack.pop() {
            if tree.tag(n) == t::IMG {
                if !covered && py::split(tree.at(n, "alt")).count() as i64 >= LONG {
                    found.insert(n);
                }
                continue;
            }
            let covered = covered || matches!(tree.tag(n), t::FIGURE | t::A);
            stack.extend(tree.kids(n).iter().map(|&c| (c, covered)));
        }
        found
    }

    pub fn image_links(tree: &Tree, root: Id) -> (HashSet<Id>, HashSet<Id>) {
        let (mut linked, mut figures) = (HashSet::new(), HashSet::new());
        let mut stack: Vec<(Id, Option<&str>, bool)> = vec![(root, None, false)];
        while let Some((n, mut href, in_figure)) = stack.pop() {
            if tree.tag(n) == t::A {
                href = Some(tree.at(n, "href"));
            }
            match href {
                Some(h) if tree.tag(n) == t::IMG => {
                    linked.insert(n);
                    if !tree.at(n, "title").is_empty() && (in_figure || (!h.is_empty() && tree.attr(n, "src") == Some(h))) {
                        figures.insert(n);
                    }
                }
                _ => {
                    let in_figure = in_figure || tree.tag(n) == t::FIGURE;
                    stack.extend(tree.kids(n).iter().map(|&c| (c, href, in_figure)));
                }
            }
        }
        (linked, figures)
    }

    fn squash(text: &str) -> String {
        SQUASH_1.put(&py::fold(text), "").into_owned()
    }

    fn photo_numbers(alt: &str) -> Vec<((String, String), i64)> {
        if RATING.is(alt) {
            return vec![];
        }
        PHOTO_NUMBER
            .each(alt)
            .iter()
            .map(|m| ((squash(&alt[..m.start()]), squash(&alt[m.end()..])), py::int(m.all()).unwrap_or(0)))
            .collect()
    }

    enum Small {
        Words(i64),
        Picture(Id),
    }

    fn small_photos(tree: &Tree, n: Id, in_figure: bool, out: &mut Vec<Small>) -> R<()> {
        if tree.tag(n) == t::IMG {
            let Some((width, height)) = size(tree, n)? else { return Ok(()) };
            let large = width >= FIGURE_MIN[0] && height >= FIGURE_MIN[1];
            if shown(tree, n)? && !large && !in_figure {
                out.push(Small::Picture(n));
            }
            return Ok(());
        }
        out.push(Small::Words(py::split(tree.text(n)).count() as i64));
        for &c in tree.kids(n) {
            small_photos(tree, c, in_figure || tree.tag(n) == t::FIGURE, out)?;
        }
        Ok(())
    }

    fn is_gallery(numbers: &[i64]) -> bool {
        numbers.iter().collect::<HashSet<_>>().len() as i64 >= SERIES_MIN
            && numbers.iter().min().is_some_and(|&n| n <= 1)
            && numbers.windows(2).all(|w| w[1] == w[0] || w[1] == w[0] + 1 || w[1] <= 1)
    }

    pub fn numbered_photos(tree: &Tree, root: Id) -> R<HashSet<Id>> {
        let mut all = vec![];
        small_photos(tree, root, false, &mut all)?;
        let mut groups: HashMap<(String, String), Vec<(i64, i64, Id)>> = HashMap::new();
        let mut words = 0;
        for item in all {
            match item {
                Small::Words(n) => words += n,
                Small::Picture(n) => {
                    let alt = tree.at(n, "alt");
                    if py::split(alt).count() as i64 >= MIN_WORDS {
                        for (key, number) in photo_numbers(alt) {
                            groups.entry(key).or_default().push((words, number, n));
                        }
                    }
                }
            }
        }
        let mut dropped = HashSet::new();
        let mut close = |chain: &mut Vec<(i64, i64, Id)>| {
            if is_gallery(&chain.iter().map(|c| c.1).collect::<Vec<_>>()) {
                dropped.extend(chain.iter().skip(1).map(|c| c.2));
            }
            chain.clear();
        };
        for members in groups.values() {
            let mut chain: Vec<(i64, i64, Id)> = vec![];
            for &member in members {
                if chain.last().is_some_and(|c| member.0 - c.0 > SERIES_GAP) {
                    close(&mut chain);
                }
                chain.push(member);
            }
            if !chain.is_empty() {
                close(&mut chain);
            }
        }
        Ok(dropped)
    }
}

/// `engine.extract.twin_links`
pub mod twin_links {
    use crate::data::twin_links::{COVER, GLUED, LABELS, NAMED_MIN, NEAR};
    use crate::fail::{Fail, R};
    use crate::names::t;
    use crate::patterns::twin_links::WORD;
    use crate::py;
    use crate::tree::{Id, Tree};
    use crate::url::urlsplit;
    use std::collections::{HashMap, HashSet};

    /// `clean(href, base)`.
    pub type Clean<'a> = dyn FnMut(&str, &str) -> R<Option<String>> + 'a;

    struct Link {
        address: String,
        start: i64,
        end: i64,
        own_words: usize,
        names: bool,
        words: HashSet<String>,
        pictures: Vec<Id>,
    }
    struct Reading<'a, 'c> {
        base: &'a str,
        clean: &'a mut Clean<'c>,
        page: String,
        words: i64,
        links: Vec<Link>,
    }

    fn defragment(url: &str) -> R<(crate::url::Split, String)> {
        let mut parts = urlsplit(url)?.ok_or(Fail::Python("an address Python cannot split"))?;
        parts.fragment.clear();
        let joined = parts.join();
        Ok((parts, joined))
    }

    fn address(href: &str, reading: &mut Reading) -> R<Option<String>> {
        let Some(url) = (reading.clean)(href, reading.base)? else { return Ok(None) };
        let (parts, joined) = defragment(&url)?;
        if parts.scheme == "mailto" || (matches!(parts.path.as_str(), "" | "/") && parts.query.is_empty()) {
            return Ok(None);
        }
        Ok((joined != reading.page).then_some(joined))
    }

    fn inside<'t>(tree: &'t Tree, n: Id, in_figure: bool, texts: &mut Vec<&'t str>, pictures: &mut Vec<Id>) {
        if tree.tag(n) == t::IMG {
            if !in_figure {
                pictures.push(n);
            }
            return;
        }
        texts.push(tree.text(n));
        for &c in tree.kids(n) {
            inside(tree, c, in_figure || tree.tag(n) == t::FIGURE, texts, pictures);
        }
    }

    fn walk(tree: &Tree, n: Id, in_figure: bool, reading: &mut Reading) -> R<()> {
        let found = if tree.tag(n) == t::A { address(tree.at(n, "href"), reading)? } else { None };
        let Some(address) = found else {
            let text = tree.text(n);
            if !text.is_empty() {
                reading.words += WORD.all(text).len() as i64;
            }
            for &c in tree.kids(n) {
                walk(tree, c, in_figure || tree.tag(n) == t::FIGURE, reading)?;
            }
            return Ok(());
        };
        let (mut texts, mut pictures) = (vec![], vec![]);
        inside(tree, n, in_figure, &mut texts, &mut pictures);
        let folded = py::fold(&texts.join(" "));
        let words = WORD.all(&folded);
        let start = reading.words;
        reading.words += words.len() as i64;
        let names = words.iter().any(|w| !LABELS.contains(w) && !py::every(w, py::digit));
        let set = words.iter().map(|w| w.to_string()).collect();
        reading.links.push(Link { address, start, end: reading.words, own_words: words.len(), names, words: set, pictures });
        Ok(())
    }

    pub fn twin_links(tree: &Tree, root: Id, base: &str, clean: &mut Clean) -> R<HashSet<Id>> {
        let page = defragment(base)?.1;
        let mut reading = Reading { base, clean, page, words: 0, links: vec![] };
        walk(tree, root, false, &mut reading)?;
        let mut by_address: HashMap<&str, Vec<usize>> = HashMap::new();
        for (i, link) in reading.links.iter().enumerate() {
            by_address.entry(&link.address).or_default().push(i);
        }
        let links = &reading.links;
        let mut twinned = HashSet::new();
        for group in by_address.values() {
            let names: Vec<usize> = group.iter().copied().filter(|&i| links[i].names).collect();
            for &o in group {
                let owner = &links[o];
                if owner.pictures.is_empty() || owner.own_words >= NAMED_MIN as usize {
                    continue;
                }
                let low = names.partition_point(|&i| links[i].end < owner.start - NEAR);
                let high = names.partition_point(|&i| links[i].start <= owner.end + NEAR);
                let mut said: HashSet<&str> = HashSet::new();
                for &i in names.get(low..high).unwrap_or(&[]) {
                    if i != o {
                        said.extend(links[i].words.iter().map(String::as_str));
                    }
                }
                for &picture in &owner.pictures {
                    let folded = py::fold(tree.at(picture, "alt"));
                    let alt = WORD.all(&folded);
                    let held = alt
                        .iter()
                        .filter(|w| said.contains(*w) || (py::chars(w) >= GLUED as usize && said.iter().any(|token| token.contains(**w))))
                        .count();
                    if !alt.is_empty() && held as f64 >= COVER * alt.len() as f64 {
                        twinned.insert(picture);
                    }
                }
            }
        }
        Ok(twinned)
    }
}
