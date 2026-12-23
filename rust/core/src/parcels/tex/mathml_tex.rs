//! `engine.extract.mathml_tex`
use crate::data::mathml_tex::{ACCENTS, FUNCTIONS, GREEK, LARGE, OPERATORS, ROWS, TEXT_SPECIALS, TOKENS};
use crate::patterns::mathml_tex::COMMAND_END;
use crate::py::{alnum, squash, split, strip};
use crate::tree::{Id, Kind, Tree};
use crate::value::V;

pub(super) fn call(t: &mut Tree, name: &str, a: &V) -> Option<V> {
    let node = || a.get("node").node();
    let parts = || a.get("parts").strs().into_iter().map(String::from).collect::<Vec<_>>();
    Some(match name {
        "_children" => children(t, node()).into(),
        "_join" => join(&parts()).into(),
        "_all" => all(t, &a.get("nodes").nodes()).into(),
        "_seq" => seq(t, node()).into(),
        "_glyph" => glyph(a.get("char").str()).into(),
        "_identifier" => identifier(a.get("text").str()).into(),
        "_token" => token(t, node()).into(),
        "_base" => base(t, node()).into(),
        "_group" => group(t, node()).into(),
        "_scripts" => scripts(t, node()).into(),
        "_over_under" => over_under(t, node()).into(),
        "_fence" => fence(t, node()).into(),
        "_table" => table(t, node()).into(),
        "_fraction" => fraction(t, node()).into(),
        "_root" => root(t, node()).into(),
        "_one" => one(t, node()).into(),
        "mathml_tex" => mathml_tex(t, node()).into(),
        _ => return None,
    })
}

fn children(tree: &Tree, node: Id) -> Vec<Id> {
    tree.kids(node).iter().copied().filter(|c| tree.name(*c) != "#text" || !strip(tree.text(*c)).is_empty()).collect()
}
/// The plain text without any white space.
fn word_of(tree: &Tree, node: Id) -> String {
    split(&tree.text_content(node)).collect()
}
fn join(parts: &[String]) -> String {
    let mut out = String::new();
    for part in parts.iter().filter(|p| !p.is_empty()) {
        if part.chars().next().is_some_and(alnum) && COMMAND_END.is(&out) {
            out.push(' ');
        }
        out.push_str(part);
    }
    out
}
fn all(tree: &Tree, nodes: &[Id]) -> Option<Vec<String>> {
    nodes.iter().map(|n| one(tree, *n)).collect()
}
fn seq(tree: &Tree, node: Id) -> Option<String> {
    all(tree, &children(tree, node)).map(|p| join(&p))
}
fn lookup<'a>(table: &'a [(&'a str, &'a str)], key: &str) -> Option<&'a str> {
    table.iter().find(|p| p.0 == key).map(|p| p.1)
}
fn glyph(char: &str) -> &str {
    lookup(GREEK, char).filter(|s| !s.is_empty()).or_else(|| lookup(OPERATORS, char)).unwrap_or(char)
}
fn letters(text: &str) -> bool {
    text.len() > 1 && text.bytes().all(|b| b.is_ascii_alphabetic())
}
fn each_glyph(text: &str) -> String {
    join(&text.chars().map(|c| glyph(c.encode_utf8(&mut [0; 4])).to_string()).collect::<Vec<_>>())
}
fn identifier(text: &str) -> String {
    if letters(text) {
        return if FUNCTIONS.contains(&text) { format!("\\{text}") } else { format!("\\mathrm{{{text}}}") };
    }
    each_glyph(text)
}
fn token(tree: &Tree, node: Id) -> Option<String> {
    if tree.kids(node).iter().any(|c| tree.name(*c) != "#text") {
        return None;
    }
    let name = tree.name(node);
    let text = if name == "mtext" { squash(&tree.text_content(node)) } else { word_of(tree, node) };
    if text.is_empty() {
        return Some(text);
    }
    Some(match name {
        "mn" => text,
        "mtext" => {
            let mut out = String::from("\\text{");
            for c in text.chars() {
                match TEXT_SPECIALS.iter().find(|p| p.0 == i64::from(u32::from(c))) {
                    Some(p) => out.push_str(p.1),
                    None => out.push(c),
                }
            }
            out.push('}');
            out
        }
        "mi" => identifier(&text),
        _ => each_glyph(&text),
    })
}
fn base(tree: &Tree, node: Id) -> Option<String> {
    let text = one(tree, node)?;
    Some(if TOKENS.has(tree.tag(node)) && !text.is_empty() { text } else { format!("{{{text}}}") })
}
fn group(tree: &Tree, node: Id) -> Option<String> {
    let word = word_of(tree, node);
    if tree.name(node) == "mi" && letters(&word) {
        return Some(format!("{{{word}}}"));
    }
    one(tree, node).map(|text| format!("{{{text}}}"))
}
fn scripts(tree: &Tree, node: Id) -> Option<String> {
    let args = children(tree, node);
    let name = tree.name(node);
    if args.len() != if name == "msubsup" { 3 } else { 2 } {
        return None;
    }
    let base = base(tree, args[0])?;
    let rest: Vec<String> = args[1..].iter().map(|a| group(tree, *a)).collect::<Option<_>>()?;
    Some(if name == "msubsup" {
        format!("{base}_{}^{}", rest[0], rest[1])
    } else {
        format!("{base}{}{}", if name == "msup" { '^' } else { '_' }, rest[0])
    })
}
fn over_under(tree: &Tree, node: Id) -> Option<String> {
    let args = children(tree, node);
    let name = tree.name(node);
    if args.len() != if name == "munderover" { 3 } else { 2 } {
        return None;
    }
    let base = one(tree, args[0])?;
    let marks: Vec<String> = args[1..].iter().map(|a| group(tree, *a)).collect::<Option<_>>()?;
    let mark = word_of(tree, args[1]);
    if matches!(tree.name(args[0]), "mo" | "mi") && LARGE.contains(&word_of(tree, args[0]).as_str()) {
        return Some(if name == "munderover" {
            format!("{base}_{}^{}", marks[0], marks[1])
        } else {
            format!("{base}{}{}", if name == "mover" { '^' } else { '_' }, marks[0])
        });
    }
    let operator = tree.name(args[1]) == "mo";
    if name == "mover" && operator && let Some(accent) = lookup(ACCENTS, &mark) {
        return Some(format!("{accent}{{{base}}}"));
    }
    if name == "munder" && operator && matches!(mark.as_str(), "_" | "‾" | "¯") {
        return Some(format!("\\underline{{{base}}}"));
    }
    Some(match name {
        "mover" => format!("\\overset{}{{{base}}}", marks[0]),
        "munder" => format!("\\underset{}{{{base}}}", marks[0]),
        _ => format!("\\overset{}{{\\underset{}{{{base}}}}}", marks[1], marks[0]),
    })
}
fn fence(tree: &Tree, node: Id) -> Option<String> {
    let parts = all(tree, &children(tree, node))?;
    let open = tree.attr(node, "open").unwrap_or("(");
    let close = tree.attr(node, "close").unwrap_or(")");
    let separators: Vec<char> = tree.attr(node, "separators").unwrap_or(",").chars().filter(|c| !crate::py::space(*c)).collect();
    let mut body = String::new();
    for (index, part) in parts.iter().enumerate() {
        if index > 0 && !separators.is_empty() {
            body.push(separators[(index - 1).min(separators.len() - 1)]);
        }
        body.push_str(part);
    }
    if open.is_empty() && close.is_empty() {
        return Some(body);
    }
    Some(join(&[glyph(open).to_string(), body, glyph(close).to_string()]))
}
fn table(tree: &Tree, node: Id) -> Option<String> {
    let mut rows = Vec::new();
    for row in children(tree, node) {
        let cells = children(tree, row);
        if tree.name(row) != "mtr" || cells.iter().any(|c| tree.name(*c) != "mtd") {
            return None;
        }
        let texts: Vec<String> = cells.iter().map(|c| seq(tree, *c)).collect::<Option<_>>()?;
        rows.push(texts.join("&"));
    }
    (!rows.is_empty()).then(|| format!("\\begin{{matrix}}{}\\end{{matrix}}", rows.join("\\\\")))
}
fn fraction(tree: &Tree, node: Id) -> Option<String> {
    let parts = all(tree, &children(tree, node))?;
    if parts.len() != 2 {
        return None;
    }
    let bare = matches!(strip(tree.at(node, "linethickness")), "0" | "0px" | "0em");
    Some(format!("\\{}{{{}}}{{{}}}", if bare { "binom" } else { "frac" }, parts[0], parts[1]))
}
fn root(tree: &Tree, node: Id) -> Option<String> {
    let parts = all(tree, &children(tree, node))?;
    (parts.len() == 2).then(|| format!("\\sqrt[{}]{{{}}}", parts[1], parts[0]))
}
fn one(tree: &Tree, node: Id) -> Option<String> {
    let tag = tree.tag(node);
    let name = tree.name(node);
    if name == "#text" {
        return strip(tree.text(node)).is_empty().then(String::new);
    }
    if TOKENS.has(tag) {
        return token(tree, node);
    }
    if ROWS.has(tag) {
        return seq(tree, node);
    }
    match name {
        "semantics" => {
            let shown = children(tree, node).into_iter().find(|c| !matches!(tree.name(*c), "annotation" | "annotation-xml"))?;
            one(tree, shown)
        }
        "msup" | "msub" | "msubsup" => scripts(tree, node),
        "munder" | "mover" | "munderover" => over_under(tree, node),
        "mfrac" => fraction(tree, node),
        "msqrt" => seq(tree, node).map(|inner| format!("\\sqrt{{{inner}}}")),
        "mroot" => root(tree, node),
        "mfenced" => fence(tree, node),
        "mtable" => table(tree, node),
        "mspace" => Some("\\,".into()),
        _ => None,
    }
}
pub fn mathml_tex(tree: &Tree, node: Id) -> Option<String> {
    debug_assert!(tree.kind(node) != Kind::Script);
    one(tree, node).filter(|s| !s.is_empty())
}
