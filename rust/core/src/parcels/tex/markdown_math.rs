//! `engine.extract.markdown_math`
use super::{Render, mathml_tex::mathml_tex};
use crate::data::markdown_math::TEX_ENCODINGS;
use crate::fail::{R, waiting};
use crate::joint::markdown_math::is_math_node;
use crate::names::t;
use crate::py::{lower, split, squash, strip};
use crate::tree::{Id, Tree};
use crate::value::V;

pub(super) fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let node = || a.get("node").node();
    Some(Ok(match name {
        "_walk" => t.all(node()).into(),
        "author_tex" => author_tex(t, node()).into(),
        "tex" => return Some(tex(t, node()).map(V::from)),
        "_cell_tex" => return Some(cell_tex(t, a.get("cell").node()).map(V::from)),
        "_untranslated_script" => untranslated_script(t, node()).into(),
        "_row_block" => {
            let held = a.get("render");
            let mut render = |_: &mut Tree, n: Id| Ok(held.answer(&[V::Node(n)]).str().to_string());
            return Some(row_block(t, a.get("row").node(), &mut render).map(V::from));
        }
        "equation_blocks" => {
            let held = a.get("render");
            // A recording that only names `_Emitter.render` has no answers: that function is the emitter's.
            let mut render = |_: &mut Tree, n: Id| match held {
                V::Answers(_) => Ok(held.answer(&[V::Node(n)]).str().to_string()),
                _ => waiting("markdown: _Emitter.render"),
            };
            return Some(equation_blocks(t, node(), &mut render).map(V::from));
        }
        _ => return None,
    }))
}

pub fn author_tex(tree: &Tree, node: Id) -> Option<String> {
    for child in tree.walk(node) {
        if tree.name(child) == "annotation" && TEX_ENCODINGS.contains(&&*lower(tree.at(child, "encoding"))) {
            let source = tree.text_content(child);
            if !strip(&source).is_empty() {
                return Some(source);
            }
        }
    }
    tree.attr(node, "data-tex").filter(|s| !s.is_empty()).or_else(|| tree.attr(node, "alttext")).map(String::from)
}

/// `markdown_math.tex`
pub fn tex(tree: &Tree, node: Id) -> R<Option<String>> {
    if let Some(source) = author_tex(tree, node) {
        return Ok(Some(source));
    }
    Ok(tree.walk(node).filter(|n| tree.tag(*n) == t::MATH).find_map(|n| mathml_tex(tree, n)))
}

fn cell_tex(tree: &Tree, cell: Id) -> R<String> {
    let mut maths = Vec::new();
    for n in tree.walk(cell).filter(|n| tree.tag(*n) == t::MATH) {
        if let Some(m) = tex(tree, n)?.filter(|m| !m.is_empty()) {
            maths.push(m);
        }
    }
    if !maths.is_empty() {
        return Ok(maths.join(" "));
    }
    let text = squash(&tree.text_content(cell));
    Ok(if text.is_empty() { text } else { format!("\\text{{{text}}}") })
}

fn untranslated_script(tree: &Tree, node: Id) -> bool {
    if is_math_node(tree, node) && author_tex(tree, node).is_some() {
        return false;
    }
    matches!(tree.name(node), "sub" | "sup" | "msub" | "msup" | "msubsup") || tree.kids(node).iter().any(|c| untranslated_script(tree, *c))
}

fn row_block(tree: &mut Tree, row: Id, render: &mut Render) -> R<String> {
    let cells: Vec<Id> = tree.kids(row).iter().copied().filter(|c| matches!(tree.tag(*c), t::TD | t::TH)).collect();
    if cells.iter().any(|c| untranslated_script(tree, *c)) {
        let mut parts = Vec::new();
        for cell in cells {
            let part = render(tree, cell)?;
            let part = strip(&part);
            if !part.is_empty() {
                parts.push(part.to_string());
            }
        }
        return Ok(parts.join(" "));
    }
    let numbered = |c: &Id| split(tree.at(*c, "class")).any(|x| x == "ltx_eqn_eqno");
    let mut parts = Vec::new();
    for c in cells.iter().filter(|c| !numbered(c)) {
        let part = cell_tex(tree, *c)?;
        if !part.is_empty() {
            parts.push(part);
        }
    }
    if parts.is_empty() {
        return Ok(String::new());
    }
    let label = cells.iter().find(|c| numbered(c)).map(|c| squash(&tree.text_content(*c))).unwrap_or_default();
    let label = label.trim_matches(['(', ')']);
    let tag = if label.is_empty() { String::new() } else { format!(" \\tag{{{label}}}") };
    Ok(format!("$$\n{}{tag}\n$$", parts.join(" ")))
}

/// `markdown_math.equation_blocks`
pub fn equation_blocks(tree: &mut Tree, node: Id, render: &mut Render) -> R<Option<String>> {
    let mut blocks = Vec::new();
    for row in tree.all(node) {
        if tree.name(row) == "tr" {
            let block = row_block(tree, row, render)?;
            if !block.is_empty() {
                blocks.push(block);
            }
        }
    }
    Ok((!blocks.is_empty()).then(|| format!("\n\n{}\n\n", blocks.join("\n\n"))))
}
