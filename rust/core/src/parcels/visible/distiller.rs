//! `engine.extract.distiller`, the visibility walk. `_VisibleContext` is `Context`.
use super::button_dates::{dated_button, is_picker};
use super::content_buttons::content_button;
use super::drawn_math::drawn_formulas;
use super::drawn_tables::{cell_button, empty_table, filtered_checkbox_row, normalize_div_table, normalize_grid};
use super::odometer::reel_value;
use super::place_open_times::{as_lists, open_time_groups, time_items};
use super::place_schedule_rows::weekday_rows;
use super::result_cards::{display_value, schedule_label};
use super::widget_chrome::orphan_control_label;
use crate::data::distiller::{DIAGRAM_LABELS, DIAGRAM_MIN, DROP, HEADING_TAGS, SVG_NON_RENDERING};
use crate::fail::R;
use crate::joint::code_fields::{is_editor_ancestor, promote_contenteditable};
use crate::joint::collapsed_panels::{Panels, is_furniture};
use crate::joint::drawn_tables::{is_cell, is_table};
use crate::joint::snapshot_collapsed_tables::{collapsed_table, opened_table};
use crate::joint::snapshot_dom::revealable;
use crate::joint::text_leaf::{bare_text, hidden_by_style, only_text, shown_texts, text_shows};
use crate::names::t;
use crate::parcels::{code, options};
use crate::py::{squash, strip};
use crate::tree::{Change, Id, Tree};
use crate::value::V;
use std::collections::{HashMap, HashSet};

fn details_rendered(tree: &Tree, n: Id, deferred_layout: bool) -> bool {
    tree.boxed(n) || deferred_layout || tree.kids(n).iter().any(|c| tree.boxed(*c))
}
/// Text nodes of an SVG, without stylesheets and scripts.
fn drawn_text(tree: &Tree, n: Id, out: &mut Vec<Id>) {
    match tree.tag(n) {
        t::STYLE | t::SCRIPT => {}
        t::TEXT => out.push(n),
        _ => tree.kids(n).iter().for_each(|c| drawn_text(tree, *c, out)),
    }
}
fn diagram(tree: &mut Tree, n: Id) -> Option<Id> {
    let rect = tree.rect(n)?;
    if rect.w < DIAGRAM_MIN[0] || rect.h < DIAGRAM_MIN[1] {
        return None;
    }
    if tree.kids(n).iter().all(|c| SVG_NON_RENDERING.has(tree.tag(*c))) {
        return None;
    }
    let mut texts = vec![];
    drawn_text(tree, n, &mut texts);
    texts.retain(|i| !strip(tree.text(*i)).is_empty());
    let mut seen = HashSet::new();
    let labels: Vec<String> = texts.iter().map(|i| squash(tree.text(*i))).filter(|l| seen.insert(l.clone())).collect();
    if (labels.len() as i64) < DIAGRAM_LABELS {
        return None;
    }
    let line = format!("Diagram text: {}", labels[..labels.len().min(80)].join(" \u{b7} "));
    let own = tree.rect(texts[0]).unwrap_or(rect);
    let text = tree.replace(texts[0], Change { text: Some(line), kids: Some(vec![]), rect: Some(Some(own)), ..Change::default() });
    Some(tree.replace(n, Change { tag: Some("p"), attrs: Some(vec![]), kids: Some(vec![text]), ..Change::default() }))
}
/// A button that names the part of the page it shows and hides.
fn disclosure(tree: &Tree, n: Id, heading: bool, title: bool) -> bool {
    if tree.tag(n) != t::BUTTON {
        return false;
    }
    if !tree.has(n, "aria-expanded") {
        return title;
    }
    heading || tree.walk(n).any(|c| (tree.tag(c) == t::A && !tree.at(c, "href").is_empty()) || HEADING_TAGS.has(tree.tag(c)))
}

/// "Collapse comment: ..." says what the button does, not what the part below is called.
const CONTROL_VERBS: [&str; 5] = ["collapse", "expand", "hide", "show", "toggle"];

/// Whether all the text of a heading stands in one button.
fn button_title(tree: &Tree, heading: Id) -> bool {
    let buttons: Vec<Id> = tree.walk(heading).filter(|n| tree.tag(*n) == t::BUTTON).collect();
    let [button] = buttons[..] else { return false };
    if tree.attr(button, "aria-haspopup").unwrap_or("false") != "false" {
        return false;
    }
    let title = squash(&tree.text_content(button));
    let verb = title.split(' ').next().unwrap_or("").to_lowercase();
    !title.is_empty() && !CONTROL_VERBS.contains(&verb.as_str()) && title == squash(&tree.text_content(heading))
}

#[derive(Clone, Copy, Default)]
pub struct Context<'p> {
    pub panels: Option<&'p Panels>,
    pub reveal: bool,
    pub furniture: bool,
    pub deferred_layout: bool,
    pub heading: bool,
    pub title: bool,
    pub in_link: bool,
    pub in_cell: bool,
    pub in_code: bool,
    pub in_picker: bool,
    pub in_form: bool,
    pub in_feedback_form: bool,
    pub product: bool,
    pub include_images: bool,
    pub trim_labels: bool,
}
impl<'p> Context<'p> {
    pub fn from_value(v: &V, panels: Option<&'p Panels>) -> Context<'p> {
        let b = |k: &str| v.get(k).bool();
        Context {
            panels,
            reveal: b("reveal"),
            furniture: b("furniture"),
            deferred_layout: b("deferred_layout"),
            heading: b("heading"),
            title: b("title"),
            in_link: b("in_link"),
            in_cell: b("in_cell"),
            in_code: b("in_code"),
            in_picker: b("in_picker"),
            in_form: b("in_form"),
            in_feedback_form: b("in_feedback_form"),
            product: b("product"),
            include_images: b("include_images"),
            trim_labels: b("trim_labels"),
        }
    }
}

/// Whether `n` is read with its hidden content, and the node to read.
fn opening(tree: &mut Tree, n: Id, ctx: &Context, panel: bool, furniture: bool) -> (Id, bool) {
    if ctx.reveal || panel {
        return (n, true);
    }
    if tree.tag(n) == t::DETAILS {
        return (n, details_rendered(tree, n, ctx.deferred_layout));
    }
    if tree.tag(n) == t::TABLE {
        if !furniture && let Some(opened) = opened_table(tree, n) {
            return (opened, true);
        }
        return (n, revealable(tree, n) && !(furniture && collapsed_table(tree, n).is_some()));
    }
    (n, revealable(tree, n))
}
/// What one node hands down to its children.
#[allow(clippy::too_many_arguments)]
fn child_context<'p>(tree: &Tree, n: Id, ctx: &Context<'p>, reveal: bool, furniture: bool, deferred_layout: bool, heading: bool, code_editable: bool, feedback_form: bool) -> R<Context<'p>> {
    Ok(Context {
        reveal,
        furniture,
        deferred_layout,
        heading,
        title: ctx.title || (HEADING_TAGS.has(tree.tag(n)) && button_title(tree, n)),
        in_link: ctx.in_link || tree.tag(n) == t::A,
        in_cell: ctx.in_cell || is_cell(tree, n),
        in_code: ctx.in_code || tree.tag(n) == t::PRE || code_editable || is_editor_ancestor(tree, n),
        in_picker: ctx.in_picker || is_picker(tree, n),
        in_form: ctx.in_form || code::is_ordinary_form(tree, n)?,
        in_feedback_form: feedback_form,
        ..*ctx
    })
}
pub fn visible_tree(tree: &mut Tree, mut n: Id, ctx: Context) -> R<(Option<Id>, i64)> {
    let mut panel = false;
    if let Some(body) = ctx.panels.and_then(|p| p.bodies.get(&n)) {
        panel = true;
        match body {
            Some(body) => n = *body,
            None => return Ok((None, 1)),
        }
    }
    if bare_text(tree, n) {
        let kept = text_shows(tree, n, ctx.reveal || panel, ctx.deferred_layout);
        return Ok(if kept { (Some(n), 0) } else { (None, 1) });
    }
    let furniture = ctx.furniture || is_furniture(tree, n);
    let (mut n, mut reveal) = opening(tree, n, &ctx, panel, furniture);
    if let Some(opened) = weekday_rows(tree, n) {
        (n, reveal) = (opened, true);
    }
    let deferred_layout = ctx.deferred_layout || tree.style(n, "content-visibility") == Some("auto");
    let heading = ctx.heading || HEADING_TAGS.has(tree.tag(n));
    if tree.tag(n) == t::SVG {
        return Ok((diagram(tree, n), 1));
    }
    if tree.tag(n) == t::BUTTON && (ctx.in_cell || is_cell(tree, n)) {
        n = cell_button(tree, n);
    }
    let card = content_button(tree, n, ctx.in_code || ctx.in_picker || ctx.in_feedback_form || furniture);
    if card == n {
        n = dated_button(tree, n, ctx.in_picker || ctx.in_code);
    } else if schedule_label(tree, n, ctx.in_link).is_empty() {
        n = card;
    }
    let schedule = schedule_label(tree, n, ctx.in_link);
    let tag = tree.tag(n);
    let semantic = matches!(tag, t::MATH | t::SEMANTICS | t::ANNOTATION | t::INPUT);
    let hidden = hidden_by_style(tree, n);
    if tag == t::TEXTAREA {
        let laid_out = tree.boxed(n) || reveal || deferred_layout;
        if !(hidden && !reveal) && laid_out && code::is_code_textarea(tree, n, ctx.in_form, ctx.in_code)? {
            return Ok((Some(code::promote_textarea(tree, n)?), 0));
        }
        return Ok((None, 1));
    }
    let code_editable = code::is_code_contenteditable(tree, n, ctx.in_form, ctx.in_code)?;
    if !code_editable && code::is_form_contenteditable(tree, n, ctx.in_form)? {
        return Ok((None, 1));
    }
    let keep_button = (!ctx.in_code && disclosure(tree, n, heading, ctx.title)) || !schedule.is_empty();
    if (DROP.has(tag) && !keep_button)
        || filtered_checkbox_row(tree, n)
        || (tag == t::INPUT && tree.attr(n, "type") != Some("checkbox"))
        || (hidden && !reveal && !semantic)
    {
        return Ok((None, 1));
    }
    if !hidden {
        let value = match display_value(tree, n, &schedule, ctx.in_link)? {
            Some(value) => Some(value),
            None => reel_value(tree, n),
        };
        if value.is_some() {
            return Ok((value, 0));
        }
    }
    let skip_options = ctx.in_link || ctx.in_feedback_form;
    if !(hidden || skip_options)
        && let Some(found) = options::explicit_option_group(tree, n, "", ctx.include_images)?
    {
        return Ok((Some(found), 0));
    }
    let feedback_form = ctx.in_feedback_form || (tag == t::FORM && tree.walk(n).any(|c| tree.tag(c) == t::TEXTAREA));
    let subject = if ctx.product && !(skip_options || feedback_form || hidden) { options::with_option_groups(tree, n, ctx.include_images)? } else { n };
    let (subject, moved) = drawn_formulas(tree, subject);
    let none = HashMap::new();
    let (children, removed) = if only_text(tree, subject, ctx.panels.map_or(&none, |p| &p.bodies)) {
        let children = shown_texts(tree, subject, reveal || semantic, deferred_layout);
        let removed = (tree.kids(subject).len() - children.len()) as i64;
        (children, removed)
    } else {
        let inner = child_context(tree, n, &ctx, reveal || semantic, furniture, deferred_layout, heading, code_editable, feedback_form)?;
        let (children, removed) = visible_children(tree, subject, inner, ctx.in_link)?;
        (children, removed + moved)
    };
    if !tree.boxed(n) && children.is_empty() && !reveal && !semantic && !deferred_layout {
        return Ok((None, removed + 1));
    }
    let result = tree.with_kids(n, &children);
    if code_editable {
        return Ok((Some(promote_contenteditable(tree, result)), removed));
    }
    if is_table(tree, result) {
        return Ok(if empty_table(tree, result) { (None, removed + 1) } else { (Some(normalize_grid(tree, result)), removed) });
    }
    Ok((Some(normalize_div_table(tree, result)), removed))
}
fn visible_children(tree: &mut Tree, n: Id, child_ctx: Context, in_link: bool) -> R<(Vec<Id>, i64)> {
    let mut children = vec![];
    let mut removed = 0;
    let groups: HashMap<Id, Vec<String>> = open_time_groups(tree, n, in_link).into_iter().collect();
    let label = if child_ctx.trim_labels { orphan_control_label(tree, n) } else { None };
    for child in tree.kids(n).to_vec() {
        if Some(child) == label {
            removed += 1;
            continue;
        }
        if let Some(times) = groups.get(&child) {
            children.extend(time_items(tree, times, child));
            continue;
        }
        let (kept, count) = visible_tree(tree, child, child_ctx)?;
        removed += count;
        children.extend(kept);
    }
    let children = as_lists(tree, n, children);
    let unique = options::without_duplicate_prices(tree, &children)?;
    let dropped = children.len() as i64 - unique.len() as i64;
    Ok((unique, removed + dropped))
}
