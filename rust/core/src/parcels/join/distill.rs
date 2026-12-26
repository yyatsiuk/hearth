//! `engine.extract.distiller.distill`: from the page's tree to the content that becomes Markdown.
use super::stages::{ask, content, content_tree, links, page as page_value, prune, prune_or_drop, texts, turn};
use crate::fail::R;
use crate::joint::collapsed_panels::Panels;
use crate::joint::markdown_headings::document_page;
use crate::joint::page_share::{shown_chars, story_kept};
use crate::page::{Options, Page};
use crate::tree::{Change, Id, Kind, Tree};
use crate::url::Cleaner;
use crate::value::V;

/// `DistillResult`, with the fields of its `ContentTree`.
#[derive(Clone, Debug)]
pub struct Distilled {
    pub root: Id,
    pub base: String,
    pub diagrams: Vec<(String, String)>,
    pub main_confidence: f64,
    pub removed_blocks: i64,
    pub warnings: Vec<String>,
    pub links: Vec<String>,
    /// Other pages the site appended below this one, removed.
    pub appended_pages: i64,
    /// Words of the copies left out, and of equal neighbours kept.
    pub dropped_words: i64,
    pub series_words: i64,
}
impl Distilled {
    pub fn tree(&self) -> V {
        content_tree(self.root, &self.base, &self.diagrams)
    }
}
impl From<Distilled> for V {
    fn from(d: Distilled) -> V {
        V::rec("DistillResult", vec![
            ("tree", d.tree()), ("main_confidence", if d.main_confidence == 0.0 { 0i64.into() } else { d.main_confidence.into() }), ("removed_blocks", d.removed_blocks.into()),
            ("warnings", d.warnings.into()), ("links", d.links.into()), ("appended_pages", d.appended_pages.into()),
            ("dropped_words", d.dropped_words.into()), ("series_words", d.series_words.into()),
        ])
    }
}
impl From<&V> for Distilled {
    fn from(v: &V) -> Distilled {
        let tree = v.get("tree");
        Distilled {
            root: tree.get("root").node(),
            base: tree.get("base_url").str().into(),
            diagrams: tree.get("diagrams").pairs().into_iter().map(|(k, v)| (k.into(), v.into())).collect(),
            main_confidence: v.get("main_confidence").float(),
            removed_blocks: v.get("removed_blocks").int(),
            warnings: texts(v.get("warnings")),
            links: texts(v.get("links")),
            appended_pages: v.get("appended_pages").int(),
            dropped_words: v.get("dropped_words").int(),
            series_words: v.get("series_words").int(),
        }
    }
}

/// `_visible_tree(root, _VisibleContext(panels=..., product=..., include_images=..., trim_labels=...))`
fn visible_tree(t: &mut Tree, root: Id, panels: &Panels, product: bool, options: Options) -> R<(Option<Id>, i64)> {
    let no = || V::Bool(false);
    let context = V::rec("_VisibleContext", vec![
        ("panels", panels.clone().into()), ("reveal", no()), ("furniture", no()), ("deferred_layout", no()), ("heading", no()), ("title", no()), ("in_link", no()),
        ("in_cell", no()), ("in_code", no()), ("in_picker", no()), ("in_form", no()), ("in_feedback_form", no()), ("product", product.into()),
        ("include_images", options.images.into()), ("trim_labels", (!options.full).into()),
    ]);
    prune_or_drop(t, "visible: distiller.visible_tree", vec![("node", root.into()), ("ctx", context)])
}
fn or_body(t: &mut Tree, root: Option<Id>) -> Id {
    root.unwrap_or_else(|| t.element(Kind::Dom, "body", &[]))
}
/// What the site put around the content, before the main part is chosen.
fn prune_surroundings(t: &mut Tree, root: Id, page: &Page, base: &str) -> R<(Id, i64, i64)> {
    let about = || vec![("snapshot", page_value(page)), ("base", base.into())];
    let (root, appended) = prune(t, "chrome: appended_pages.prune_appended_pages", root, vec![])?;
    let landmark = ask(t, "chrome: main_table.table_landmark", vec![("root", root.into())])?;
    let flow = V::rec("_Flow", vec![("state", "outside".into()), ("rect", V::None)]);
    let given = vec![("node", root.into()), ("snapshot", page_value(page)), ("table_aside", landmark), ("flow", flow)];
    let (left, chrome) = prune_or_drop(t, "chrome: distiller.prune_chrome", given)?;
    let root = or_body(t, left);
    let given = vec![("node", root.into()), ("base", base.into()), ("seen", V::Set(vec![]))];
    let (left, details) = prune_or_drop(t, "chrome: distiller.deduplicate_details", given)?;
    let root = or_body(t, left);
    let (root, stories) = prune(t, "chrome: story_lists.prune_story_lists", root, about())?;
    let (root, sides) = prune(t, "chrome: side_lists.prune_side_lists", root, about())?;
    Ok((root, appended, appended + chrome + details + stories + sides))
}
/// `_prune_after_story` and the three stages before it.
fn prune_article(t: &mut Tree, selected: Id, page: &Page, base: &str) -> R<(Id, i64)> {
    let snapshot = || ("snapshot", page_value(page));
    let (selected, chrome) = prune(t, "article: page_chrome.prune_page_chrome", selected, vec![snapshot()])?;
    let (selected, article) = prune(t, "article: article_chrome.prune_article_chrome", selected, vec![snapshot(), ("base", base.into())])?;
    let (selected, captions) = prune(t, "repeats: gallery_captions.prune_gallery_captions", selected, vec![])?;
    let (selected, tail) = prune(t, "article: article_tail.prune_article_tail", selected, vec![snapshot()])?;
    let (selected, paid) = prune(t, "article: promoted_links.prune_promoted_links", selected, vec![("page_url", page.final_url.as_str().into())])?;
    Ok((selected, chrome + article + captions + tail + paid))
}
/// Product pages: empty sections, repeated blocks, summaries and grids. Gives the names of the empty sections too.
fn arrange_product(t: &mut Tree, selected: Id, base: &str, declared: bool) -> R<(Id, i64, Vec<String>)> {
    let kept = ask(t, "grids: product_sections.prune_empty_product_sections", vec![("root", selected.into())])?;
    let (selected, empty) = (kept.list()[0].node(), texts(&kept.list()[1]));
    let (selected, count) = prune(t, "grids: duplicate_blocks.deduplicate_blocks", selected, vec![])?;
    let selected = turn(t, "grids: product_summaries.place_product_summaries", "root", selected, vec![])?;
    let rest = vec![("base_url", base.into()), ("declared", declared.into())];
    let selected = turn(t, "grids: product_grids.reorder_and_cap_product_grids", "root", selected, rest)?;
    Ok((selected, count, empty))
}
struct Normalized {
    root: Id,
    blocks: i64,
    dropped_words: i64,
    series_words: i64,
}
/// `_normalized`
fn normalized(t: &mut Tree, selected: Id, options: Options, product: bool) -> R<Normalized> {
    let no = || V::Bool(false);
    let rest = vec![("in_pre", no()), ("in_inline", no()), ("highlighter", no())];
    let selected = turn(t, "code: code_blocks.normalize_code_blocks", "node", selected, rest)?;
    const ROWS: &str = "content: key_value_rows.normalize_key_value_rows";
    if options.full {
        let root = turn(t, ROWS, "node", selected, vec![("product", no())])?;
        return Ok(Normalized { root, blocks: 0, dropped_words: 0, series_words: 0 });
    }
    let (selected, removed) = prune(t, "article: page_controls.prune_page_controls", selected, vec![])?;
    // After code is recognised, so a repeated line of code is never taken for a copy.
    let unique = super::super::repeats::repeated_blocks::drop_repeated_blocks(t, selected);
    let root = turn(t, ROWS, "node", unique.root, vec![("product", product.into())])?;
    Ok(Normalized { root, blocks: unique.blocks as i64 + removed, dropped_words: unique.dropped_words as i64, series_words: unique.series_words as i64 })
}

pub fn distill(t: &mut Tree, page: &Page, options: Options, include_selections: bool) -> R<Distilled> {
    let main = !options.full;
    let clean = &mut Cleaner::default();
    let base = ask(t, "content: distiller.base", vec![("root", page.root.into()), ("url", page.final_url.as_str().into())])?.str().to_string();
    let links = links(t, page.root, &base, clean)?;
    // Choose content only after hidden and noncontent subtrees have been removed.
    let declared = ask(t, "grids: product_grids.product_identity", vec![("snapshot", page_value(page))])?;
    let product = !declared.is_none();
    let given = vec![
        ("root", page.root.into()), ("base", base.as_str().into()), ("page", page.final_url.as_str().into()),
        ("include_images", options.images.into()), ("product", product.into()),
    ];
    let panels = Panels::from(&ask(t, "panels: collapsed_panels.reading_panels", given)?);
    let (seen, mut removed) = visible_tree(t, page.root, &panels, product, options)?;
    let shown = or_body(t, seen);
    let summary = |t: &mut Tree, root: Id| ask(t, "visible: drawn_tables.citation_summary", vec![("root", root.into())]).map(|v| v.opt_node());
    let cited = if main { summary(t, shown)? } else { None };
    let rest = vec![("base", base.as_str().into()), ("images", options.images.into())];
    let mut root = turn(t, "visible: result_cards.bind_result_cards", "root", shown, rest)?;
    let (mut appended, mut confidence, mut empty) = (0, 1.0, vec![]);
    if main {
        let count;
        (root, appended, count) = prune_surroundings(t, root, page, &base)?;
        removed += count;
        let given = vec![("root", root.into()), ("url", page.final_url.as_str().into())];
        let chosen = ask(t, "chrome: distiller.select_main", given)?;
        confidence = chosen.list()[1].float();
        let (left, count) = prune_article(t, chosen.list()[0].node(), page, &base)?;
        (root, removed) = (left, removed + count);
        if product {
            let count;
            (root, count, empty) = arrange_product(t, root, &base, declared.opt_str() == Some("metadata"))?;
            removed += count;
        }
        if let Some(cited) = cited
            && summary(t, root)?.is_none()
        {
            let kids = t.kids(root).iter().copied().chain([cited]).collect();
            root = t.replace(root, Change { kids: Some(kids), ..Change::default() });
        }
    }
    let (before, remaining) = (shown_chars(t, page.root, true), shown_chars(t, root, false));
    let mut warnings = vec![];
    if before > 0 && (remaining as f64) < before as f64 * 0.25 && !story_kept(t, shown, root) {
        warnings.push("distill_low_confidence".to_string());
    }
    warnings.extend(panels.tab_warnings.iter().cloned());
    warnings.extend(panels.warning(&empty));
    if include_selections {
        root = ask(t, "options: selection_selected.with_selected_state", vec![("snapshot", page_value(page)), ("retained", root.into())])?.node();
    }
    let rows = normalized(t, root, options, product)?;
    let address = document_page(&page.final_url)?;
    let root = turn(t, "content: inline_text.spaced", "node", rows.root, vec![("in_code", false.into())])?;
    let root = turn(t, "content: time_dates.with_stated_days", "node", root, vec![("skip", false.into())])?;
    Ok(Distilled {
        root: content(t, root, &base, &address, clean)?,
        base,
        diagrams: page.diagrams.clone(),
        main_confidence: confidence,
        removed_blocks: removed + rows.blocks,
        warnings,
        links,
        appended_pages: appended,
        dropped_words: rows.dropped_words,
        series_words: rows.series_words,
    })
}
