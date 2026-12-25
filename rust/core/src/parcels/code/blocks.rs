//! `engine.extract.code.blocks`
use super::{any_of, blocked, class_tokens, new_pre};
use crate::data::code_blocks::{CHROME_ROLES, CODE_LINE_CLASSES, CONTROL_LABEL, EDITOR_MEASURES, GUTTER_CLASSES, INLINE_PARENTS, LANG_BADGE_CLASSES, SH_TOKENS};
use crate::joint::article_body::site_names;
use crate::joint::code_fields::language_from_attrs;
use crate::names::{heading, t};
use crate::patterns::code_blocks::{ACTION_LABEL, CHROME_CLASS, COPY};
use crate::py::{chars, lines, lower, split, strip};
use crate::tree::{Change, Id, Tree, set};

pub fn number_gutter(tag: &str, items: &[&str]) -> bool {
    matches!(tag, "ul" | "ol") && !items.is_empty() && items.iter().enumerate().all(|(i, item)| strip(item) == (i + 1).to_string())
}
pub fn is_gutter_attrs(classes_str: &str) -> bool {
    let tokens: Vec<String> = split(classes_str).map(|c| lower(c).into_owned()).collect();
    if any_of(&tokens, CODE_LINE_CLASSES) {
        return false;
    }
    let lowered = lower(classes_str);
    any_of(&tokens, GUTTER_CLASSES) || lowered.contains("linenumbers") || lowered.contains("line-numbers")
}
pub fn is_code_gutter(tree: &Tree, n: Id) -> bool {
    if is_gutter_attrs(tree.at(n, "class")) {
        return true;
    }
    if !matches!(tree.tag(n), t::UL | t::OL) {
        return false;
    }
    let items: Vec<(Id, String)> = tree.kids(n).iter().map(|c| (*c, tree.text_content(*c))).filter(|c| !strip(&c.1).is_empty()).collect();
    let texts: Vec<&str> = items.iter().map(|c| c.1.as_str()).collect();
    items.iter().all(|c| tree.tag(c.0) == t::LI) && number_gutter(tree.name(n), &texts)
}
/// Whether the tag, the role or an attribute makes it a control, or code; None: neither.
fn code_control(tree: &Tree, n: Id) -> Option<bool> {
    let tag = tree.tag(n);
    let control = matches!(tag, t::BUTTON | t::SUMMARY | t::TEXTAREA);
    if tag == t::TEXT || (tree.attrs(n).len() == 0 && !control && !matches!(tag, t::UL | t::OL)) {
        return Some(false);
    }
    let role = lower(tree.at(n, "role"));
    if control
        || tree.has(n, "data-nosnippet")
        || CHROME_ROLES.contains(&&*role)
        || (tree.has(n, "data-slate-zero-width") && tree.attr(n, "data-slate-length") == Some("0"))
        || is_code_gutter(tree, n)
    {
        return Some(true);
    }
    let tokens = class_tokens(tree, n);
    if any_of(&tokens, EDITOR_MEASURES) {
        return Some(true);
    }
    if role == "button" {
        let named = strip(tree.at(n, "aria-label"));
        let text = if named.is_empty() { tree.text_content(n) } else { String::new() };
        let label = if named.is_empty() { strip(&text) } else { named };
        if !label.is_empty() && ACTION_LABEL.starts(label).is_some() {
            return Some(true);
        }
    }
    if tag == t::CODE || tokens.iter().any(|x| x == "token") || any_of(&tokens, CODE_LINE_CLASSES) {
        return Some(false);
    }
    None
}
pub fn is_code_chrome(tree: &Tree, n: Id) -> bool {
    code_control(tree, n).unwrap_or_else(|| class_tokens(tree, n).iter().any(|x| CHROME_CLASS.is(x)))
}
/// A control beside a code block: "copy" is also the text of a page, so that word alone names a control only where it says little.
fn chrome_beside(tree: &Tree, n: Id) -> bool {
    code_control(tree, n).unwrap_or_else(|| {
        let named: Vec<&str> = split(tree.at(n, "class")).filter(|x| CHROME_CLASS.is(x)).collect();
        if named.is_empty() || !split(&site_names(tree, n, &named.join(" "))).any(|x| CHROME_CLASS.is(x)) {
            return false;
        }
        !named.iter().all(|x| COPY.is(x)) || chars(strip(&tree.text_content(n))) as i64 <= CONTROL_LABEL
    })
}
fn syntaxhighlighter_token_lang(tree: &Tree, n: Id) -> String {
    let mut found: Option<String> = None;
    for child in tree.walk(n) {
        if tree.tag(child) != t::CODE {
            continue;
        }
        let mut tokens = split(tree.at(child, "class"));
        if let (Some(first), Some(second)) = (tokens.next(), tokens.next())
            && SH_TOKENS.contains(&&*lower(second))
        {
            let lang = lower(first).into_owned();
            if found.as_ref().is_some_and(|f| *f != lang) {
                return String::new();
            }
            found = Some(lang);
        }
    }
    found.unwrap_or_default()
}
fn non_empty_elements(tree: &Tree, n: Id) -> Vec<Id> {
    let kept = |c: &Id| !(tree.tag(*c) == t::TEXT && strip(tree.text(*c)).is_empty()) && tree.tag(*c) != t::COMMENT && !tree.name(*c).starts_with("::");
    tree.kids(n).iter().copied().filter(kept).collect()
}
fn is_code_only_line(tree: &Tree, n: Id) -> bool {
    if !matches!(tree.tag(n), t::DIV | t::P | t::LI | t::SPAN) {
        return false;
    }
    let mut has_code = false;
    for &child in tree.kids(n) {
        match tree.tag(child) {
            t::TEXT => {
                if !strip(tree.text(child)).is_empty() {
                    return false;
                }
            }
            t::CODE => has_code = true,
            t::BR | t::COMMENT => {}
            _ if tree.name(child).starts_with("::") => {}
            _ => return false,
        }
    }
    has_code
}
fn has_named_line_class(tokens: &[String]) -> bool {
    tokens.iter().any(|x| x != "line" && CODE_LINE_CLASSES.contains(&x.as_str()))
}
fn is_code_line_element(tree: &Tree, n: Id, highlighter_context: bool) -> bool {
    if matches!(tree.tag(n), t::TEXT | t::COMMENT) || tree.name(n).starts_with("::") {
        return false;
    }
    let tokens = class_tokens(tree, n);
    has_named_line_class(&tokens) || (highlighter_context && tokens.iter().any(|x| x == "line")) || is_code_only_line(tree, n)
}
fn is_highlighter_container(tree: &Tree, n: Id) -> bool {
    const NAMED: &[&str] = &["syntaxhighlighter", "highlight", "highlighttable", "rouge-table", "codehilite", "sourcecode", "shiki", "expressive-code", "code-block", "codeblock"];
    tree.attrs(n).len() > 0 && (any_of(&class_tokens(tree, n), NAMED) || !language_from_attrs(tree, n).is_empty())
}
fn normalize_nbsp_spaces(tree: &mut Tree, n: Id) -> Id {
    if tree.tag(n) == t::TEXT {
        if !tree.text(n).contains('\u{a0}') {
            return n;
        }
        let text = tree.text(n).replace('\u{a0}', " ");
        return tree.replace(n, Change { text: Some(text), ..Change::default() });
    }
    let kids: Vec<Id> = tree.kids(n).to_vec().into_iter().map(|c| normalize_nbsp_spaces(tree, c)).collect();
    tree.with_kids(n, &kids)
}
fn rows_of_table(tree: &Tree, table: Id) -> Vec<Id> {
    let mut rows = vec![];
    for &child in tree.kids(table) {
        match tree.tag(child) {
            t::TR => rows.push(child),
            t::THEAD | t::TBODY | t::TFOOT => rows.extend(tree.kids(child).iter().filter(|c| tree.tag(**c) == t::TR)),
            _ => {}
        }
    }
    rows
}
fn is_gutter_cell(tree: &Tree, cell: Id, index: Option<usize>) -> bool {
    if is_gutter_attrs(tree.at(cell, "class")) {
        return true;
    }
    let whole = tree.text_content(cell);
    let text = strip(&whole);
    if index.is_some_and(|i| text == i.to_string()) {
        return true;
    }
    let found: Vec<&str> = lines(text).into_iter().map(strip).filter(|l| !l.is_empty()).collect();
    found.len() >= 2 && found.iter().enumerate().all(|(i, l)| *l == (i + 1).to_string())
}
fn is_code_cell(tree: &Tree, cell: Id, highlighter_context: bool) -> bool {
    if any_of(&class_tokens(tree, cell), &["code", "rouge-code", "hljs-ln-code", "blob-code", "code-line"]) {
        return true;
    }
    let elems = non_empty_elements(tree, cell);
    if elems.len() == 1 && tree.tag(elems[0]) == t::PRE {
        return true;
    }
    !elems.is_empty()
        && elems.iter().all(|&e| {
            is_code_line_element(tree, e, highlighter_context) || (tree.tag(e) == t::DIV && {
                let inner = non_empty_elements(tree, e);
                !inner.is_empty() && inner.iter().all(|&gc| is_code_line_element(tree, gc, true))
            })
        })
}
fn build_promoted_pre(tree: &mut Tree, n: Id, lang: &str) -> Id {
    let mut attrs = tree.attr_pairs(n);
    if !lang.is_empty() && language_from_attrs(tree, n).is_empty() {
        set(&mut attrs, "data-code-lang", lang);
    }
    let kids = tree.kids(n).to_vec();
    new_pre(tree, &attrs, n, &kids)
}
fn promote_single_row_table(tree: &mut Tree, row: Id, ctx: bool, lang: &str) -> Option<Id> {
    let cells: Vec<Id> = tree.kids(row).iter().copied().filter(|c| tree.tag(*c) == t::TD).collect();
    let code_cell = match cells[..] {
        [one] if is_code_cell(tree, one, ctx) => one,
        [gutter, code] if is_gutter_cell(tree, gutter, None) && is_code_cell(tree, code, ctx) => code,
        _ => return None,
    };
    let inner = non_empty_elements(tree, code_cell);
    if inner.len() == 1 && tree.tag(inner[0]) == t::PRE {
        let mut attrs = tree.attr_pairs(inner[0]);
        if !lang.is_empty() && language_from_attrs(tree, inner[0]).is_empty() {
            set(&mut attrs, "data-code-lang", lang);
        }
        return Some(tree.replace(inner[0], Change { attrs: Some(attrs), ..Change::default() }));
    }
    let normalized = normalize_nbsp_spaces(tree, code_cell);
    Some(build_promoted_pre(tree, normalized, lang))
}
fn promote_multi_row_table(tree: &mut Tree, table: Id, rows: &[Id], ctx: bool, lang: &str) -> Option<Id> {
    let mut code_cells = vec![];
    for (row_idx, &row) in rows.iter().enumerate() {
        let cells: Vec<Id> = tree.kids(row).iter().copied().filter(|c| tree.tag(*c) == t::TD).collect();
        let cell = match cells[..] {
            [gutter, code] if is_gutter_cell(tree, gutter, Some(row_idx + 1)) => code,
            [one] if ctx => one,
            _ => return None,
        };
        if !is_code_cell(tree, cell, ctx) {
            return None;
        }
        let normalized = normalize_nbsp_spaces(tree, cell);
        let styles = blocked(tree, cell);
        code_cells.push(tree.replace(normalized, Change { tag: Some("div"), styles: Some(styles), ..Change::default() }));
    }
    let mut attrs = tree.attr_pairs(table);
    if !lang.is_empty() {
        set(&mut attrs, "data-code-lang", lang);
    }
    Some(new_pre(tree, &attrs, table, &code_cells))
}
fn promote_code_table(tree: &mut Tree, table: Id, highlighter_context: bool) -> Option<Id> {
    if tree.walk(table).any(|n| matches!(tree.tag(n), t::TH | t::CAPTION)) {
        return None;
    }
    let rows = rows_of_table(tree, table);
    if rows.is_empty() {
        return None;
    }
    let ctx = highlighter_context || is_highlighter_container(tree, table);
    let mut lang = language_from_attrs(tree, table);
    if lang.is_empty() {
        lang = syntaxhighlighter_token_lang(tree, table);
    }
    if rows.len() == 1 {
        return promote_single_row_table(tree, rows[0], ctx, &lang);
    }
    promote_multi_row_table(tree, table, &rows, ctx, &lang)
}
fn is_block_code_element(tree: &Tree, n: Id, in_inline_parent: bool) -> bool {
    if tree.tag(n) != t::CODE || in_inline_parent || tree.walk(n).any(|c| tree.tag(c) == t::PRE) {
        return false;
    }
    let elems = non_empty_elements(tree, n);
    let has_lines = elems.iter().any(|&c| {
        matches!(tree.tag(c), t::DIV | t::P | t::LI)
            || (tree.tag(c) == t::SPAN && (tree.style(c, "display") == Some("block") || any_of(&class_tokens(tree, c), CODE_LINE_CLASSES)))
    });
    if has_lines || (tree.kids(n).iter().any(|c| tree.tag(*c) == t::BR) && elems.len() >= 2) {
        return true;
    }
    let display_block = tree.style(n, "display") == Some("block");
    let pre_ws = matches!(tree.style(n, "white-space"), Some("pre" | "pre-wrap"));
    let text = tree.text_content(n);
    ((display_block || pre_ws) && text.trim_matches('\n').contains('\n'))
        || (display_block && !language_from_attrs(tree, n).is_empty() && !strip(&text).is_empty())
}
fn is_code_line_container(tree: &Tree, n: Id, highlighter_context: bool) -> bool {
    matches!(tree.tag(n), t::DIV | t::SECTION | t::FIGURE | t::OL | t::UL)
        && holds_code_lines(tree, n, highlighter_context)
        && !tree.walk(n).any(|c| matches!(tree.tag(c), t::PRE | t::TABLE) || heading(tree.tag(c)))
}
fn holds_code_lines(tree: &Tree, n: Id, highlighter_context: bool) -> bool {
    let elems = non_empty_elements(tree, n);
    if elems.is_empty() {
        return false;
    }
    let ctx = highlighter_context || is_highlighter_container(tree, n);
    if matches!(tree.tag(n), t::OL | t::UL) {
        return (ctx || any_of(&class_tokens(tree, n), &["linenums", "code-lines"]))
            && !is_code_gutter(tree, n)
            && elems.iter().all(|c| tree.tag(*c) == t::LI);
    }
    if elems.iter().all(|&e| is_code_line_element(tree, e, ctx)) {
        let only = elems[0];
        return elems.len() >= 2
            || has_named_line_class(&class_tokens(tree, only))
            || (ctx && tree.kids(only).iter().filter(|c| tree.tag(**c) == t::CODE).count() >= 2);
    }
    ctx && elems.len() >= 2 && elems.iter().all(|e| tree.tag(*e) == t::CODE)
}
fn is_decorative_lang_badge(tree: &Tree, n: Id, lang: &str) -> bool {
    if !matches!(tree.tag(n), t::SPAN | t::DIV) || !any_of(&class_tokens(tree, n), LANG_BADGE_CLASSES) {
        return false;
    }
    let text = tree.text_content(n);
    let label = strip(&text);
    if label.is_empty() || chars(label) > 24 || split(label).count() > 1 {
        return false;
    }
    lang.is_empty() || lower(label) == lower(lang) || chars(label) <= 12
}
fn unwrap_code_wrapper(tree: &mut Tree, n: Id, children: &[Id]) -> Id {
    let pres: Vec<Id> = children.iter().copied().filter(|c| tree.tag(*c) == t::PRE).collect();
    if pres.len() != 1 {
        return tree.with_kids(n, children);
    }
    let mut pre = pres[0];
    let wrapper_lang = language_from_attrs(tree, n);
    if !wrapper_lang.is_empty() && language_from_attrs(tree, pre).is_empty() {
        pre = tree.with_attr(pre, "data-code-lang", &wrapper_lang);
    }
    let mut effective_lang = language_from_attrs(tree, pre);
    if effective_lang.is_empty() {
        effective_lang = wrapper_lang.clone();
    }
    let mut kept = vec![];
    for &child in children {
        if child == pres[0] {
            kept.push(pre);
        } else if !(is_code_gutter(tree, child)
            || chrome_beside(tree, child)
            || (!wrapper_lang.is_empty() && is_decorative_lang_badge(tree, child, &effective_lang)))
        {
            kept.push(child);
        }
    }
    tree.with_kids(n, &kept)
}
pub fn normalize_code_blocks(tree: &mut Tree, n: Id, in_pre: bool, in_inline: bool, highlighter: bool) -> Id {
    let tag = tree.tag(n);
    if tag == t::TEXT || in_pre || tag == t::PRE {
        return n;
    }
    let ctx = highlighter || is_highlighter_container(tree, n);
    if tag == t::TABLE
        && let Some(promoted) = promote_code_table(tree, n, ctx)
    {
        return promoted;
    }
    if is_block_code_element(tree, n, in_inline) {
        let lang = language_from_attrs(tree, n);
        return build_promoted_pre(tree, n, &lang);
    }
    if is_code_line_container(tree, n, ctx) {
        let mut lang = language_from_attrs(tree, n);
        if lang.is_empty() {
            lang = syntaxhighlighter_token_lang(tree, n);
        }
        let mut normalized = normalize_nbsp_spaces(tree, n);
        if matches!(tree.tag(normalized), t::OL | t::UL) {
            let mut lined = vec![];
            for c in tree.kids(normalized).to_vec() {
                lined.push(if tree.tag(c) == t::LI {
                    let styles = blocked(tree, c);
                    tree.replace(c, Change { styles: Some(styles), ..Change::default() })
                } else {
                    c
                });
            }
            normalized = tree.replace(normalized, Change { kids: Some(lined), ..Change::default() });
        }
        return build_promoted_pre(tree, normalized, &lang);
    }
    let inline_child = in_inline || INLINE_PARENTS.has(tag);
    let mut children = tree.kids(n).to_vec();
    for child in &mut children {
        *child = normalize_code_blocks(tree, *child, false, inline_child, ctx);
    }
    if matches!(tag, t::DIV | t::FIGURE | t::SECTION) && children.iter().any(|c| tree.tag(*c) == t::PRE) {
        return unwrap_code_wrapper(tree, n, &children);
    }
    tree.with_kids(n, &children)
}
