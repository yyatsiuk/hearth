//! `engine.extract.markdown`: content nodes to Markdown.
use super::entries::definition_headings::{Definitions, definition_headings};
use super::entries::list_entries::list_entries;
use super::entries::list_numbers::{is_markdown_numbering, label, ordinals};
use super::entries::table_entries::settled_table;
use super::images::image_alts::{image_links, long_descriptions, named_pictures, numbered_photos, repeated_descriptions};
use super::images::size;
use super::images::twin_links::twin_links;
use super::tables::markdown_tables::table;
use crate::data::image_alts::FIGURE_MIN;
use crate::data::markdown::{BLOCK_OPENERS, CONTAINERS, FORMATTED, HEADING_TAGS};
use crate::fail::R;
use crate::joint::code_diff::{is_code_heading, is_section_list};
use crate::joint::markdown_math::{inline_math, is_equation_table, is_math_node};
use crate::names::t;
use crate::page::Options;
use crate::parcels::code::{code_heading_text, code_inline_text, extract_code};
use crate::parcels::tex::{equation_blocks, tex};
use crate::patterns::markdown::{
    BLOCK_START, FENCE, FENCE_1, FENCE_2, HEADING_NUMBER_START, INLINE_CODE_SPAN_1, NUMBER_START, PLACEHOLDER, SPACES, SPECIAL,
    UNRENDERED, WITHOUT_TEMPLATES_1,
};
use crate::py;
use crate::tree::{Change, Id, Kind, Tree};
use crate::url::Cleaner;
use std::borrow::Cow;
use std::collections::{HashMap, HashSet};

fn tags(tree: &Tree, root: Id) -> HashSet<u16> {
    tree.walk(root).map(|n| tree.tag(n)).collect()
}

fn longest_run(value: &str) -> usize {
    if !value.contains('`') {
        return 0;
    }
    INLINE_CODE_SPAN_1.all(value).iter().map(|m| m.len()).max().unwrap_or(0)
}

fn inline_code_span(value: &str) -> String {
    let ticks = "`".repeat(longest_run(value) + 1);
    let pad = if value.starts_with('`') || value.ends_with('`') { " " } else { "" };
    format!("{ticks}{pad}{value}{pad}{ticks}")
}

fn inline_code_blocks(tree: &mut Tree, node: Id) -> R<Id> {
    if tree.tag(node) == t::PRE {
        let (text, _) = extract_code(tree, node)?;
        let joined = py::split(&text).collect::<Vec<_>>().join(" ");
        let code = tree.make::<&str, &str>(Kind::Inline, "code", &joined, &[], &[]);
        let space = |tree: &mut Tree| tree.make::<&str, &str>(Kind::Inline, "#text", " ", &[], &[]);
        let kids = [space(tree), code, space(tree)];
        return Ok(tree.element(Kind::Inline, "span", &kids));
    }
    let mut kids = vec![];
    for child in tree.kids(node).to_vec() {
        kids.push(inline_code_blocks(tree, child)?);
    }
    Ok(tree.with_kids(node, &kids))
}

pub fn fence(text: &str, language: &str) -> String {
    let ticks = "`".repeat(3.max(1 + if text.contains('`') { FENCE_2.all(text).iter().map(|m| m.len()).max().unwrap_or(0) } else { 0 }));
    let language = FENCE_1.put(language, "");
    let end = if text.ends_with('\n') { "" } else { "\n" };
    format!("{ticks}{language}\n{text}{end}{ticks}")
}

fn escape_block_starts(text: &str, heading: bool) -> Cow<'_, str> {
    // Most text is one line that begins with a letter, where neither pattern can match.
    if !text.contains('\n') {
        match text.trim_start_matches([' ', '\t']).chars().next() {
            Some(c) if BLOCK_OPENERS.contains(&&*c.encode_utf8(&mut [0; 4])) || py::digit(c) => {}
            _ => return Cow::Borrowed(text),
        }
    }
    let escape = |m: &crate::re::Match, out: &mut String| {
        out.push_str(m.at(1));
        out.push('\\');
        out.push_str(m.at(2));
    };
    let first = BLOCK_START.sub(text, escape);
    let numbered = if heading { &HEADING_NUMBER_START } else { &NUMBER_START };
    Cow::Owned(numbered.sub(&first, escape).into_owned())
}

fn escape(text: &str, heading: bool) -> String {
    let spaced = SPACES.put(text, " ");
    let marked = SPECIAL.sub(&spaced, |m, out| {
        out.push('\\');
        out.push_str(m.at(1));
    });
    escape_block_starts(&marked, heading).into_owned()
}

fn markers(tree: &Tree, node: Id, items: &[Id]) -> Vec<(String, usize)> {
    if tree.tag(node) != t::OL || items.is_empty() {
        return vec![("- ".to_string(), 2); items.len()];
    }
    let numbers = ordinals(tree, node, items);
    let kind = tree.at(node, "type");
    if is_markdown_numbering(&numbers, kind) {
        return numbers.iter().map(|n| format!("{n}. ")).map(|m| (m.clone(), m.len())).collect();
    }
    // A backslash keeps "3." from being read as a list marker, as for any text that begins so.
    numbers.iter().map(|&n| (format!("- {}\\. ", label(n, kind)), 2)).collect()
}

fn fence_step<'a>(line: &'a str, in_fence: &mut &'a str) {
    if let Some(m) = FENCE.starts(line) {
        if in_fence.is_empty() {
            *in_fence = m.at(1);
        } else if m.at(1).starts_with(*in_fence) {
            *in_fence = "";
        }
    }
}

fn shows_nothing(item: &str) -> bool {
    item.replace("[ ]", "").replace("[x]", "").chars().all(|c| matches!(c, ' ' | '-' | '\n'))
}

pub fn tidy(text: &str) -> String {
    let mut result: Vec<&str> = vec![];
    let mut in_fence = "";
    for line in py::lines(text.trim_matches('\n')) {
        fence_step(line, &mut in_fence);
        if !in_fence.is_empty() || !py::strip(line).is_empty() || result.last().is_some_and(|l| !l.is_empty()) {
            result.push(if in_fence.is_empty() { py::rstrip(line) } else { line });
        }
    }
    result.join("\n").trim_matches('\n').to_string()
}

/// Drop prose lines that are only unrendered template placeholders; code is untouched.
pub fn without_templates(text: &str) -> String {
    let mut kept: Vec<&str> = vec![];
    let mut in_fence = "";
    for line in text.split('\n') {
        fence_step(line, &mut in_fence);
        let template = in_fence.is_empty()
            && !line.contains('`')
            && !py::lstrip(line).starts_with('|')
            && PLACEHOLDER.is(line)
            && (UNRENDERED.starts(line).is_some() || !WITHOUT_TEMPLATES_1.is(&PLACEHOLDER.put(line, "")));
        if !template {
            kept.push(line);
        }
    }
    kept.join("\n")
}

/// `_Emitter`
pub struct Emitter {
    pub base: String,
    pub options: Options,
    pub diagrams: Vec<(String, String)>,
    pub clean: Cleaner,
    pub definitions: HashMap<Id, (i64, Vec<Id>)>,
    pub linked: HashSet<Id>,
    pub linked_figures: HashSet<Id>,
    pub repeated: HashSet<Id>,
    pub named: HashSet<Id>,
    pub long: HashSet<Id>,
}

pub fn definitions_map(held: Definitions) -> HashMap<Id, (i64, Vec<Id>)> {
    held.into_iter().collect()
}

impl Emitter {
    /// `_Emitter(ContentTree(root, base, diagrams), options)`.
    pub fn new(tree: &mut Tree, root: Id, base: &str, diagrams: Vec<(String, String)>, options: Options) -> R<Emitter> {
        let mut clean = Cleaner::default();
        let present = tags(tree, root);
        let definitions = if present.contains(&t::DL) { definitions_map(definition_headings(tree, root)?) } else { HashMap::new() };
        let pictures = if present.contains(&t::IMG) { root } else { tree.element(Kind::Block, "body", &[]) };
        let (linked, linked_figures) = image_links(tree, pictures);
        let repeated = repeated_descriptions(tree, pictures)?.difference(&linked).copied().collect();
        let mut named = named_pictures(tree, pictures);
        named.extend(numbered_photos(tree, pictures)?);
        named.extend(twin_links(tree, pictures, base, &mut |href, base| Ok(clean.clean(href, base)?.map(str::to_string)))?);
        let long = long_descriptions(tree, pictures);
        Ok(Emitter { base: base.to_string(), options, diagrams, clean, definitions, linked, linked_figures, repeated, named, long })
    }

    fn url(&mut self, value: &str) -> R<Option<String>> {
        Ok(self.clean.clean(value, &self.base)?.map(str::to_string))
    }

    pub fn children(&mut self, tree: &mut Tree, node: Id, heading: bool) -> R<String> {
        let mut parts = String::new();
        let mut literal = String::new();
        let mut pending: Vec<Id> = tree.kids(node).iter().rev().copied().collect();
        while let Some(child) = pending.pop() {
            if self.transparent(tree, child)? {
                // Adjacent labels name separate controls even without whitespace between them.
                let labels = |tree: &Tree, n: Id| tree.tag(n) == t::LABEL && !tree.at(n, "for").is_empty();
                if labels(tree, child) && pending.last().is_some_and(|&n| labels(tree, n)) {
                    pending.push(tree.make::<&str, &str>(Kind::Inline, "#text", " ", &[], &[]));
                }
                pending.extend(tree.kids(child).iter().rev());
                continue;
            }
            let rendered = self.render(tree, child, heading)?;
            if matches!(tree.tag(child), t::TEXT | t::BR) || py::strip(&rendered).is_empty() {
                literal.push_str(&rendered);
            } else {
                parts.push_str(&escape_block_starts(&literal, heading));
                parts.push_str(&rendered);
                literal.clear();
            }
        }
        parts.push_str(&escape_block_starts(&literal, heading));
        Ok(parts)
    }

    pub fn transparent(&mut self, tree: &Tree, node: Id) -> R<bool> {
        let tag = tree.tag(node);
        if matches!(tag, t::TEXT | t::BR) || HEADING_TAGS.has(tag) {
            return Ok(false);
        }
        if tag == t::A {
            return Ok(!self.options.links || self.url(tree.at(node, "href"))?.is_none_or(|u| u.is_empty()));
        }
        if is_math_node(tree, node) && tex(tree, node)?.is_some() {
            return Ok(false);
        }
        Ok(!FORMATTED.has(tag))
    }

    pub fn link(&mut self, tree: &Tree, node: Id, text: &str, heading: bool) -> R<String> {
        let url = self.url(tree.at(node, "href"))?;
        let bare = py::strip(text);
        let Some(url) = url.filter(|u| self.options.links && !u.is_empty() && !bare.is_empty()) else { return Ok(text.to_string()) };
        let link = format!("[{bare}]({})", url.replace('(', "%28").replace(')', "%29"));
        if heading {
            return Ok(format!("{}{link}{}", &text[..text.len() - py::lstrip(text).len()], &text[py::rstrip(text).len()..]));
        }
        Ok(link)
    }

    pub fn list(&mut self, tree: &mut Tree, node: Id) -> R<String> {
        let entries = list_entries(tree, node);
        let listing = tree.replace(node, Change { kids: Some(entries.clone()), ..Change::default() });
        // Structural section collections hold full entries; nesting them breaks headings and fences.
        let sections = is_section_list(tree, listing);
        let items: Vec<Id> = entries.iter().copied().filter(|&c| tree.tag(c) == t::LI).collect();
        let mut marks = markers(tree, listing, &items).into_iter();
        let mut text = String::new();
        let mut apart = false;
        for entry in entries {
            let made = tidy(&self.children(tree, entry, false)?);
            let mut content = py::strip(&made).to_string();
            let block = sections || tree.tag(entry) != t::LI;
            if !block {
                let Some((prefix, indent)) = marks.next() else { break };
                if tree.tag(listing) == t::UL && shows_nothing(&content) {
                    continue;
                }
                let lines = py::lines(&content);
                let mut out = prefix + lines.first().copied().unwrap_or("");
                for line in lines.iter().skip(1) {
                    out.push('\n');
                    if !line.is_empty() {
                        out.push_str(&" ".repeat(indent));
                        out.push_str(line);
                    }
                }
                content = out;
            } else if content.is_empty() {
                continue;
            }
            text.push_str(if block || apart { "\n\n" } else { "\n" });
            text.push_str(&content);
            apart = block;
        }
        Ok(text.trim_start_matches('\n').to_string())
    }

    pub fn table(&mut self, tree: &mut Tree, node: Id) -> R<String> {
        let settled = settled_table(tree, node);
        let mut body = table(tree, settled.table, &mut |tree, n| self.render(tree, n, false))?;
        let caption = tree.kids(settled.table).iter().copied().find(|&c| tree.tag(c) == t::CAPTION);
        if let Some(caption) = caption {
            let made = self.render(tree, caption, false)?;
            let mut title = py::strip(&made).to_string();
            if !title.is_empty() {
                // Keep a caption's section heading. Mark plain captions for row queries.
                if !tree.walk(caption).any(|c| HEADING_TAGS.has(tree.tag(c))) {
                    title = format!("Table: {}", py::split(&title).collect::<Vec<_>>().join(" "));
                }
                body = format!("{title}\n\n{body}");
            }
        }
        let mut around = vec![];
        for run in [settled.before, settled.after] {
            let held = tree.element(Kind::Block, "div", &run);
            around.push(py::strip(&self.children(tree, held, false)?).to_string());
        }
        let parts: Vec<&str> = [around[0].as_str(), &body, &around[1]].into_iter().filter(|p| !p.is_empty()).collect();
        Ok(format!("\n\n{}\n\n", parts.join("\n\n")))
    }

    pub fn code(&mut self, tree: &Tree, node: Id) -> R<String> {
        let (text, language) = extract_code(tree, node)?;
        Ok(fence(&text, &language))
    }

    pub fn image(&mut self, tree: &Tree, node: Id) -> R<String> {
        let url = self.url(tree.at(node, "src"))?.filter(|u| !u.is_empty());
        let labels = url.as_ref().and_then(|u| self.diagrams.iter().find(|d| &d.0 == u)).map_or(String::new(), |d| d.1.clone());
        let image = self.picture(tree, node, url.as_deref())?;
        if labels.is_empty() {
            return Ok(image);
        }
        // An SVG diagram's own labels say what it shows, even without alt text.
        let image = if image.is_empty() { "[Diagram]" } else { &image };
        Ok(format!("{image}\n\nDiagram text: {}\n\n", escape(&labels, false)))
    }

    pub fn picture(&mut self, tree: &Tree, node: Id, url: Option<&str>) -> R<String> {
        let alt = tree.at(node, "alt");
        let Some((width, height)) = size(tree, node)? else { return Ok(String::new()) };
        if width <= 1.0 || height <= 1.0 {
            return Ok(String::new());
        }
        let figure = width >= FIGURE_MIN[0] && height >= FIGURE_MIN[1] && (!self.linked.contains(&node) || self.linked_figures.contains(&node));
        let words = |s: &str| py::split(s).collect::<Vec<_>>().join(" ");
        // A figure's hover text can be its caption, even when its alt is repeated in the page.
        let mut title = if figure { words(tree.at(node, "title")) } else { String::new() };
        if title == words(alt) {
            title.clear();
        }
        let image = if self.options.images {
            url.filter(|u| !u.is_empty()).map_or(String::new(), |u| format!("![{}]({u})", escape(alt, false)))
        } else if !alt.is_empty()
            && (figure || py::split(alt).count() >= 3)
            && !self.repeated.contains(&node)
            && !self.named.contains(&node)
            && !(self.long.contains(&node) && !figure)
        {
            format!("[Image: {}]", escape(alt, false))
        } else {
            String::new()
        };
        if title.is_empty() {
            return Ok(image);
        }
        let image = if image.is_empty() { "[Image]" } else { &image };
        Ok(format!("{image} \u{2014} {}", escape(&title, false)))
    }

    pub fn special(&mut self, tree: &mut Tree, node: Id) -> R<Option<String>> {
        let tag = tree.tag(node);
        Ok(Some(match tag {
            t::PRE => format!("\n\n{}\n\n", self.code(tree, node)?),
            t::UL | t::OL => format!("\n{}\n", self.list(tree, node)?),
            t::TABLE => {
                if is_equation_table(tree, node)
                    && let Some(blocks) = equation_blocks(tree, node, &mut |tree, n| self.render(tree, n, false))?
                {
                    return Ok(Some(blocks));
                }
                self.table(tree, node)?
            }
            t::IMG => self.image(tree, node)?,
            t::INPUT => if tree.has(node, "checked") { "[x] " } else { "[ ] " }.to_string(),
            t::BR => "\n".to_string(),
            t::HR => "\n\n---\n\n".to_string(),
            _ => {
                let source = if is_math_node(tree, node) { tex(tree, node)? } else { None };
                let Some(source) = source else { return Ok(None) };
                if matches!(tree.attr(node, "display"), Some("block" | "true")) {
                    format!("\n\n$$\n{source}\n$$\n\n")
                } else {
                    inline_math(&source)
                }
            }
        }))
    }

    pub fn heading_text(&mut self, tree: &mut Tree, node: Id, definition: bool) -> R<String> {
        // A definition can link a type in its signature, which a code span would erase.
        let literal = if definition {
            !tree.walk(node).any(|c| tree.tag(c) == t::A && !tree.text_content(c).trim_matches([' ', '\u{b6}', '#']).is_empty())
        } else {
            is_code_heading(tree, node)
        };
        if literal {
            let signature = code_heading_text(tree, node)?;
            if !signature.is_empty() {
                return Ok(inline_code_span(&signature));
            }
        }
        let inline = inline_code_blocks(tree, node)?;
        let text = self.children(tree, inline, true)?;
        Ok(py::split(&text).collect::<Vec<_>>().join(" "))
    }

    pub fn render(&mut self, tree: &mut Tree, node: Id, heading: bool) -> R<String> {
        let tag = tree.tag(node);
        if tag == t::TEXT {
            return Ok(if tree.kind(node) == Kind::Script { tree.text(node).to_string() } else { escape(tree.text(node), heading) });
        }
        if let Some(special) = self.special(tree, node)? {
            return Ok(special);
        }
        if let Some((level, terms)) = self.definitions.get(&node).cloned() {
            let mut held = vec![];
            for term in terms {
                held.push(self.heading_text(tree, term, true)?);
            }
            let text = held.join(" \u{b7} ");
            return Ok(if text.is_empty() { text } else { format!("\n\n{} {text}\n\n", "#".repeat(level.max(0) as usize)) });
        }
        if HEADING_TAGS.has(tag) {
            let text = self.heading_text(tree, node, false)?;
            let level = usize::from(tag - t::H1) + 1;
            return Ok(if text.is_empty() { text } else { format!("\n\n{} {text}\n\n", "#".repeat(level)) });
        }
        let mut text = self.children(tree, node, heading)?;
        if tag == t::BUTTON {
            // A disclosure button's label is one line, a block of its own when it holds blocks.
            let line = py::split(&text).collect::<Vec<_>>().join(" ");
            let held = tree.walk(node).skip(1).any(|c| tree.is_block(c));
            return Ok(if held && !line.is_empty() { format!("\n\n{line}\n\n") } else { line });
        }
        if tag == t::A {
            return self.link(tree, node, &text, heading);
        }
        if matches!(tag, t::STRONG | t::B | t::DT | t::EM | t::I | t::DEL | t::S) {
            let marker = match tag {
                t::STRONG | t::B | t::DT => "**",
                t::DEL | t::S => "~~",
                _ => "*",
            };
            let bare = py::strip(&text);
            if !bare.is_empty() {
                let leading = &text[..text.len() - py::lstrip(&text).len()];
                let trailing = &text[py::rstrip(&text).len()..];
                text = format!("{leading}{marker}{bare}{marker}{trailing}");
            }
        }
        if tag == t::CODE {
            // Some syntax highlighters put <pre> inside <code>.
            if tree.walk(node).any(|c| tree.tag(c) == t::PRE) {
                return Ok(text);
            }
            return Ok(inline_code_span(&code_inline_text(tree, node)?));
        }
        if tag == t::BLOCKQUOTE {
            let made = tidy(&text);
            let lines: Vec<String> = py::lines(&made).iter().map(|l| format!("> {l}")).collect();
            return Ok(format!("\n\n{}\n\n", lines.join("\n")));
        }
        if tag == t::SUMMARY {
            let bare = py::strip(&text);
            if tree.walk(node).any(|c| HEADING_TAGS.has(tree.tag(c))) {
                return Ok(format!("<summary>\n\n{bare}\n\n</summary>\n\n"));
            }
            return Ok(format!("<summary>{bare}</summary>\n\n"));
        }
        if tag == t::DETAILS {
            return Ok(format!("\n\n<details>\n{}\n</details>\n\n", tidy(&text)));
        }
        let bare = py::strip(&text);
        if CONTAINERS.has(tag) && !bare.is_empty() {
            return Ok(format!("\n\n{bare}\n\n"));
        }
        Ok(text)
    }
}
