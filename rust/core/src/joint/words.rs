//! Readings of a piece of text.

/// `text.markdown_cells`
pub mod text_markdown_cells {
    use crate::patterns::text_markdown_cells::PIPE;
    use crate::py::strip;

    pub fn cells(row: &str) -> Vec<&str> {
        let text = strip(row);
        let text = text.strip_prefix('|').unwrap_or(text);
        let text = text.strip_suffix('|').unwrap_or(text);
        PIPE.split(text).into_iter().map(|c| strip(c.unwrap_or(""))).collect()
    }
}

/// `engine.extract.time_text`, the part other parcels use
pub mod time_text {
    use crate::patterns::time_text::DATE_FREE;
    use crate::py::squash;

    /// Whether the shown text is only a day number or a clock.
    pub fn date_free(text: &str) -> bool {
        DATE_FREE.whole(&squash(text)).is_some()
    }
}

/// `engine.extract.place.own_words`, the part other parcels use
pub mod place_own_words {
    use crate::data::place_own_words::MARKERS;

    pub fn has_marker(text: &str) -> bool {
        MARKERS.iter().any(|m| text.contains(&m[1..m.len() - 1]))
    }
}

/// `engine.extract.structured_data`
pub mod structured_data {
    use crate::data::structured_data::{LD_CAP, LD_DEPTH};
    use crate::fail::R;
    use crate::joint::json::{J, loads};
    use crate::py::{chars, strip};

    /// The type names of an `@type` value, each once. "https://schema.org/Article" and "schema:Article" are "Article".
    pub fn schema_types(value: &J) -> Vec<&str> {
        let mut out: Vec<&str> = vec![];
        for name in value.each().iter().filter_map(J::str) {
            let last = name.rsplit('/').next().unwrap_or("").rsplit(':').next().unwrap_or("");
            if !out.contains(&last) {
                out.push(last);
            }
        }
        out
    }
    /// The dicts of a JSON-LD document, those inside `@graph` and `mainEntity` after the one that holds them.
    pub fn ld_items(data: &J) -> Vec<&J> {
        let mut out = vec![];
        below(data, 0, &mut out);
        out
    }
    fn below<'a>(data: &'a J, depth: i64, out: &mut Vec<&'a J>) {
        if depth > LD_DEPTH {
            return;
        }
        if let J::List(l) = data {
            l.iter().for_each(|v| below(v, depth + 1, out));
        } else if data.is_map() {
            out.push(data);
            for key in ["@graph", "mainEntity"] {
                if let Some(v) = data.get(key) {
                    below(v, depth + 1, out);
                }
            }
        }
    }
    /// The documents of the page's JSON-LD scripts that can be read.
    pub fn ld_documents<'a>(texts: impl IntoIterator<Item = &'a str>) -> R<Vec<J>> {
        let mut out = vec![];
        for script in texts {
            let mut text = strip(script);
            for (opening, closing) in [("<!--", "-->"), ("//<![CDATA[", "//]]>"), ("<![CDATA[", "]]>")] {
                if text.starts_with(opening) && text.ends_with(closing) {
                    // Python cuts both ends even where the two marks overlap.
                    text = strip(text.get(opening.len()..text.len() - closing.len()).unwrap_or(""));
                }
            }
            if !text.is_empty() && chars(text) as i64 <= LD_CAP {
                out.extend(loads(text)?);
            }
        }
        Ok(out)
    }
}

/// `engine.extract.widgets`
pub mod widgets {
    use crate::data::widgets::{DATA_KEYS, INLINE, WIDGET_LIMIT};
    use crate::names::t;
    use crate::py::{chars, format_letter, split, squash, strip};
    use crate::tree::{Id, Tree};
    use std::collections::HashMap;

    /// Shops pad ZIPs with zero-width joiners; blanks of every kind become one space.
    pub fn clean(text: &str) -> String {
        if text.is_ascii() { squash(text) } else { squash(&text.replace(format_letter, "")) }
    }
    pub type Marker = Vec<String>;
    /// The ASCII words of a name, lower case, split also where the case changes: "storeZipCode", "HTMLParser".
    pub fn words(value: &str) -> Marker {
        let mut out: Marker = vec![];
        let (mut open, mut before) = (false, ' ');
        let mut rest = value.chars().peekable();
        while let Some(c) = rest.next() {
            if !c.is_ascii_alphanumeric() {
                (open, before) = (false, c);
                continue;
            }
            let after = rest.peek().is_some_and(char::is_ascii_lowercase);
            let turns = c.is_ascii_uppercase() && (before.is_ascii_lowercase() || before.is_ascii_digit() || (before.is_ascii_uppercase() && after));
            if !open || turns {
                out.push(String::new());
            }
            out.last_mut().expect("a word was begun").push(c.to_ascii_lowercase());
            (open, before) = (true, c);
        }
        out
    }
    /// Markers by their first word.
    pub type Index = HashMap<String, Vec<Marker>>;
    pub fn index<'a>(markers: impl IntoIterator<Item = &'a str>) -> Index {
        let mut out = Index::new();
        for marker in markers.into_iter().map(words).filter(|m| !m.is_empty()) {
            out.entry(marker[0].clone()).or_default().push(marker);
        }
        out
    }
    pub fn values(tree: &Tree, n: Id) -> Vec<&str> {
        let mut out: Vec<&str> = tree.attr(n, "id").into_iter().chain(split(tree.at(n, "class"))).chain(tree.attr(n, "aria-label")).collect();
        out.extend(tree.attrs(n).filter(|a| DATA_KEYS.contains(&a.0)).map(|a| a.1));
        out
    }
    /// Whether a marker's words run in one of the node's names, not followed by an option.
    pub fn marked(tree: &Tree, n: Id, markers: &Index, options: impl Fn(&str) -> bool) -> bool {
        values(tree, n).into_iter().any(|value| {
            let tokens = words(value);
            (0..tokens.len()).any(|start| {
                markers.get(&tokens[start]).into_iter().flatten().any(|m| tokens[start..].starts_with(m) && tokens.get(start + m.len()).is_none_or(|next| !options(next)))
            })
        })
    }
    /// A line with words of its own is a sentence; a line of only elements is a row of widgets.
    pub fn worded(tree: &Tree, n: Id) -> bool {
        tree.kids(n).iter().any(|c| tree.tag(*c) == t::TEXT && !strip(tree.text(*c)).is_empty())
    }
    /// Each node's whole text, read once (None past a widget's size), and whether it is a line.
    #[derive(Default)]
    pub struct Texts {
        known: HashMap<Id, (Option<String>, bool)>,
    }
    impl Texts {
        pub fn get(&mut self, tree: &Tree, n: Id) -> (Option<String>, bool) {
            if !self.known.contains_key(&n) {
                let made = self.read(tree, n);
                self.known.insert(n, made);
            }
            self.known[&n].clone()
        }
        pub fn text(&mut self, tree: &Tree, n: Id) -> Option<String> {
            self.get(tree, n).0
        }
        pub fn line(&mut self, tree: &Tree, n: Id) -> bool {
            self.get(tree, n).1
        }
        fn read(&mut self, tree: &Tree, n: Id) -> (Option<String>, bool) {
            if tree.tag(n) == t::TEXT {
                return (Some(clean(tree.text(n))), true);
            }
            let (mut parts, mut line, mut long) = (vec![], true, false);
            for k in tree.kids(n) {
                let (text, one) = self.get(tree, *k);
                line = line && INLINE.has(tree.tag(*k)) && one;
                long |= text.is_none();
                parts.extend(text.filter(|t| !t.is_empty() && !long));
            }
            let joined = parts.join(" ");
            ((!long && chars(&joined) as i64 <= WIDGET_LIMIT).then_some(joined), line)
        }
    }
}

/// `output.sections`, the part other parcels use
pub mod output_sections {
    use crate::patterns::output_sections::FENCE;
    use crate::py::strip;

    /// The open fence after one more line.
    pub fn fence_after_line(fence: Option<&str>, line: &str) -> Option<String> {
        match FENCE.starts(line) {
            Some(m) => fence_after(fence, m.at(1), m.at(2)),
            None => fence.map(str::to_string),
        }
    }
    /// The open fence after a fence line, by the CommonMark rules.
    pub fn fence_after(fence: Option<&str>, run: &str, rest: &str) -> Option<String> {
        let Some(open) = fence else {
            return (!(run.starts_with('`') && rest.contains('`'))).then(|| run.to_string());
        };
        let closes = run.as_bytes()[0] == open.as_bytes()[0] && run.len() >= open.len() && strip(rest).is_empty();
        (!closes).then(|| open.to_string())
    }
}

/// `text.ordinals`
pub mod text_ordinals {
    use crate::data::text_ordinals::{HYPHENS, ORDINAL, ROMANCE, RUSSIAN};
    use crate::patterns::text_ordinals::{NUMBER, ROMAN};

    /// Whether the raised letters spell an ordinal on this numeral in prose.
    pub fn plain_ordinal(before: &str, ending: &str, lang: &str) -> bool {
        let Some(number) = NUMBER.search(before) else {
            return lang == "fr" && matches!(ending, "e" | "es" | "er" | "re") && ROMAN.is(before);
        };
        let separator = number.at(2);
        if HYPHENS.contains(&separator) {
            return RUSSIAN.contains(&ending);
        }
        if let Some(tail) = HYPHENS.iter().find_map(|h| ending.strip_prefix(h)) {
            return separator.is_empty() && RUSSIAN.contains(&tail);
        }
        if ORDINAL.contains(&ending) {
            return true;
        }
        if ROMANCE.contains(&ending) {
            return separator == "." || matches!(lang, "es" | "pt" | "it");
        }
        lang == "fr" && number.at(1) == "2" && matches!(ending, "d" | "ds" | "des")
    }
}

/// `text.dates`, the part other parcels use
pub mod text_dates {
    use crate::data::text_dates::MONTH_NAMES;
    use crate::py::{head, lower};
    use crate::value::V;
    use crate::when::DateTime;

    /// One stated date, with the span of instants it can mean.
    #[derive(Clone, Debug, PartialEq)]
    pub struct When {
        /// ISO 8601 at the source's precision: 2026, 2026-11, 2026-11-02 or a timestamp.
        pub text: String,
        /// Both in UTC.
        pub earliest: DateTime,
        pub latest: DateTime,
    }
    impl When {
        /// The date as the page states it, without a time.
        pub fn day(&self) -> &str {
            head(&self.text, 10)
        }
        pub fn overlaps(&self, other: &When) -> bool {
            self.earliest.instant() <= other.latest.instant() && other.earliest.instant() <= self.latest.instant()
        }
    }
    impl From<When> for V {
        fn from(w: When) -> V {
            V::rec("When", vec![("text", w.text.into()), ("earliest", w.earliest.into()), ("latest", w.latest.into())])
        }
    }
    impl From<&V> for When {
        fn from(v: &V) -> When {
            When { text: v.get("text").str().into(), earliest: v.get("earliest").into(), latest: v.get("latest").into() }
        }
    }
    pub fn month_number(word: &str) -> Option<u32> {
        let word = lower(word);
        MONTH_NAMES.iter().position(|n| word == *n || word == n[..3] || (*n == "september" && word == "sept")).map(|i| i as u32 + 1)
    }
}

/// `text.period_text`, the part other parcels use
pub mod text_period_text {
    use crate::value::V;
    use crate::when::Date;

    #[derive(Clone, Debug, PartialEq)]
    pub struct Period {
        pub first: Date,
        pub last: Date,
        pub label: String,
    }
    impl Period {
        /// -1: before the other, 1: after it, 0: they overlap.
        pub fn relation(&self, other: &Period) -> i32 {
            if self.last < other.first { -1 } else { i32::from(self.first > other.last) }
        }
    }
    #[derive(Clone, Debug, PartialEq)]
    pub struct StatedPeriod {
        pub kind: String,
        pub period: Period,
        pub bounded: bool,
        pub explicit: bool,
    }
    impl StatedPeriod {
        pub fn label(&self) -> String {
            format!("{}: {}", self.kind, self.period.label)
        }
    }
    pub fn chronological(published: Option<&StatedPeriod>, updated: Option<&StatedPeriod>) -> bool {
        let (Some(p), Some(r)) = (published, updated) else { return true };
        r.period != p.period && r.period.last >= p.period.first
    }
    impl From<Period> for V {
        fn from(p: Period) -> V {
            V::rec("Period", vec![("first", p.first.into()), ("last", p.last.into()), ("label", p.label.into())])
        }
    }
    impl From<&V> for Period {
        fn from(v: &V) -> Period {
            Period { first: v.get("first").into(), last: v.get("last").into(), label: v.get("label").str().into() }
        }
    }
    impl From<StatedPeriod> for V {
        fn from(p: StatedPeriod) -> V {
            V::rec("StatedPeriod", vec![("kind", p.kind.into()), ("period", p.period.into()), ("bounded", p.bounded.into()), ("explicit", p.explicit.into())])
        }
    }
    impl From<&V> for StatedPeriod {
        fn from(v: &V) -> StatedPeriod {
            StatedPeriod { kind: v.get("kind").str().into(), period: v.get("period").into(), bounded: v.get("bounded").bool(), explicit: v.get("explicit").bool() }
        }
    }
}

/// `text.page_date_context`, the part other parcels use
pub mod text_page_date_context {
    use crate::page::Doc;
    use crate::patterns::text_page_date_context::{BYLINE_AUTHOR_1, BYLINE_AUTHOR_2, DESTINATION, FENCE, NONEMPTY, SECTION};
    use crate::py::{fold, lstrip, rstrip, space, strip};
    use crate::re::Match;

    /// Page prose outside code samples and quotations; positions are those of the whole text.
    pub fn prose_lines(markdown: &str) -> Vec<Match<'_>> {
        let (mut fence, mut out) = (String::new(), vec![]);
        for m in NONEMPTY.each(markdown) {
            let raw = rstrip(m.all());
            let mark = FENCE.whole(raw);
            if !fence.is_empty() {
                if mark.is_some_and(|k| k.at(1).starts_with(&fence) && strip(k.at(2)).is_empty()) {
                    fence.clear();
                }
                continue;
            }
            if let Some(k) = mark {
                fence = k.at(1).into();
            } else if !raw.starts_with("    ") && !raw.starts_with('\t') && !lstrip(raw).starts_with('>') {
                out.push(m);
            }
        }
        out
    }
    /// Different sections that send readers to different places: a landing page.
    pub fn navigation_sections(markdown: &str) -> bool {
        let (mut section, mut lead) = (0, false);
        let mut first: Option<(usize, String)> = None;
        for m in prose_lines(markdown) {
            let raw = rstrip(m.all());
            let heading = SECTION.whole(raw);
            if heading.is_some() {
                section += 1;
                lead = true;
            }
            let link = DESTINATION.whole(heading.as_ref().map_or(raw, |h| h.at(1)));
            if let Some(link) = link.filter(|l| section > 0 && (lead || matches!(fold(l.at(1)).as_str(), "get started" | "learn more"))) {
                match &first {
                    Some((at, to)) if *at != section && to != link.at(2) => return true,
                    Some(_) => {}
                    None => first = Some((section, link.at(2).into())),
                }
            }
            if heading.is_none() {
                lead = false;
            }
        }
        false
    }
    /// Whether the document's title is this heading, alone or before a site's name.
    pub fn article_heading(heading: &str, doc: &Doc) -> bool {
        let title = fold(doc.title.as_deref().unwrap_or(""));
        let Some(rest) = title.strip_prefix(&fold(heading)) else { return false };
        if rest.is_empty() {
            return true;
        }
        let part = rest.trim_start_matches(space);
        let Some(after) = part.strip_prefix(['|', '\u{2014}', '\u{2013}', '-']).filter(|_| part.len() < rest.len()) else { return false };
        // `\s+.+`: at least one blank, then a line that reaches the end.
        let blanks = after.len() - after.trim_start_matches(space).len();
        let least = after.chars().next().map_or(0, char::len_utf8).max(after.rfind('\n').map_or(0, |i| i + 1));
        blanks > 0 && least <= blanks && least < after.len()
    }
    pub fn byline_author(author: &str, doc: &Doc) -> bool {
        BYLINE_AUTHOR_1.starts(author).is_some() || BYLINE_AUTHOR_2.is(author) || doc.meta("author") == Some(author)
    }
}
