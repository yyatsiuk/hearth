//! Parcel `tree`: bytes or a Chrome capture to the page tree.
//!
//! The plain route gets lxml's tree as XML bytes (`build`); the Chrome route gets the capture's JSON (`decode_snapshot`).
use crate::fail::R;
use crate::tree::Tree;
use crate::value::V;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let n = |k: &str| a.get(k).node();
    Some(match name {
        "http_first_cell_variants.CellStyles._table" => Ok(cell_variants::bench_table(a.get("self"))),
        "http_first_cell_variants.CellStyles.hidden" => cell_variants::bench_hidden(a.get("self"), a.get("class_attr").str()),
        "http_first_extract.build" => {
            let V::Bytes(xml) = a.get("root") else { panic!("root is not bytes") };
            extract::build(t, xml, &a.get("linked").strs()).map(V::from)
        }
        "snapshot_articles.restore_articles" => {
            let history = a.get("history");
            let held = history.get("articles").nodes();
            let document = history.get("document_id");
            let document = (!document.is_none()).then(|| document.int());
            articles::restore_articles(t, n("root"), document, &held).map(V::from)
        }
        "snapshot_deferred.roots" => Ok(deferred::roots(t, n("root")).into()),
        "snapshot_deferred.mark_hidden" => Ok(deferred::mark_hidden(t, n("root"), &deferred::values(a.get("values"))).into()),
        "snapshot_frames.attach" => {
            let V::Map(held) = a.get("frames") else { panic!("frames") };
            let held = held.iter().map(|(k, v)| (k.int(), v.node())).collect();
            Ok(frames::attach(t, n("root"), &held).into())
        }
        "snapshot_page.decode_snapshot" => {
            let V::Bytes(raw) = a.get("raw") else { panic!("raw is not bytes") };
            page::bench_decode(t, raw, a)
        }
        "snapshot_page.mark_visible" => Ok(page::bench_mark_visible(t, a).into()),
        "snapshot_page.served_headers" => {
            let held = a.get("headers").pairs().into_iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
            Ok(V::Map(page::served_headers(held).into_iter().map(|(k, v)| (k.into(), v.into())).collect()))
        }
        _ => return None,
    })
}

/// `engine.http_first.cell_variants`
pub mod cell_variants {
    use crate::data::http_first_cell_variants::{BREAKPOINTS, MAX_SHEET_CHARS, WIKI_HIDDEN};
    use crate::fail::{Fail, R};
    use crate::patterns::http_first_cell_variants::{ANDS, CLASS, COMBINATOR, COMMENT, COMPARE, DISPLAY, HOLDS_1, HOLDS_2, HOLDS_3, HOLDS_4, SELECTOR, UTILITY};
    use crate::py::{chars, digit_value, lower, partition, split, strip, strip_of};
    use crate::value::V;
    use std::collections::{HashMap, HashSet};

    /// Deeper nesting of `@media` is left to Python, whose limit depends on its stack.
    const DEEPEST: usize = 100;

    #[derive(Clone, Copy)]
    pub struct Rule {
        important: bool,
        order: usize,
        hidden: bool,
    }
    /// The dict of class rules, in the order the names came, and the classes some compound rule may show.
    #[derive(Default)]
    pub struct Table {
        held: Vec<(String, Rule)>,
        at: HashMap<String, usize>,
        showable: HashSet<String>,
        order: usize,
    }
    /// `float(text)` of digits and a dot, in any script.
    pub fn number(text: &str) -> f64 {
        let plain: String = text.chars().map(|c| digit_value(c).and_then(|d| char::from_digit(d, 10)).unwrap_or(c)).collect();
        plain.parse().unwrap_or(f64::NAN)
    }
    fn holds(prelude: &str, width: f64) -> Option<bool> {
        let condition = strip(prelude);
        if HOLDS_1.is(condition) {
            return None;
        }
        let at = condition.find('(').unwrap_or(condition.len());
        let (head, body) = (strip(&condition[..at]), &condition[at..]);
        let name = HOLDS_2.put(head, "");
        if !name.is_empty() && HOLDS_4.whole(&name).is_none() {
            return None;
        }
        if strip(body).is_empty() && HOLDS_3.whole(head).is_some() {
            return Some(true);
        }
        let comparisons = COMPARE.each(body);
        let without = COMPARE.put(body, "");
        if comparisons.is_empty() || !strip_of(&ANDS.put(&without, " "), "() \t\n").is_empty() {
            return None;
        }
        let mut result = true;
        for found in comparisons {
            let limit = number(found.at(3));
            let ok = match found.at(2) {
                ":" if lower(found.at(1)) == "min-" => width >= limit,
                ":" | "<=" => width <= limit,
                ">=" => width >= limit,
                "<" => width < limit,
                _ => width > limit,
            };
            result = result && ok;
        }
        Some(result)
    }
    fn block_end(text: &str, start: usize) -> usize {
        let mut depth = 0i64;
        for (index, c) in text.as_bytes().iter().enumerate().skip(start) {
            match c {
                b'{' => depth += 1,
                b'}' => {
                    depth -= 1;
                    if depth == 0 {
                        return index;
                    }
                }
                _ => {}
            }
        }
        text.len()
    }
    fn subject_classes(selector: &str) -> Vec<&str> {
        let last = COMBINATOR.split(strip(selector)).pop().flatten().unwrap_or("");
        CLASS.each(last).iter().map(|m| m.at(1)).collect()
    }
    /// The rules go straight into the table instead of being yielded.
    fn rules(text: &str, width: f64, table: &mut Table, depth: usize) -> R<()> {
        if depth > DEEPEST {
            return Err(Fail::Python("style rules nested too deep"));
        }
        let mut position = 0;
        while position < text.len() {
            let Some(brace) = text[position..].find('{').map(|i| position + i) else { break };
            let prelude = strip(&text[position..brace]);
            let end = block_end(text, brace);
            let body = &text[brace + 1..end];
            position = end + 1;
            if let Some(at_rule) = prelude.strip_prefix('@') {
                let (name, _, condition) = partition(at_rule, " ");
                let name = lower(name);
                if (name == "media" || name == "container") && holds(condition, width) == Some(true) {
                    rules(body, width, table, depth + 1)?;
                }
                continue;
            }
            let found = DISPLAY.each(body);
            let Some(last) = found.last() else { continue };
            let important = !last.at(2).is_empty();
            let rule_hidden = lower(last.at(1)) == "none";
            for selector in prelude.split(',') {
                if let Some(single) = SELECTOR.whole(strip(selector)) {
                    table.order += 1;
                    let rule = Rule { important, order: table.order, hidden: rule_hidden };
                    table.set(single.at(1), rule);
                } else if !rule_hidden {
                    for name in subject_classes(selector) {
                        table.showable.insert(name.into());
                    }
                }
            }
        }
        Ok(())
    }
    fn utility_hidden(classes: &[&str], width: f64) -> Option<bool> {
        let mut best: Option<(i64, bool)> = None;
        for token in classes {
            let Some(found) = UTILITY.starts(token) else { continue };
            let floor = BREAKPOINTS.iter().find(|b| b.0 == found.at(1)).map_or(0, |b| b.1);
            if floor as f64 <= width && best.is_none_or(|b| floor >= b.0) {
                best = Some((floor, found.at(2) == "none"));
            }
        }
        best.map(|b| b.1)
    }
    impl Table {
        fn set(&mut self, name: &str, rule: Rule) {
            match self.at.get(name) {
                Some(&i) => {
                    let old = self.held[i].1;
                    if (rule.important, rule.order) >= (old.important, old.order) {
                        self.held[i].1 = rule;
                    }
                }
                None => {
                    self.at.insert(name.into(), self.held.len());
                    self.held.push((name.into(), rule));
                }
            }
        }
        fn read(&mut self, sheets: &[&str], width: f64) -> R<()> {
            let mut budget = MAX_SHEET_CHARS;
            for sheet in sheets {
                budget -= chars(sheet) as i64;
                if budget < 0 {
                    break;
                }
                rules(&COMMENT.put(sheet, ""), width, self, 0)?;
            }
            Ok(())
        }
    }
    /// `CellStyles`; the table is made when first asked for.
    pub struct CellStyles<'a> {
        pub width: f64,
        pub sheets: Vec<&'a str>,
        table: Option<Table>,
    }
    impl<'a> CellStyles<'a> {
        pub fn new(width: f64, sheets: Vec<&'a str>) -> Self {
            CellStyles { width, sheets, table: None }
        }
        fn table(&mut self) -> R<&Table> {
            if self.table.is_none() {
                let mut made = Table::default();
                made.read(&self.sheets, self.width)?;
                self.table = Some(made);
            }
            Ok(self.table.as_ref().expect("just made"))
        }
        pub fn hidden(&mut self, class_attr: &str) -> R<bool> {
            let classes: Vec<&str> = split(class_attr).collect();
            if classes.is_empty() {
                return Ok(false);
            }
            if classes.iter().any(|c| WIKI_HIDDEN.contains(c)) {
                return Ok(true);
            }
            if let Some(utility) = utility_hidden(&classes, self.width) {
                return Ok(utility);
            }
            let table = self.table()?;
            let winner = classes
                .iter()
                .filter_map(|name| table.at.get(*name).map(|&i| (table.held[i].1, *name)))
                .max_by_key(|(rule, _)| (rule.important, rule.order));
            Ok(winner.is_some_and(|(rule, name)| rule.hidden && !table.showable.contains(name)))
        }
    }

    fn width(v: &V) -> f64 {
        match v {
            V::Float(x) => *x,
            other => other.int() as f64,
        }
    }
    fn given(held: &V) -> CellStyles<'_> {
        CellStyles::new(width(held.get("width")), held.get("sheets").strs())
    }
    /// Always read from the sheets: the recorded object already holds the table Python made.
    pub fn bench_table(held: &V) -> V {
        let mut styles = given(held);
        match styles.table() {
            Ok(table) => V::Map(
                table
                    .held
                    .iter()
                    .map(|(name, r)| (name.clone().into(), V::rec("_Rule", vec![("important", r.important.into()), ("order", r.order.into()), ("hidden", r.hidden.into())])))
                    .collect(),
            ),
            Err(why) => V::Raise(format!("{why:?}")),
        }
    }
    /// A table the object already had is used as it is, as in Python.
    pub fn bench_hidden(held: &V, class_attr: &str) -> R<V> {
        let mut styles = given(held);
        if let V::Map(classes) = held.get("_classes") {
            let mut table = Table::default();
            for (name, r) in classes {
                let rule = Rule { important: r.get("important").bool(), order: r.get("order").int() as usize, hidden: r.get("hidden").bool() };
                table.set(name.str(), rule);
            }
            let (V::Set(showable) | V::List(showable)) = held.get("_showable") else { panic!("_showable") };
            table.showable = showable.iter().map(|s| s.str().to_string()).collect();
            styles.table = Some(table);
        }
        styles.hidden(class_attr).map(V::from)
    }
}

/// `engine.http_first.extract`: `_build`, from lxml's tree written as XML.
pub mod extract {
    use super::cell_variants::{CellStyles, number};
    use crate::data::http_first_extract::{IMAGE, MAX_ELEMENTS, NOT_RENDERED, VIEWPORT};
    use crate::data::http_first_cell_variants::MAX_SHEET_CHARS;
    use crate::fail::{Fail, R};
    use crate::patterns::http_first_extract::{NUMBER_1, STYLE};
    use crate::py::{chars, lower, split, strip};
    use crate::tree::{Id, Kind, More, Rect, Tree};
    use std::borrow::Cow;

    const BOX: Rect = Rect { x: 0.0, y: 200.0, w: VIEWPORT[0] as f64, h: 400.0 };

    enum Event<'a> {
        Open(&'a str),
        Attr(&'a str, Cow<'a, str>),
        Text(Cow<'a, str>),
        Close,
    }
    fn broken() -> Fail {
        Fail::Python("unreadable XML")
    }
    fn unescape(raw: &str) -> R<Cow<'_, str>> {
        if !raw.contains('&') {
            return Ok(Cow::Borrowed(raw));
        }
        let (mut out, mut rest) = (String::with_capacity(raw.len()), raw);
        while let Some(i) = rest.find('&') {
            out.push_str(&rest[..i]);
            let end = i + rest[i..].find(';').ok_or_else(broken)?;
            out.push(match &rest[i + 1..end] {
                "amp" => '&',
                "lt" => '<',
                "gt" => '>',
                "quot" => '"',
                "apos" => '\'',
                r => {
                    let r = r.strip_prefix('#').ok_or_else(broken)?;
                    let code = r.strip_prefix('x').map_or_else(|| r.parse(), |h| u32::from_str_radix(h, 16));
                    // A real U+FFFD comes as itself; as a number it stands for a control character
                    // the page holds and XML cannot write.
                    if code == Ok(0xfffd) {
                        return Err(Fail::Python("a control character"));
                    }
                    code.ok().and_then(char::from_u32).ok_or_else(broken)?
                }
            });
            rest = &rest[end + 1..];
        }
        out.push_str(rest);
        Ok(Cow::Owned(out))
    }
    /// Cut `lxml.etree.tostring(document)` up: it is well formed, so nothing is checked beyond need.
    fn events(xml: &str) -> R<Vec<Event<'_>>> {
        let mut out = Vec::with_capacity(xml.len() / 16);
        let (mut rest, mut depth) = (xml, 0usize);
        loop {
            let i = rest.find('<').ok_or_else(broken)?;
            if i > 0 {
                out.push(Event::Text(unescape(&rest[..i])?));
            }
            rest = &rest[i + 1..];
            if rest.starts_with(['!', '?']) {
                return Err(Fail::Python("a comment, instruction or CDATA in the tree"));
            }
            let close = if rest.starts_with('/') {
                rest = &rest[rest.find('>').ok_or_else(broken)? + 1..];
                true
            } else {
                let mut end = rest.find([' ', '>', '/']).ok_or_else(broken)?;
                // A name may hold a slash that is not the end of an empty element.
                if rest[end..].starts_with('/') && !rest[end..].starts_with("/>") {
                    end += rest[end..].find([' ', '>']).ok_or_else(broken)?;
                    if rest[..end].ends_with('/') {
                        end -= 1;
                    }
                }
                out.push(Event::Open(&rest[..end]));
                depth += 1;
                rest = &rest[end..];
                while let Some(r) = rest.strip_prefix(' ') {
                    // `<br />`: the XML writer uses XHTML rules for a page with such a DOCTYPE, and
                    // adds a meta and ids that lxml's tree does not hold.
                    if r.starts_with("/>") {
                        return Err(Fail::Python("an XHTML page"));
                    }
                    let eq = r.find("=\"").ok_or_else(broken)?;
                    let value = &r[eq + 2..];
                    let stop = value.find('"').ok_or_else(broken)?;
                    out.push(Event::Attr(&r[..eq], unescape(&value[..stop])?));
                    rest = &value[stop + 1..];
                }
                let empty = rest.starts_with('/');
                rest = rest.strip_prefix('/').unwrap_or(rest).strip_prefix('>').ok_or_else(broken)?;
                empty
            };
            if close {
                out.push(Event::Close);
                depth = depth.checked_sub(1).ok_or_else(broken)?;
                if depth == 0 {
                    return Ok(out);
                }
            }
        }
    }
    fn styles<'a>(tag: &str, attrs: &[(&'a str, &str)]) -> Vec<(Cow<'static, str>, String)> {
        const READ: [&str; 5] = ["display", "visibility", "opacity", "position", "content-visibility"];
        let get = |name: &str| attrs.iter().find(|a| a.0 == name).map(|a| a.1);
        let mut out: Vec<(Cow<'static, str>, String)> = vec![];
        let put = |out: &mut Vec<(Cow<'static, str>, String)>, key: &'static str, value: String| match out.iter_mut().find(|a| a.0 == key) {
            Some(a) => a.1 = value,
            None => out.push((key.into(), value)),
        };
        if let Some(inline) = get("style").filter(|s| !s.is_empty()) {
            for found in STYLE.each(inline) {
                let name = lower(found.at(1));
                if let Some(&key) = READ.iter().find(|r| **r == name) {
                    let value = lower(strip(found.at(2))).into_owned();
                    put(&mut out, key, strip(value.strip_suffix("!important").unwrap_or(&value)).to_string());
                }
            }
        }
        if get("hidden").is_some_and(|v| lower(v) != "until-found")
            || (tag == "dialog" && get("open").is_none())
            || (tag == "input" && lower(get("type").unwrap_or("")) == "hidden")
        {
            put(&mut out, "display", "none".into());
        }
        out
    }
    fn measure(value: Option<&str>) -> Option<f64> {
        NUMBER_1.starts(value.unwrap_or("")).map(|m| number(m.at(1)))
    }
    fn element_box(tag: &str, attrs: &[(&str, &str)]) -> Rect {
        if tag != "img" && tag != "svg" {
            return BOX;
        }
        let get = |name: &str| attrs.iter().find(|a| a.0 == name).map(|a| a.1);
        let (mut width, mut height) = (measure(get("width")), measure(get("height")));
        if (width.is_none() || height.is_none()) && tag == "svg" {
            let view = get("viewbox").filter(|v| !v.is_empty()).or_else(|| get("viewBox")).unwrap_or("").replace(',', " ");
            let parts: Vec<&str> = split(&view).collect();
            if parts.len() == 4 && let (Some(w), Some(h)) = (measure(Some(parts[2])), measure(Some(parts[3]))) {
                (width, height) = (Some(w), Some(h));
            }
        }
        let (w, h) = match (width, height) {
            (Some(w), Some(h)) => (w, h),
            _ => (IMAGE[0], IMAGE[1]),
        };
        Rect { x: BOX.x, y: BOX.y, w, h }
    }
    struct Open<'e> {
        element: &'e str,
        tag: String,
        attrs: Vec<(&'e str, &'e str)>,
        styles: Vec<(Cow<'static, str>, String)>,
        shown: bool,
        children: Vec<Id>,
    }
    fn open<'e>(element: &'e str, attrs: Vec<(&'e str, &'e str)>, rendered: bool, sheet: &mut CellStyles) -> R<Open<'e>> {
        let name = element.rsplit('}').next().unwrap_or(element);
        let mut tag = lower(name).into_owned();
        if tag.is_empty() {
            tag = "html".into();
        }
        let mut styles = styles(element, &attrs);
        if !styles.iter().any(|s| s.0 == "display")
            && let Some(names) = attrs.iter().find(|a| a.0 == "class").map(|a| a.1).filter(|v| !v.is_empty())
            && sheet.hidden(names)?
        {
            styles.push(("display".into(), "none".into()));
        }
        let shown = rendered && !NOT_RENDERED.names.contains(&tag.as_str()) && !styles.iter().any(|s| s.0 == "display" && s.1 == "none");
        Ok(Open { element, tag, attrs, styles, shown, children: vec![] })
    }
    impl Open<'_> {
        fn node(self, tree: &mut Tree) -> Id {
            let rect = self.shown.then(|| element_box(self.element, &self.attrs));
            tree.load(Kind::Dom, &self.tag, "", &self.attrs, &self.styles.iter().map(|s| (s.0.as_ref(), s.1.as_str())).collect::<Vec<_>>(), &self.children, rect, false, false, More::default())
        }
    }
    /// The text of each `<style>`, in document order, with all the text below it.
    fn inline_sheets(events: &[Event]) -> Vec<String> {
        let (mut sheets, mut open): (Vec<String>, Vec<Option<usize>>) = (vec![], vec![]);
        for event in events {
            match event {
                Event::Open(name) => open.push((*name == "style").then(|| {
                    sheets.push(String::new());
                    sheets.len() - 1
                })),
                Event::Text(text) => {
                    for &at in open.iter().flatten() {
                        sheets[at].push_str(text);
                    }
                }
                Event::Close => drop(open.pop()),
                Event::Attr(..) => {}
            }
        }
        sheets
    }
    /// `_fitting`
    fn fitting<'a>(texts: &[&'a str], mut room: i64) -> Vec<&'a str> {
        let mut kept = vec![];
        for text in texts {
            room -= chars(text) as i64;
            if room < 0 {
                break;
            }
            kept.push(*text);
        }
        kept
    }
    /// `_build`; more than `MAX_ELEMENTS` is left to Python, which raises `TooLarge`.
    pub fn build(tree: &mut Tree, xml: &[u8], linked: &[&str]) -> R<Id> {
        let xml = std::str::from_utf8(xml).map_err(|_| Fail::Python("XML that is not UTF-8"))?;
        let events = events(xml)?;
        if events.iter().filter(|e| matches!(e, Event::Open(_))).count() as i64 > MAX_ELEMENTS {
            return Err(Fail::Python("more than 80,000 elements"));
        }
        let inline = inline_sheets(&events);
        let room = MAX_SHEET_CHARS - inline.iter().map(|s| chars(s) as i64).sum::<i64>();
        let mut sheets = fitting(linked, room);
        sheets.extend(inline.iter().map(String::as_str));
        let mut sheet = CellStyles::new(VIEWPORT[0] as f64, sheets);
        let mut stack: Vec<Open> = vec![];
        let mut at = 0;
        while at < events.len() {
            let event = &events[at];
            at += 1;
            match event {
                Event::Open(name) => {
                    let mut attrs: Vec<(&str, &str)> = vec![];
                    while let Some(Event::Attr(key, value)) = events.get(at) {
                        attrs.push((key, value));
                        at += 1;
                    }
                    let rendered = stack.last().is_none_or(|top| top.shown);
                    stack.push(open(name, attrs, rendered, &mut sheet)?);
                }
                Event::Text(text) => {
                    let top = stack.last_mut().ok_or_else(broken)?;
                    let node = tree.text_node(Kind::Dom, text, top.shown.then_some(BOX));
                    top.children.push(node);
                }
                Event::Close => {
                    let node = stack.pop().ok_or_else(broken)?.node(tree);
                    match stack.last_mut() {
                        Some(up) => up.children.push(node),
                        None => return Ok(node),
                    }
                }
                Event::Attr(..) => return Err(broken()),
            }
        }
        Err(broken())
    }
}

/// `engine.snapshot.articles`
pub mod articles {
    use crate::fail::{Fail, R};
    use crate::names::{heading, t};
    use crate::py::strip;
    use crate::tree::{Change, Id, Tree};
    use std::collections::HashMap;

    fn placeholder(tree: &Tree, root: Id) -> bool {
        let mut pending = vec![root];
        while let Some(n) = pending.pop() {
            if heading(tree.tag(n)) || tree.name(n) == "#comment" {
                continue;
            }
            if !strip(tree.text(n)).is_empty() {
                return false;
            }
            pending.extend(tree.kids(n));
        }
        true
    }
    fn restore(tree: &mut Tree, root: Id, articles: &HashMap<String, Id>) -> Id {
        if articles.is_empty() || tree.frame_url(root).is_some_and(|u| !u.is_empty()) {
            return root;
        }
        if tree.tag(root) != t::ARTICLE
            && let Some(&observed) = articles.get(tree.at(root, "id"))
            && placeholder(tree, root)
        {
            return observed;
        }
        let kids = tree.kids(root).to_vec();
        let made = kids.into_iter().map(|k| restore(tree, k, articles)).collect();
        tree.replace(root, Change { kids: Some(made), ..Change::default() })
    }
    pub fn restore_articles(tree: &mut Tree, root: Id, document: Option<i64>, articles: &[Id]) -> R<Id> {
        if document != tree.backend(root) {
            return Ok(root);
        }
        let mut held = HashMap::new();
        for &node in articles {
            let id = tree.attr(node, "id").ok_or(Fail::Python("an observed article without an id"))?;
            held.insert(id.to_string(), node);
        }
        Ok(restore(tree, root, &held))
    }
}

/// `engine.snapshot.deferred`
pub mod deferred {
    use crate::tree::{Change, Id, Tree, set};
    use crate::value::V;
    use std::collections::HashMap;

    pub type Values = HashMap<i64, Vec<(String, String)>>;

    pub fn values(held: &V) -> Values {
        let V::Map(held) = held else { panic!("values") };
        held.iter().map(|(k, v)| (k.int(), v.pairs().into_iter().map(|(a, b)| (a.to_string(), b.to_string())).collect())).collect()
    }
    pub fn roots(tree: &Tree, root: Id) -> Vec<i64> {
        let (mut identifiers, mut pending) = (vec![], vec![root]);
        while let Some(n) = pending.pop() {
            match tree.backend(n) {
                Some(id) if tree.style(n, "content-visibility") == Some("auto") => identifiers.push(id),
                _ => pending.extend(tree.kids(n)),
            }
        }
        identifiers
    }
    pub fn mark_hidden(tree: &mut Tree, root: Id, values: &Values) -> Id {
        if values.is_empty() {
            return root;
        }
        let mut styles: Vec<(String, String)> = tree.styles(root).map(|(k, v)| (k.to_string(), v.to_string())).collect();
        for (k, v) in values.get(&tree.backend(root).filter(|b| *b != 0).unwrap_or(-1)).into_iter().flatten() {
            set(&mut styles, k, v);
        }
        let kids = tree.kids(root).to_vec();
        let made = kids.into_iter().map(|k| mark_hidden(tree, k, values)).collect();
        tree.replace(root, Change { styles: Some(styles), kids: Some(made), ..Change::default() })
    }
}

/// `engine.snapshot.frames`
pub mod frames {
    use crate::joint::snapshot_dom::flatten_dom;
    use crate::names::t;
    use crate::tree::{Change, Id, Rect, Tree};
    use std::collections::HashMap;

    fn shift(tree: &mut Tree, root: Id, x: f64, y: f64) -> Id {
        let rect = tree.rect(root).map(|r| Rect { x: r.x + x, y: r.y + y, ..r });
        let kids = tree.kids(root).to_vec();
        let made = kids.into_iter().map(|k| shift(tree, k, x, y)).collect();
        tree.replace(root, Change { rect: Some(rect), kids: Some(made), ..Change::default() })
    }
    fn attach_nodes(tree: &mut Tree, node: Id, frames: &HashMap<i64, Id>) -> Id {
        let kids = tree.kids(node).to_vec();
        let mut children: Vec<Id> = kids.into_iter().map(|k| attach_nodes(tree, k, frames)).collect();
        if let Some(&child) = tree.backend(node).and_then(|b| frames.get(&b))
            && (tree.tag(node) == t::IFRAME || tree.name(node) == "frame")
        {
            children.push(match tree.rect(node) {
                Some(r) => shift(tree, child, r.x, r.y),
                None => child,
            });
        }
        tree.with_kids(node, &children)
    }
    pub fn attach(tree: &mut Tree, root: Id, frames: &HashMap<i64, Id>) -> Id {
        let made = attach_nodes(tree, root, frames);
        flatten_dom(tree, made)
    }
}

/// `engine.snapshot.page`
pub mod page {
    use crate::data::snapshot_page::{CHECKABLE, STYLES};
    use crate::fail::{Fail, R};
    use crate::joint::json::{J, loads};
    use crate::joint::snapshot_dom::flatten_dom;
    use crate::joint::snapshot_selection_values::{input_kind, input_value};
    use crate::page::Page;
    use crate::py::{chars, lower};
    use crate::tree::{Change, Id, Kind, More, Rect, Tree};
    use crate::value::V;
    use std::collections::{HashMap, HashSet};

    fn shape() -> Fail {
        Fail::Python("a snapshot of an unexpected shape")
    }
    fn invalid() -> Fail {
        Fail::Python("a snapshot Python refuses")
    }
    fn int(v: &J) -> R<i64> {
        if let J::Int(n) = v { Ok(*n) } else { Err(shape()) }
    }
    fn float(v: &J) -> R<f64> {
        match v {
            J::Float(x) => Ok(*x),
            J::Int(n) => Ok(*n as f64),
            _ => Err(shape()),
        }
    }
    fn field<'a>(v: &'a J, name: &str) -> R<&'a J> {
        v.get(name).ok_or_else(shape)
    }
    fn list(v: &J) -> R<&[J]> {
        v.list().ok_or_else(shape)
    }
    fn ints(v: &J) -> R<Vec<i64>> {
        list(v)?.iter().map(int).collect()
    }
    fn rows(v: &J) -> R<Vec<Vec<i64>>> {
        list(v)?.iter().map(ints).collect()
    }
    #[derive(Default)]
    struct Rare {
        index: Vec<i64>,
        value: Vec<i64>,
        /// `name in model.model_fields_set`
        sent: bool,
    }
    impl Rare {
        fn read(nodes: &J, name: &str) -> R<Rare> {
            let Some(held) = nodes.get(name) else { return Ok(Rare::default()) };
            if !held.is_map() {
                return Err(shape());
            }
            let column = |k: &str| held.get(k).map_or(Ok(vec![]), ints);
            Ok(Rare { index: column("index")?, value: column("value")?, sent: true })
        }
        fn values(&self) -> R<HashMap<i64, i64>> {
            if self.index.len() != self.value.len() {
                return Err(invalid());
            }
            Ok(self.index.iter().copied().zip(self.value.iter().copied()).collect())
        }
    }
    struct Document {
        url: i64,
        title: i64,
        parents: Vec<i64>,
        types: Vec<i64>,
        names: Vec<i64>,
        values: Vec<i64>,
        attributes: Vec<Vec<i64>>,
        backend: Vec<i64>,
        shadow: Rare,
        content: Rare,
        checked: Rare,
        input: Rare,
        selected: Rare,
        text: Rare,
        layout_nodes: Vec<i64>,
        layout_styles: Vec<Vec<i64>>,
        bounds: Vec<Rect>,
        width: f64,
        height: f64,
    }
    fn document(v: &J) -> R<Document> {
        let (nodes, layout) = (field(v, "nodes")?, field(v, "layout")?);
        let column = |name: &str| ints(field(nodes, name)?);
        let bounds = list(field(layout, "bounds")?)?.iter().map(|b| match list(b)? {
            [x, y, w, h] => Ok(Rect { x: float(x)?, y: float(y)?, w: float(w)?, h: float(h)? }),
            _ => Err(shape()),
        });
        Ok(Document {
            url: int(field(v, "documentURL")?)?,
            title: int(field(v, "title")?)?,
            parents: column("parentIndex")?,
            types: column("nodeType")?,
            names: column("nodeName")?,
            values: column("nodeValue")?,
            attributes: rows(field(nodes, "attributes")?)?,
            backend: nodes.get("backendNodeId").map_or(Ok(vec![]), ints)?,
            shadow: Rare::read(nodes, "shadowRootType")?,
            content: Rare::read(nodes, "contentDocumentIndex")?,
            checked: Rare::read(nodes, "inputChecked")?,
            input: Rare::read(nodes, "inputValue")?,
            selected: Rare::read(nodes, "optionSelected")?,
            text: Rare::read(nodes, "textValue")?,
            layout_nodes: ints(field(layout, "nodeIndex")?)?,
            layout_styles: rows(field(layout, "styles")?)?,
            bounds: bounds.collect::<R<_>>()?,
            width: v.get("contentWidth").map_or(Ok(0.0), float)?,
            height: v.get("contentHeight").map_or(Ok(0.0), float)?,
        })
    }
    struct Raw<'a> {
        strings: Vec<&'a str>,
        documents: Vec<Document>,
    }
    impl<'a> Raw<'a> {
        fn string(&self, index: i64) -> R<&'a str> {
            if index == -1 {
                return Ok("");
            }
            usize::try_from(index).ok().and_then(|i| self.strings.get(i).copied()).ok_or_else(invalid)
        }
    }
    fn model(v: &J) -> R<Raw<'_>> {
        let strings = list(field(v, "strings")?)?.iter().map(|s| s.str().ok_or_else(shape)).collect::<R<_>>()?;
        let documents: Vec<Document> = list(field(v, "documents")?)?.iter().map(document).collect::<R<_>>()?;
        if documents.is_empty() {
            return Err(invalid());
        }
        Ok(Raw { strings, documents })
    }
    /// `name` in the attribute pairs, set as a dict sets it.
    fn put<'a>(held: &mut Vec<(&'a str, &'a str)>, name: &'a str, value: &'a str) {
        match held.iter_mut().find(|a| a.0 == name) {
            Some(a) => a.1 = value,
            None => held.push((name, value)),
        }
    }
    fn get<'a>(held: &[(&str, &'a str)], name: &str) -> Option<&'a str> {
        held.iter().find(|a| a.0 == name).map(|a| a.1)
    }
    fn control_value(raw: &Raw, index: i64, tag: &str, attributes: &[(&str, &str)], has_box: bool, values: &HashMap<i64, i64>, text_values: &HashMap<i64, i64>) -> R<Option<String>> {
        if tag == "input" && has_box && let Some(&held) = values.get(&index) {
            let kind = input_kind(|name| get(attributes, name));
            if !kind.is_empty() {
                return Ok(Some(input_value(raw.string(held)?, &kind)));
            }
        }
        if tag == "textarea" && let Some(&held) = text_values.get(&index) {
            let text = raw.string(held)?;
            return Ok((chars(text) <= 200_000).then(|| text.to_string()));
        }
        Ok(None)
    }
    fn decode_nodes(tree: &mut Tree, raw: &Raw, index: usize, decoded: &HashMap<i64, Id>, read_controls: bool) -> R<Id> {
        let doc = &raw.documents[index];
        let count = doc.names.len();
        if [doc.parents.len(), doc.types.len(), doc.values.len(), doc.attributes.len()].iter().any(|n| *n != count) || count == 0 {
            return Err(invalid());
        }
        if doc.layout_nodes.len() != doc.bounds.len() || doc.layout_nodes.len() != doc.layout_styles.len() {
            return Err(invalid());
        }
        // Which layout row each node has; the last one wins, as in a dict.
        let mut row: Vec<Option<u32>> = vec![None; count];
        for (at, &node) in doc.layout_nodes.iter().enumerate() {
            if let Some(slot) = usize::try_from(node).ok().and_then(|n| row.get_mut(n)) {
                *slot = Some(at as u32);
            }
        }
        let frames = doc.content.values()?;
        let checked: HashSet<i64> = doc.checked.index.iter().copied().collect();
        let (values, text_values) = if read_controls { (doc.input.values()?, doc.text.values()?) } else { Default::default() };
        let selected: HashSet<i64> = doc.selected.index.iter().copied().collect();
        let shadows: HashSet<i64> = doc.shadow.index.iter().copied().collect();
        // Children of each node, in order, as one list cut into ranges.
        let mut start = vec![0usize; count + 1];
        for (child, &parent) in doc.parents.iter().enumerate().skip(1) {
            if !(0..child as i64).contains(&parent) {
                return Err(invalid());
            }
            start[parent as usize + 1] += 1;
        }
        for i in 1..=count {
            start[i] += start[i - 1];
        }
        let (mut next, mut child_indices) = (start.clone(), vec![0usize; count - 1]);
        for (child, &parent) in doc.parents.iter().enumerate().skip(1) {
            child_indices[next[parent as usize]] = child;
            next[parent as usize] += 1;
        }
        let mut built = vec![Id(0); count];
        let (mut attributes, mut styles, mut children) = (vec![], vec![], vec![]);
        for i in (0..count).rev() {
            let at = i as i64;
            let attrs = &doc.attributes[i];
            if attrs.len() % 2 != 0 {
                return Err(invalid());
            }
            attributes.clear();
            for pair in attrs.chunks_exact(2) {
                put(&mut attributes, raw.string(pair[0])?, raw.string(pair[1])?);
            }
            let tag = lower(raw.string(doc.names[i])?);
            if checked.contains(&at) {
                put(&mut attributes, "checked", "");
            } else if doc.checked.sent && tag == "input" && CHECKABLE.contains(&lower(get(&attributes, "type").unwrap_or("")).as_ref()) {
                attributes.retain(|a| a.0 != "checked");
            }
            if doc.selected.sent && tag == "option" {
                if selected.contains(&at) {
                    put(&mut attributes, "selected", "");
                } else {
                    attributes.retain(|a| a.0 != "selected");
                }
            }
            let input = if read_controls { control_value(raw, at, &tag, &attributes, row[i].is_some(), &values, &text_values)? } else { None };
            children.clear();
            children.extend(child_indices[start[i]..start[i + 1]].iter().map(|&c| built[c]));
            if let Some(&frame) = frames.get(&at) {
                children.push(*decoded.get(&frame).ok_or_else(invalid)?);
            }
            styles.clear();
            if let Some(r) = row[i] {
                for (n, &s) in doc.layout_styles[r as usize].iter().enumerate() {
                    let value = raw.string(s)?;
                    if let Some(name) = STYLES.get(n) {
                        styles.push((*name, value));
                    }
                }
            }
            let more = More {
                frame_url: if index != 0 && i == 0 { Some(raw.string(doc.url)?.to_string()) } else { None },
                backend: if doc.backend.is_empty() { None } else { Some(*doc.backend.get(i).ok_or_else(invalid)?) },
                input,
            };
            let rect = row[i].map(|r| doc.bounds[r as usize]);
            let text = raw.string(doc.values[i])?;
            built[i] = tree.load(Kind::Dom, &tag, text, &attributes, &styles, &children, rect, shadows.contains(&at), false, more);
        }
        Ok(built[0])
    }
    fn decode_document(tree: &mut Tree, raw: &Raw, index: usize, read_controls: bool) -> R<Id> {
        let mut built: HashMap<i64, Id> = HashMap::new();
        let mut active: HashSet<i64> = HashSet::new();
        let mut pending = vec![(index as i64, false)];
        while let Some((current, visited)) = pending.pop() {
            if visited {
                let made = decode_nodes(tree, raw, current as usize, &built, read_controls && current == 0)?;
                built.insert(current, flatten_dom(tree, made));
                active.remove(&current);
                continue;
            }
            if active.contains(&current) || !(0..raw.documents.len() as i64).contains(&current) {
                return Err(invalid());
            }
            if built.contains_key(&current) {
                continue;
            }
            active.insert(current);
            pending.push((current, true));
            pending.extend(raw.documents[current as usize].content.value.iter().map(|&child| (child, false)));
        }
        built.get(&(index as i64)).copied().ok_or_else(invalid)
    }
    /// What `decode_snapshot` is told beside the capture.
    pub struct Response<'a> {
        pub url: &'a str,
        pub final_url: Option<&'a str>,
        pub http_status: Option<i64>,
        pub headers: Vec<(String, String)>,
        pub viewport: (i64, i64),
        /// ISO text of the time of the capture; Python takes the clock when the snapshot is made.
        pub captured_at: String,
    }
    /// Header names in lower case, cookies and credentials left out (also what `PageSnapshot` does to its headers).
    pub fn served_headers(headers: Vec<(String, String)>) -> Vec<(String, String)> {
        let mut out = vec![];
        for (k, v) in headers {
            let k = lower(&k).into_owned();
            if !matches!(k.as_str(), "set-cookie" | "cookie" | "authorization") {
                crate::tree::set(&mut out, &k, &v);
            }
        }
        out
    }
    /// `int(x)` of a float.
    fn whole(x: f64) -> R<i64> {
        if x.abs() < 9e18 { Ok(x as i64) } else { Err(invalid()) }
    }
    /// `raw` is Chrome's reply as JSON bytes.
    pub fn decode_snapshot(tree: &mut Tree, raw: &[u8], response: Response, read_controls: bool) -> R<Page> {
        let text = std::str::from_utf8(raw).map_err(|_| Fail::Python("a snapshot that is not UTF-8"))?;
        let json = loads(text)?.ok_or_else(shape)?;
        let data = model(&json)?;
        let root = decode_document(tree, &data, 0, read_controls)?;
        let doc = &data.documents[0];
        // `PageSnapshot` refuses a tree deeper than 128.
        let mut level = vec![root];
        for _ in 0..129 {
            level = level.iter().flat_map(|n| tree.kids(*n)).copied().collect();
        }
        if !level.is_empty() {
            return Err(invalid());
        }
        Ok(Page {
            url: response.url.into(),
            final_url: response.final_url.filter(|u| !u.is_empty()).unwrap_or(response.url).into(),
            root,
            status: response.http_status,
            headers: served_headers(response.headers),
            title: data.string(doc.title)?.into(),
            viewport: response.viewport,
            scroll: (whole(doc.width)?, whole(doc.height)?),
            captured_at: response.captured_at,
            diagrams: vec![],
            number_warnings: vec![],
        })
    }
    pub fn bench_decode(tree: &mut Tree, raw: &[u8], a: &V) -> R<V> {
        let headers = a.get("headers");
        let headers = if headers.is_none() { vec![] } else { headers.pairs().into_iter().map(|(k, v)| (k.to_string(), v.to_string())).collect() };
        let status = a.get("http_status");
        let viewport = a.get("viewport").list();
        let response = Response {
            url: a.get("url").str(),
            final_url: a.get("final_url").opt_str(),
            http_status: (!status.is_none()).then(|| status.int()),
            headers,
            viewport: (viewport[0].int(), viewport[1].int()),
            captured_at: String::new(),
        };
        decode_snapshot(tree, raw, response, a.get("read_controls").bool()).map(V::from)
    }

    /// What `_mark_visible` is told: the seen nodes and the counter readings.
    pub struct Seen {
        pub identifiers: HashSet<i64>,
        pub readings: HashMap<i64, String>,
    }
    pub fn mark_visible(tree: &mut Tree, root: Id, seen: &Seen, observed_parent: bool) -> Id {
        let backend = tree.backend(root);
        let observed = backend.is_some_and(|b| seen.identifiers.contains(&b)) || (tree.name(root) == "#text" && observed_parent);
        if let Some(text) = backend.and_then(|b| seen.readings.get(&b)) {
            let rect = tree.rect(root);
            let number = tree.text_node(Kind::Dom, text, rect);
            return tree.replace(root, Change { seen: Some(observed), kids: Some(vec![number]), ..Change::default() });
        }
        let kids = tree.kids(root).to_vec();
        let children: Vec<Id> = kids.into_iter().map(|k| mark_visible(tree, k, seen, observed)).collect();
        if observed == tree.seen(root) {
            return tree.with_kids(root, &children);
        }
        tree.replace(root, Change { seen: Some(observed), kids: Some(children), ..Change::default() })
    }
    pub fn bench_mark_visible(tree: &mut Tree, a: &V) -> Id {
        let (V::Set(identifiers) | V::List(identifiers)) = a.get("identifiers") else { panic!("identifiers") };
        let readings = match a.get("readings") {
            V::Map(held) => held.iter().map(|(k, v)| (k.int(), v.get("text").str().to_string())).collect(),
            _ => HashMap::new(),
        };
        let seen = Seen { identifiers: identifiers.iter().map(V::int).collect(), readings };
        mark_visible(tree, a.get("root").node(), &seen, a.get("observed_parent").bool())
    }
}
