//! `list_entries`, `list_numbers`, `table_entries`, `definition_headings`, `text.reference_names`.

/// `engine.extract.list_entries`
pub mod list_entries {
    use crate::data::list_entries::{LINKED, LISTS};
    use crate::names::t;
    use crate::py::strip;
    use crate::tree::{Change, Id, Kind, Tree};

    pub fn spread(tree: &mut Tree, node: Id, items: &[u16]) -> Option<Vec<Id>> {
        let tag = tree.tag(node);
        if items.contains(&tag) {
            return Some(vec![node]);
        }
        if LISTS.has(tag) || tag == t::TABLE {
            return None;
        }
        let kids = tree.kids(node).to_vec();
        let parts: Vec<(Id, Option<Vec<Id>>)> = kids.iter().map(|&c| (c, spread(tree, c, items))).collect();
        if parts.iter().all(|p| p.1.is_none()) {
            return None;
        }
        let mut flat = vec![];
        for (child, found) in parts {
            match found.filter(|f| !f.is_empty()) {
                Some(found) => flat.extend(found),
                None => flat.push(child),
            }
        }
        if tag != t::A {
            return Some(flat);
        }
        // A link around an item is a link inside it, where Markdown can write it.
        for part in &mut flat {
            if LINKED.has(tree.tag(*part)) {
                let inner = tree.kids(*part).to_vec();
                let link = tree.replace(node, Change { kids: Some(inner), ..Change::default() });
                *part = tree.replace(*part, Change { kids: Some(vec![link]), ..Change::default() });
            }
        }
        Some(flat)
    }

    pub fn is_blank(tree: &Tree, node: Id) -> bool {
        tree.tag(node) == t::TEXT && strip(tree.text(node)).is_empty()
    }

    fn close_run(tree: &mut Tree, entries: &mut Vec<Id>, run: &mut Vec<Id>) {
        if !run.iter().all(|&n| is_blank(tree, n)) {
            entries.push(tree.element(Kind::Block, "div", run));
        }
        run.clear();
    }

    pub fn list_entries(tree: &mut Tree, node: Id) -> Vec<Id> {
        let (mut entries, mut run): (Vec<Id>, Vec<Id>) = (vec![], vec![]);
        let kids = tree.kids(node).to_vec();
        let mut parts = vec![];
        for child in kids {
            match spread(tree, child, &[t::LI]).filter(|f| !f.is_empty()) {
                Some(found) => parts.extend(found),
                None => parts.push(child),
            }
        }
        for part in parts {
            if tree.tag(part) == t::LI {
                close_run(tree, &mut entries, &mut run);
                entries.push(part);
            } else if LISTS.has(tree.tag(part))
                && entries.last().is_some_and(|&e| tree.tag(e) == t::LI)
                && run.iter().all(|&n| is_blank(tree, n))
            {
                run.clear();
                let at = entries.len() - 1;
                let mut held = tree.kids(entries[at]).to_vec();
                held.push(part);
                entries[at] = tree.replace(entries[at], Change { kids: Some(held), ..Change::default() });
            } else {
                run.push(part);
            }
        }
        close_run(tree, &mut entries, &mut run);
        entries
    }
}

/// `engine.extract.list_numbers`
pub mod list_numbers {
    use crate::data::list_numbers::{INT_MAX, MARKDOWN_MAX, ROMAN};
    use crate::patterns::list_numbers::INTEGER;
    use crate::py::{is_upper, upper};
    use crate::tree::{Id, Tree};

    pub fn html_integer(value: Option<&str>) -> Option<i64> {
        let m = INTEGER.starts(value.unwrap_or(""))?;
        let digits = m.at(2).trim_start_matches('0');
        if digits.len() > 10 {
            return None;
        }
        let number = if digits.is_empty() { 0 } else { digits.parse::<i64>().ok()? } * if m.at(1) == "-" { -1 } else { 1 };
        (-INT_MAX - 1 <= number && number <= INT_MAX).then_some(number)
    }

    pub fn ordinals(tree: &Tree, node: Id, items: &[Id]) -> Vec<i64> {
        let descending = tree.has(node, "reversed");
        let start = html_integer(tree.attr(node, "start")).unwrap_or(if descending { items.len() as i64 } else { 1 });
        let step = if descending { -1 } else { 1 };
        let mut number = start - step;
        items
            .iter()
            .map(|&item| {
                number = html_integer(tree.attr(item, "value")).unwrap_or(number + step);
                number
            })
            .collect()
    }

    fn letters(mut number: i64) -> String {
        let mut text = vec![];
        while number != 0 {
            let remainder = (number - 1) % 26;
            number = (number - 1) / 26;
            text.push((b'a' + remainder as u8) as char);
        }
        text.iter().rev().collect()
    }

    fn numeral(mut number: i64) -> String {
        let mut text = String::new();
        for &(size, symbol) in ROMAN {
            for _ in 0..number / size {
                text.push_str(symbol);
            }
            number %= size;
        }
        text
    }

    pub fn label(number: i64, kind: &str) -> String {
        let text = if matches!(kind, "a" | "A") && number >= 1 {
            letters(number)
        } else if matches!(kind, "i" | "I") && (1..=3999).contains(&number) {
            numeral(number)
        } else {
            return number.to_string();
        };
        if is_upper(kind) { upper(&text) } else { text }
    }

    pub fn is_markdown_numbering(numbers: &[i64], kind: &str) -> bool {
        !matches!(kind, "a" | "A" | "i" | "I")
            && numbers.first().is_some_and(|&n| n >= 0)
            && numbers.last().is_some_and(|&n| n <= MARKDOWN_MAX)
            && numbers.windows(2).all(|w| w[1] == w[0] + 1)
    }
}

/// `engine.extract.table_entries`
pub mod table_entries {
    use super::list_entries::{is_blank, spread};
    use crate::data::table_entries::{CELLS, COLUMNS, PARTS, SECTIONS};
    use crate::names::t;
    use crate::tree::{Id, Kind, Tree};
    use crate::value::V;

    pub struct SettledTable {
        pub table: Id,
        pub before: Vec<Id>,
        pub after: Vec<Id>,
    }
    impl From<SettledTable> for V {
        fn from(s: SettledTable) -> V {
            V::rec("SettledTable", vec![("table", s.table.into()), ("before", s.before.into()), ("after", s.after.into())])
        }
    }

    fn parts(tree: &mut Tree, node: Id, tags: &[u16]) -> Vec<Id> {
        let mut out = vec![];
        for child in tree.kids(node).to_vec() {
            match spread(tree, child, tags).filter(|f| !f.is_empty()) {
                Some(found) => out.extend(found),
                None => out.push(child),
            }
        }
        out
    }

    #[derive(Default)]
    struct Settling {
        before: Vec<Id>,
        after: Vec<Id>,
        captioned: bool,
        in_rows: bool,
    }

    impl Settling {
        fn outside(&mut self, part: Id) {
            if self.in_rows { self.after.push(part) } else { self.before.push(part) }
        }

        fn row(&mut self, tree: &mut Tree, node: Id) -> Id {
            let mut kept = vec![];
            for part in parts(tree, node, &[t::TD, t::TH]) {
                if CELLS.has(tree.tag(part)) || is_blank(tree, part) {
                    kept.push(part);
                } else {
                    self.outside(part);
                }
            }
            self.in_rows = true;
            tree.with_kids(node, &kept)
        }

        fn close_row(&mut self, tree: &mut Tree, kept: &mut Vec<Id>, cells: &mut Vec<Id>) {
            if !cells.is_empty() {
                let row = tree.element(Kind::Plain, "tr", cells);
                kept.push(self.row(tree, row));
                cells.clear();
            }
        }

        fn section(&mut self, tree: &mut Tree, node: Id) -> Id {
            let (mut kept, mut cells) = (vec![], vec![]);
            let tags = [t::TD, t::TH, t::THEAD, t::TBODY, t::TFOOT, t::CAPTION, t::COLGROUP, t::COL, t::TR];
            debug_assert!(tags.iter().all(|&x| PARTS.has(x)));
            for part in parts(tree, node, &tags) {
                let tag = tree.tag(part);
                if CELLS.has(tag) {
                    cells.push(part);
                    continue;
                }
                if is_blank(tree, part) {
                    kept.push(part);
                    continue;
                }
                self.close_row(tree, &mut kept, &mut cells);
                if tag == t::TR {
                    kept.push(self.row(tree, part));
                } else if SECTIONS.has(tag) {
                    kept.push(self.section(tree, part));
                } else if COLUMNS.has(tag) && !(tag == t::CAPTION && self.captioned) {
                    self.captioned = self.captioned || tag == t::CAPTION;
                    kept.push(part);
                } else {
                    self.outside(part);
                }
            }
            self.close_row(tree, &mut kept, &mut cells);
            tree.with_kids(node, &kept)
        }
    }

    pub fn settled_table(tree: &mut Tree, node: Id) -> SettledTable {
        let mut walk = Settling::default();
        let table = walk.section(tree, node);
        SettledTable { table, before: walk.before, after: walk.after }
    }
}

/// `engine.extract.definition_headings`
pub mod definition_headings {
    use crate::fail::R;
    use crate::names::{heading, t};
    use crate::py::strip;
    use crate::tree::{Id, Tree};

    /// The dict in the order Python fills it: the term, its level and the terms it names.
    pub type Definitions = Vec<(Id, (i64, Vec<Id>))>;

    fn signature(tree: &Tree, term: Id) -> R<bool> {
        let whole = tree.text_content(term);
        let text = strip(&whole);
        let code = tree.kids(term).iter().any(|&c| tree.tag(c) == t::CODE && strip(&tree.text_content(c)) == text);
        Ok(!super::reference_names::declared_name(text, code).is_empty())
    }

    fn put(headings: &mut Definitions, key: Id, value: (i64, Vec<Id>)) {
        match headings.iter_mut().find(|h| h.0 == key) {
            Some(h) => h.1 = value,
            None => headings.push((key, value)),
        }
    }

    fn visit(tree: &Tree, node: Id, mut level: i64, headings: &mut Definitions) -> R<i64> {
        let tag = tree.tag(node);
        if heading(tag) {
            return Ok(i64::from(tag - t::H1) + 1);
        }
        if tag == t::DL {
            entries(tree, node, level, headings)?;
        } else {
            for &child in tree.kids(node) {
                level = visit(tree, child, level, headings)?;
            }
        }
        Ok(level)
    }

    fn entries(tree: &Tree, group: Id, parent: i64, headings: &mut Definitions) -> R<()> {
        let mut terms: Vec<Id> = vec![];
        let mut level = parent;
        for &child in tree.kids(group) {
            let tag = tree.tag(child);
            if tag == t::DT {
                terms.push(child);
            } else if tag == t::DD {
                if !terms.is_empty() {
                    level = parent;
                    let mut any = false;
                    for &term in &terms {
                        if signature(tree, term)? {
                            any = true;
                            break;
                        }
                    }
                    if any {
                        level = 6.min(parent.max(1) + 1);
                        put(headings, terms[0], (level, terms.clone()));
                        for &alias in &terms[1..] {
                            put(headings, alias, (level, vec![]));
                        }
                    }
                }
                terms.clear();
                visit(tree, child, level, headings)?;
            } else if tag == t::DIV {
                entries(tree, child, parent, headings)?;
                terms.clear();
            }
        }
        Ok(())
    }

    pub fn definition_headings(tree: &Tree, root: Id) -> R<Definitions> {
        let mut headings = vec![];
        visit(tree, root, 0, &mut headings)?;
        Ok(headings)
    }
}

/// `text.reference_names`
pub mod reference_names {
    use crate::patterns::text_reference_names::{DECLARATION, DECLARED_NAME_1, DECLARED_NAME_2};
    use crate::py::{is_upper, strip};

    pub fn declared_name(text: &str, code: bool) -> String {
        let text = strip(text);
        if let Some(m) = DECLARATION.starts(text)
            && let Some(found) = m.name("call").or_else(|| m.name("class")).or_else(|| m.name("option"))
        {
            return found.to_string();
        }
        if code && DECLARED_NAME_1.whole(text).is_some() {
            let last = DECLARED_NAME_2.split(text).last().copied().flatten().unwrap_or("");
            if last.chars().next().is_some_and(|c| is_upper(c.encode_utf8(&mut [0; 4]))) {
                return text.to_string();
            }
        }
        String::new()
    }
}
