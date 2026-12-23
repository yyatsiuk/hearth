//! `output.abstract_preview`, `sections` and `withheld_content`.

/// `output.sections`
pub mod output_sections {
    use crate::joint::output_sections::fence_after_line;
    use crate::patterns::output_sections::{HEADING, IN_LABEL, IN_TARGET, IN_TEXT};
    use crate::py::{chars, lines, strip};
    use crate::value::V;
    use std::borrow::Cow;

    fn code_span_end(text: &str, start: usize) -> usize {
        let ticks = text[start..].len() - text[start..].trim_start_matches('`').len();
        let end = start + ticks;
        let fence = &text[start..end];
        text[end..].find(fence).map_or(end, |close| end + close + fence.len())
    }
    struct InlineLink<'t> {
        start: usize,
        end: usize,
        label: &'t str,
    }
    /// The place after a backslash and the character it escapes; offsets are bytes.
    fn escaped(text: &str, at: usize) -> usize {
        text[at + 1..].chars().next().map_or(at + 2, |c| at + 1 + c.len_utf8())
    }
    fn match_inline_link(text: &str, start: usize) -> Option<InlineLink<'_>> {
        let bytes = text.as_bytes();
        let label_start = if bytes[start] == b'!' { start + 2 } else { start + 1 };
        let mut j = label_start;
        loop {
            if j > text.len() {
                return None;
            }
            j = IN_LABEL.search_from(text, j)?.start();
            match bytes[j] {
                b'\\' => j = escaped(text, j),
                b'`' => j = code_span_end(text, j),
                b'[' => return None,
                _ => break,
            }
        }
        if bytes.get(j + 1) != Some(&b'(') {
            return None;
        }
        let (mut k, mut depth) = (j + 2, 1);
        while depth > 0 && k <= text.len() {
            let Some(found) = IN_TARGET.search_from(text, k) else { break };
            k = found.start();
            if bytes[k] == b'\\' {
                k = escaped(text, k);
                continue;
            }
            depth += if bytes[k] == b'(' { 1 } else { -1 };
            k += 1;
        }
        (depth == 0).then(|| InlineLink { start, end: k, label: &text[label_start..j] })
    }
    fn inline_links(text: &str) -> Vec<InlineLink<'_>> {
        let mut out = vec![];
        if !text.contains("](") {
            return out;
        }
        let bytes = text.as_bytes();
        let mut i = 0;
        while i <= text.len() {
            let Some(found) = IN_TEXT.search_from(text, i) else { break };
            i = found.start();
            match bytes[i] {
                b'\\' => i = escaped(text, i),
                b'`' => i = code_span_end(text, i),
                ch => {
                    let matched = (ch == b'[' || bytes.get(i + 1) == Some(&b'[')).then(|| match_inline_link(text, i)).flatten();
                    match matched {
                        Some(link) => {
                            i = link.end;
                            out.push(link);
                        }
                        None => i += 1,
                    }
                }
            }
        }
        out
    }
    pub fn strip_links(text: &str, keep_labels: bool) -> Cow<'_, str> {
        if !text.contains("](") {
            return Cow::Borrowed(text);
        }
        let (mut out, mut at) = (String::with_capacity(text.len()), 0);
        for link in inline_links(text) {
            out.push_str(&text[at..link.start]);
            if keep_labels {
                out.push_str(link.label);
            }
            at = link.end;
        }
        out.push_str(&text[at..]);
        Cow::Owned(out)
    }
    /// `start` and `end` count characters, as in Python; `from` and `to` are the same places in bytes.
    pub struct Section {
        pub number: usize,
        pub level: usize,
        pub title: String,
        pub path: Vec<String>,
        pub start: usize,
        pub end: usize,
        pub from: usize,
        pub to: usize,
    }
    impl From<Section> for V {
        fn from(s: Section) -> V {
            let held = vec![("number", s.number.into()), ("level", s.level.into()), ("title", s.title.into()), ("path", s.path.into()), ("start", s.start.into()), ("end", s.end.into())];
            V::rec("Section", held)
        }
    }
    pub fn heading(line: &str) -> Option<(usize, String)> {
        let found = HEADING.starts(line)?;
        let bare = strip_links(found.at(2), true).replace("**", "");
        let title = match strip(&bare) {
            "" => found.at(2),
            title => title,
        };
        Some((found.at(1).len(), title.to_string()))
    }
    pub fn encloses(parent_level: usize, parent: &str, level: usize, title: &str) -> bool {
        parent_level < level || (parent_level == level && level == 5 && parent.starts_with("Chapter ") && title.starts_with("Subchapter "))
    }
    pub fn sections(markdown: &str) -> Vec<Section> {
        let mut found: Vec<Section> = vec![];
        // Places in `found`.
        let mut stack: Vec<usize> = vec![];
        let mut fence: Option<String> = None;
        let mut offset = 0;
        let held = lines(markdown);
        let at = |line: &str| line.as_ptr() as usize - markdown.as_ptr() as usize;
        for (i, line) in held.iter().enumerate() {
            let from = at(line);
            let to = held.get(i + 1).map_or(markdown.len(), |next| at(next));
            let whole = &markdown[from..to];
            let stripped = whole.trim_end_matches('\n');
            let was_fenced = fence.is_some();
            fence = fence_after_line(fence.as_deref(), stripped);
            if !was_fenced && fence.is_none() {
                if let Some((level, title)) = heading(stripped) {
                    while let Some(&top) = stack.last() {
                        if encloses(found[top].level, &found[top].title, level, &title) {
                            break;
                        }
                        stack.pop();
                        found[top].end = offset;
                        found[top].to = from;
                    }
                    let mut path: Vec<String> = stack.iter().map(|&p| found[p].title.clone()).collect();
                    path.push(title.clone());
                    stack.push(found.len());
                    found.push(Section { number: found.len() + 1, level, title, path, start: offset, end: 0, from, to: markdown.len() });
                }
            }
            offset += chars(whole);
        }
        // Those still open end with the text.
        let total = offset;
        for &open in &stack {
            found[open].end = total;
        }
        found
    }
    /// `markdown[section.start : end].partition("\n")[2].strip()`, where `end` is where the next heading starts.
    pub fn body<'t>(markdown: &'t str, held: &[Section], index: usize) -> &'t str {
        let end = held.get(index + 1).map_or(markdown.len(), |next| next.from);
        strip(crate::py::partition(&markdown[held[index].from..end], "\n").2)
    }
}

/// `output.abstract_preview`
pub mod output_abstract_preview {
    use super::output_sections::{body, sections, strip_links};
    use crate::data::output_abstract_preview::PHRASES;
    use crate::data::output_warning_text::ABSTRACT_PREVIEW;
    use crate::joint::output_sections::fence_after_line;
    use crate::py::{alpha, fold, lines, partition, split, squash};

    fn words(text: &str) -> String {
        squash(&fold(text).replace('*', "")).trim_end_matches(['.', '!']).to_string()
    }
    fn has_prose(body: &str) -> bool {
        let mut fence: Option<String> = None;
        for line in lines(body) {
            let was_fenced = fence.is_some();
            fence = fence_after_line(fence.as_deref(), line);
            if was_fenced || fence.is_some() || ["[!", "!", ">", "|", "- ", "* "].iter().any(|p| line.starts_with(p)) {
                continue;
            }
            if split(&strip_links(line, false)).filter(|w| w.chars().any(alpha)).count() >= 3 {
                return true;
            }
        }
        false
    }
    pub fn abstract_warnings(markdown: &str) -> Vec<&'static str> {
        let lowered = fold(markdown);
        if !PHRASES.iter().any(|row| lowered.contains(row[0])) {
            return vec![];
        }
        let headings = sections(markdown);
        let mut abstracts: Vec<&str> = vec![];
        for (index, section) in headings.iter().enumerate() {
            let title = words(&section.title);
            for row in PHRASES {
                let (abstract_, heading, notice) = (row[0], row[1], row[2]);
                if title != abstract_ && title != heading {
                    continue;
                }
                let body = body(markdown, &headings, index);
                if title == abstract_ && has_prose(body) {
                    abstracts.push(abstract_);
                } else if abstracts.contains(&abstract_) && title == heading {
                    let first = partition(body, "\n\n").0;
                    if words(&strip_links(first, true)) == notice {
                        return vec!["possible_paywall", ABSTRACT_PREVIEW];
                    }
                }
            }
        }
        vec![]
    }
}

/// `output.withheld_content`
pub mod output_withheld_content {
    use super::output_abstract_preview::abstract_warnings;
    use super::output_sections::{body, sections, strip_links};
    use crate::data::output_warning_text::INCOMPLETE;
    use crate::joint::output_sections::fence_after_line;
    use crate::joint::text_markdown_cells::cells;
    use crate::patterns::output_withheld_content::{
        ACCESS, FIELD, LIMITS, PLACEHOLDER, PLACEHOLDER_FIELDS_1, PLACEHOLDER_FIELDS_2, REPLACES, SECTION_GATE_1, SECTION_GATE_2,
    };
    use crate::py::{fold, lines, strip};
    use std::collections::HashSet;

    fn placeholder_fields(markdown: &str) -> bool {
        if !PLACEHOLDER.is(markdown) {
            return false;
        }
        let mut labels: HashSet<String> = HashSet::new();
        let mut section_values: Option<usize> = None;
        let mut previous = "";
        let mut fence: Option<String> = None;
        for raw in lines(markdown) {
            let was_fenced = fence.is_some();
            fence = fence_after_line(fence.as_deref(), raw);
            if was_fenced || fence.is_some() {
                previous = "";
                continue;
            }
            let line = strip(raw);
            if line.is_empty() {
                continue;
            }
            if let Some(heading) = PLACEHOLDER_FIELDS_1.starts(line) {
                section_values = FIELD.is(heading.at(1)).then_some(0);
            }
            let (mut label, mut value) = (previous, line);
            if line.starts_with('|') {
                if let [a, b] = cells(line)[..] {
                    (label, value) = (a, b);
                }
            }
            let label = label.trim_matches(['*', '#', ' ', ':']);
            if PLACEHOLDER.whole(value.trim_matches('*')).is_some() {
                if let Some(held) = section_values.as_mut() {
                    *held += 1;
                    if *held >= 2 {
                        return true;
                    }
                }
                if PLACEHOLDER_FIELDS_2.whole(label).is_some() && FIELD.is(label) {
                    labels.insert(fold(label));
                    if labels.len() > 1 {
                        return true;
                    }
                }
            }
            previous = line;
        }
        false
    }
    fn section_gate(markdown: &str) -> bool {
        if !ACCESS.is(markdown) {
            return false;
        }
        let headings = sections(markdown);
        for (index, section) in headings.iter().enumerate() {
            let body = body(markdown, &headings, index);
            let last = body.rsplit('\n').next().unwrap_or("");
            if !ACCESS.is(last) {
                continue;
            }
            let linked = strip_links(last, true);
            let prompt = linked.trim_matches(['*', ' ']);
            if let Some(limit) = LIMITS.whole(prompt) {
                let what = fold(limit.name("what").unwrap_or(""));
                let subject = what.strip_suffix(" history").unwrap_or(&what);
                let title = fold(&section.title).replace('&', " and ");
                let heading = SECTION_GATE_2.all(&title).join(" ");
                if format!(" {heading} ").contains(&format!(" {subject} ")) {
                    return true;
                }
            }
            if let Some(found) = REPLACES.whole(prompt) {
                if body == last {
                    let what = fold(found.name("what").unwrap_or(""));
                    let target = SECTION_GATE_1.put(&what, "");
                    if target == fold(&section.title).as_str() || target == "this section" {
                        return true;
                    }
                }
            }
        }
        false
    }
    pub fn access_warnings(markdown: &str) -> Vec<String> {
        let mut notes: Vec<String> = abstract_warnings(markdown).into_iter().map(str::to_string).collect();
        if section_gate(markdown) {
            notes.push(format!("{INCOMPLETE}section content withheld: the page asks for access to view it."));
        } else if placeholder_fields(markdown) {
            notes.push(format!("{INCOMPLETE}field values withheld: multiple values are printed as placeholders."));
        }
        notes
    }
}
