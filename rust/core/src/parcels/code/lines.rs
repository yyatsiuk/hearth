//! `engine.extract.code.lines`
use super::{any_of, class_tokens};
use super::code_blocks::{is_code_chrome, is_code_gutter};
use crate::data::code_blocks::CODE_LINE_CLASSES;
use crate::data::code_lines::{BREAK, LINE_DISPLAYS, PLAIN_LINE_TAGS};
use crate::names::t;
use crate::tree::{Change, Id, Kind, Rect, Tree};

fn is_line(tree: &Tree, n: Id) -> bool {
    if tree.tag(n) == t::TEXT || tree.name(n).starts_with("::") || is_code_chrome(tree, n) {
        return false;
    }
    if matches!(tree.style(n, "position"), Some("absolute" | "fixed")) {
        return false;
    }
    let display = tree.style(n, "display").unwrap_or("");
    if LINE_DISPLAYS.contains(&display) {
        return true;
    }
    display.is_empty() && (PLAIN_LINE_TAGS.has(tree.tag(n)) || any_of(&class_tokens(tree, n), CODE_LINE_CLASSES))
}
fn newline(tree: &mut Tree, near: Id, line_break: bool) -> Id {
    let (x, y) = tree.rect(near).map_or((0.0, 0.0), |r| (r.x, r.y));
    let rect = Some(Rect { x, y, w: 0.0, h: 0.0 });
    if !line_break {
        return tree.text_node(Kind::Dom, "\n", rect);
    }
    let made = tree.make(Kind::Dom, "#text", "\n", &[(BREAK, "")], &[]);
    tree.replace(made, Change { rect: Some(rect), ..Change::default() })
}
fn without_final_break(tree: &mut Tree, n: Id) -> Id {
    for index in (0..tree.kids(n).len()).rev() {
        let child = tree.kids(n)[index];
        if tree.tag(child) == t::TEXT && tree.has(child, BREAK) {
            let mut children = tree.kids(n).to_vec();
            children.remove(index);
            return tree.replace(n, Change { kids: Some(children), ..Change::default() });
        }
        if tree.stats(child).chars == 0 {
            continue;
        }
        if tree.tag(child) == t::TEXT {
            return n;
        }
        let trimmed = without_final_break(tree, child);
        if trimmed == child {
            return n;
        }
        let mut children = tree.kids(n).to_vec();
        children[index] = trimmed;
        return tree.replace(n, Change { kids: Some(children), ..Change::default() });
    }
    n
}
pub fn code_lines(tree: &mut Tree, n: Id) -> Id {
    if tree.tag(n) == t::BR {
        return newline(tree, n, true);
    }
    if tree.tag(n) == t::TEXT || tree.kids(n).is_empty() {
        return n;
    }
    let mut children = tree.kids(n).to_vec();
    for child in &mut children {
        *child = code_lines(tree, *child);
    }
    if !children.iter().any(|c| is_line(tree, *c)) {
        return tree.with_kids(n, &children);
    }
    let mut result = Vec::with_capacity(children.len());
    let (mut unbroken, mut previous_line) = (false, false);
    for original in children {
        let line = is_line(tree, original);
        let child = if line { without_final_break(tree, original) } else { original };
        let text = tree.text_content(child);
        let chrome = is_code_chrome(tree, child) || is_code_gutter(tree, child);
        if !line && (text.is_empty() || chrome) {
            result.push(child);
            continue;
        }
        if (line || previous_line) && unbroken && !text.starts_with('\n') {
            result.push(newline(tree, child, false));
        }
        result.push(child);
        unbroken = if text.is_empty() { line } else { !text.ends_with('\n') };
        previous_line = line;
    }
    tree.replace(n, Change { kids: Some(result), ..Change::default() })
}
