//! `engine.extract.markdown_tex`
use crate::data::markdown_tex::{JOIN, MAX_FORMULA, MAX_INLINE_DOLLARS, SKIP, WRAPPERS};
use crate::joint::markdown_math::is_math_node;
use crate::patterns::markdown_tex::{CLOSE_BRACKET, CLOSE_DOLLARS, CLOSE_PAREN, COMMAND, DELIMITED_1, DOLLAR, DOLLARS_1, OPEN, PROSE_1, PROSE_WORD, SCRIPT};
use crate::py::{chars, digit, index, lines, space, squash, strip};
use crate::re::{Match, Re};
use crate::tree::{Id, Kind, Tree};
use crate::value::V;
use std::collections::HashSet;

pub struct Formula {
    pub start: usize,
    pub end: usize,
    pub source: String,
    pub display: bool,
}
struct Segment {
    child: Id,
    text: String,
    start: usize,
    inline_text: bool,
}
enum Part {
    Node(Id),
    Run(Vec<Segment>),
}

fn record(text: &str, f: &Formula) -> V {
    let at = |b: usize| chars(&text[..b]);
    V::rec("_Formula", vec![("start", at(f.start).into()), ("end", at(f.end).into()), ("source", f.source.as_str().into()), ("display", f.display.into())])
}
fn segment_record(s: &Segment, before: &str) -> V {
    V::rec("_Segment", vec![("child", s.child.into()), ("text", s.text.as_str().into()), ("start", chars(before).into()), ("inline_text", s.inline_text.into())])
}
fn run_record(run: &[Segment]) -> V {
    let text: String = run.iter().map(|s| s.text.as_str()).collect();
    V::List(run.iter().map(|s| segment_record(s, &text[..s.start])).collect())
}
/// A recorded run back in bytes.
fn run_of(v: &V) -> Vec<Segment> {
    let mut offset = 0;
    v.list()
        .iter()
        .map(|s| {
            let text = s.get("text").str().to_string();
            let start = offset;
            offset += text.len();
            Segment { child: s.get("child").node(), text, start, inline_text: s.get("inline_text").bool() }
        })
        .collect()
}
fn formula_of(text: &str, v: &V) -> Formula {
    let at = |name: &str| index(text, v.get(name).int() as usize);
    Formula { start: at("start"), end: at("end"), source: v.get("source").str().into(), display: v.get("display").bool() }
}

pub(super) fn call(t: &mut Tree, name: &str, a: &V) -> Option<V> {
    let node = || a.get("node").node();
    let inside = || a.get("inside").str();
    let found = |text: &str, f: Option<Formula>| f.map_or(V::None, |f| record(text, &f));
    Some(match name {
        "_clearly_tex" => clearly_tex(inside()).into(),
        "_prose" => prose(inside()).into(),
        "_display_source" => display_source(a.get("source").str()).into(),
        "_dollars" | "_double_dollars" | "_environment" | "_delimited" => {
            let text = a.get("text").str();
            let opener = a.get("opener");
            let at = match opener {
                V::Rec(..) => index(text, opener.get("start").int() as usize),
                other => index(text, other.int() as usize),
            };
            let opener = OPEN.search_from(text, at)?;
            let parse = match name {
                "_dollars" => dollars,
                "_double_dollars" => double_dollars,
                "_environment" => environment,
                _ => delimited,
            };
            found(text, parse(text, &opener))
        }
        "find_formulas" => {
            let text = a.get("text").str();
            V::List(find_formulas(text).iter().map(|f| record(text, f)).collect())
        }
        "_flat" => flat(t, node()).into(),
        "_runs" => V::List(
            runs(t, &a.get("children").nodes())
                .into_iter()
                .map(|p| match p {
                    Part::Node(n) => n.into(),
                    Part::Run(run) => run_record(&run),
                })
                .collect(),
        ),
        "_formula_node" => {
            let f = a.get("formula");
            formula_node(t, &Formula { start: 0, end: 0, source: f.get("source").str().into(), display: f.get("display").bool() }).into()
        }
        "_usable" => {
            let run = run_of(a.get("run"));
            let text: String = run.iter().map(|s| s.text.as_str()).collect();
            usable(&formula_of(&text, a.get("formula")), &run).into()
        }
        "_slice" => {
            let run = run_of(a.get("run"));
            let text: String = run.iter().map(|s| s.text.as_str()).collect();
            let at = |name: &str| index(&text, a.get(name).int() as usize);
            slice(t, &run, at("start"), at("end")).into()
        }
        "_rewrite_run" => rewrite_run(t, &run_of(a.get("run"))).into(),
        "_holders" => V::Set(holders(t, a.get("root").node()).into_iter().map(V::Node).collect()),
        "_mark" => {
            let root = node();
            let held = holders(t, root);
            mark(t, root, &held).into()
        }
        "mark_tex" => mark_tex(t, a.get("root").node()).into(),
        _ => return None,
    })
}

fn clearly_tex(inside: &str) -> bool {
    COMMAND.is(inside) || SCRIPT.is(inside)
}
fn prose(inside: &str) -> bool {
    !PROSE_1.is(inside) && PROSE_WORD.each(inside).len() >= 2
}
fn display_source(source: &str) -> String {
    lines(source).into_iter().map(strip).filter(|l| !l.is_empty()).collect::<Vec<_>>().join("\n")
}
/// The byte where the text ends that begins at `start` and has at most `n` characters.
fn reach(text: &str, start: usize, n: i64) -> usize {
    text[start..].char_indices().nth(n as usize).map_or(text.len(), |(at, _)| start + at)
}
fn close<'t>(text: &'t str, start: usize, pattern: &Re) -> Option<Match<'t>> {
    pattern.search_from(&text[..reach(text, start, MAX_FORMULA)], start)
}
fn next_is(text: &str, at: usize, test: impl Fn(char) -> bool) -> bool {
    text[at..].chars().next().is_some_and(test)
}
fn dollars(text: &str, opener: &Match) -> Option<Formula> {
    let start = opener.end();
    if !text[start..].chars().next().is_some_and(|c| !space(c)) {
        return None;
    }
    let closer = DOLLAR.search_from(&text[..reach(text, start, MAX_INLINE_DOLLARS)], start)?;
    let inside = &text[start..closer.start()];
    let spaced = text[..closer.start()].chars().next_back().is_some_and(space) && !DOLLARS_1.is(inside);
    if spaced || next_is(text, closer.end(), digit) || !clearly_tex(inside) {
        return None;
    }
    let mut source = squash(inside);
    if inside.chars().next_back().is_some_and(space) {
        source.push(' ');
    }
    Some(Formula { start: opener.start(), end: closer.end(), source, display: false })
}
fn double_dollars(text: &str, opener: &Match) -> Option<Formula> {
    if text[..opener.start()].ends_with('$') || text[opener.end()..].starts_with('$') {
        return None;
    }
    let closer = close(text, opener.end(), &CLOSE_DOLLARS)?;
    if text[closer.end()..].starts_with('$') {
        return None;
    }
    let inside = &text[opener.end()..closer.start()];
    if strip(inside).is_empty() || prose(inside) {
        return None;
    }
    Some(Formula { start: opener.start(), end: closer.end(), source: display_source(inside), display: true })
}
fn environment(text: &str, opener: &Match) -> Option<Formula> {
    let name = opener.at(2);
    let needle = format!("\\end{{{name}}}");
    let within = &text[..reach(text, opener.end(), MAX_FORMULA)];
    let start = opener.end() + within[opener.end()..].find(&needle)?;
    let end = start + needle.len();
    let inside = &text[opener.end()..start];
    if strip(inside).is_empty() {
        return None;
    }
    let whole = if WRAPPERS.contains(&name) { inside } else { &text[opener.start()..end] };
    Some(Formula { start: opener.start(), end, source: display_source(whole), display: true })
}
fn delimited(text: &str, opener: &Match) -> Option<Formula> {
    let kind = opener.at(1);
    if kind == "$" {
        return dollars(text, opener);
    }
    if kind == "$$" {
        return double_dollars(text, opener);
    }
    if kind.starts_with("\\begin") {
        return environment(text, opener);
    }
    let inline = kind == "\\(";
    let closer = close(text, opener.end(), if inline { &CLOSE_PAREN } else { &CLOSE_BRACKET })?;
    let inside = &text[opener.end()..closer.start()];
    if strip(inside).is_empty() {
        return None;
    }
    if DELIMITED_1.whole(inside).is_some() && next_is(text, closer.end(), |c| matches!(c, '+' | '*' | '?' | '{')) {
        return None;
    }
    let source = if inline { squash(inside) } else { display_source(inside) };
    Some(Formula { start: opener.start(), end: closer.end(), source, display: !inline })
}
/// The formulas written with explicit delimiters, left to right, never overlapping.
pub fn find_formulas(text: &str) -> Vec<Formula> {
    let mut found = Vec::new();
    let mut position = 0;
    while let Some(opener) = OPEN.search_from(text, position) {
        match delimited(text, &opener) {
            Some(formula) => {
                position = formula.end;
                found.push(formula);
            }
            None => position = opener.end(),
        }
    }
    found
}
/// The text of a plain inline subtree, or None when it holds anything else.
fn flat(tree: &Tree, node: Id) -> Option<String> {
    let mut out = String::new();
    flat_into(tree, node, &mut out).then_some(out)
}
fn flat_into(tree: &Tree, node: Id, out: &mut String) -> bool {
    let name = tree.name(node);
    if name == "#text" {
        out.push_str(tree.text(node));
        return tree.kind(node) != Kind::Script;
    }
    if name == "br" {
        out.push('\n');
        return true;
    }
    if !JOIN.has(tree.tag(node)) {
        return false;
    }
    let start = out.len();
    if !tree.kids(node).iter().all(|c| flat_into(tree, *c, out)) {
        return false;
    }
    if matches!(name, "em" | "i") && out.len() > start {
        out.insert(start, '_');
        out.push('_');
    }
    true
}
fn runs(tree: &Tree, children: &[Id]) -> Vec<Part> {
    let (mut out, mut run, mut offset) = (Vec::new(), Vec::new(), 0);
    for &child in children {
        let Some(text) = flat(tree, child) else {
            if !run.is_empty() {
                out.push(Part::Run(std::mem::take(&mut run)));
                offset = 0;
            }
            out.push(Part::Node(child));
            continue;
        };
        let length = text.len();
        run.push(Segment { child, text, start: offset, inline_text: tree.name(child) == "#text" });
        offset += length;
    }
    if !run.is_empty() {
        out.push(Part::Run(run));
    }
    out
}
fn formula_node(tree: &mut Tree, formula: &Formula) -> Id {
    let mut attrs = vec![("data-tex", formula.source.as_str())];
    if formula.display {
        attrs.push(("display", "block"));
    }
    tree.make(Kind::Inline, "span", "", &attrs, &[])
}
fn usable(formula: &Formula, run: &[Segment]) -> bool {
    let first = run.iter().rposition(|s| s.start <= formula.start);
    let last = run.iter().rposition(|s| s.start < formula.end);
    let (Some(a), Some(b)) = (first, last) else { return false };
    let (first, last) = (&run[a], &run[b]);
    if a == b {
        return first.inline_text;
    }
    let cut_start = first.start < formula.start && !first.inline_text;
    let cut_end = last.start + last.text.len() > formula.end && !last.inline_text;
    !(cut_start || cut_end)
}
fn slice(tree: &mut Tree, run: &[Segment], start: usize, end: usize) -> Vec<Id> {
    let mut out = Vec::new();
    for segment in run {
        let (low, high) = (segment.start, segment.start + segment.text.len());
        if high <= start || low >= end || (low == high && !(start <= low && low < end)) {
            continue;
        }
        if segment.inline_text && (low < start || high > end) {
            let piece = &segment.text[start.max(low) - low..end.min(high) - low];
            if !piece.is_empty() {
                out.push(tree.text_node(Kind::Inline, piece, None));
            }
        } else {
            out.push(segment.child);
        }
    }
    out
}
fn rewrite_run(tree: &mut Tree, run: &[Segment]) -> Option<Vec<Id>> {
    let text: String = run.iter().map(|s| s.text.as_str()).collect();
    let formulas: Vec<Formula> = find_formulas(&text).into_iter().filter(|f| usable(f, run)).collect();
    if formulas.is_empty() {
        return None;
    }
    let mut out = Vec::new();
    let mut position = 0;
    for formula in &formulas {
        out.extend(slice(tree, run, position, formula.start));
        out.push(formula_node(tree, formula));
        position = formula.end;
    }
    out.extend(slice(tree, run, position, text.len()));
    Some(out)
}
/// The nodes with "$" or a backslash in their own text or below it.
fn holders(tree: &Tree, root: Id) -> HashSet<Id> {
    let mut order = vec![root];
    let mut at = 0;
    while at < order.len() {
        order.extend_from_slice(tree.kids(order[at]));
        at += 1;
    }
    let mut found = HashSet::new();
    for &node in order.iter().rev() {
        if tree.text(node).contains(['$', '\\']) || (!found.is_empty() && tree.kids(node).iter().any(|c| found.contains(c))) {
            found.insert(node);
        }
    }
    found
}
fn mark(tree: &mut Tree, node: Id, holders: &HashSet<Id>) -> Id {
    if tree.kids(node).is_empty() || !holders.contains(&node) || SKIP.has(tree.tag(node)) || is_math_node(tree, node) {
        return node;
    }
    let before = tree.kids(node).to_vec();
    let mut rebuilt = Vec::with_capacity(before.len());
    let mut changed = false;
    for part in runs(tree, &before) {
        match part {
            Part::Node(n) => rebuilt.push(n),
            Part::Run(run) => match rewrite_run(tree, &run) {
                Some(nodes) => {
                    changed = true;
                    rebuilt.extend(nodes);
                }
                None => rebuilt.extend(run.iter().map(|s| s.child)),
            },
        }
    }
    let children: Vec<Id> = rebuilt.into_iter().map(|c| mark(tree, c, holders)).collect();
    if !changed && children == before {
        return node;
    }
    tree.replace(node, crate::tree::Change { kids: Some(children), ..Default::default() })
}
/// `root` with each formula written in page text as a math node; code is untouched.
pub fn mark_tex(tree: &mut Tree, root: Id) -> Id {
    let held = holders(tree, root);
    mark(tree, root, &held)
}
