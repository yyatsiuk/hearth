//! The bench's way into the joint pieces: a recorded case in, the answer out. Parcels have the same function.
use super::*;
use crate::fail::R;
use crate::page::{Doc, Page};
use crate::py;
use crate::tree::{Id, Tree};
use crate::value::V;
use std::collections::HashMap;

/// `Ok(value.into())`, for a function that always answers.
fn ok(v: impl Into<V>) -> Option<R<V>> {
    Some(Ok(v.into()))
}
fn maybe<T: Into<V>>(v: R<T>) -> Option<R<V>> {
    Some(v.map(Into::into))
}
fn matches(found: Vec<crate::re::Match>) -> V {
    let one = |m: crate::re::Match| {
        let spans: Vec<V> = (0..m.len()).map(|i| m.span(i).map_or(V::from((-1i64, -1i64)), |(a, b)| V::from((py::index(m.text, a), py::index(m.text, b))))).collect();
        V::rec("Match", vec![("spans", V::List(spans)), ("string", m.text.into())])
    };
    V::List(found.into_iter().map(one).collect())
}
fn texts(v: &V) -> Vec<String> {
    v.strs().iter().map(|s| s.to_string()).collect()
}

pub fn core(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let n = |k: &str| a.get(k).node();
    let s = |k: &str| a.get(k).str();
    let b = |k: &str| a.get(k).bool();
    use config_connected_browser_catalog as shops;
    match name {
        "text_leaf.bare_text" => ok(text_leaf::bare_text(t, n("node"))),
        "text_leaf.only_text" => {
            let V::Map(named) = a.get("named") else { panic!("named") };
            let named: HashMap<Id, ()> = named.iter().filter_map(|x| Some((x.0.opt_node()?, ()))).collect();
            ok(text_leaf::only_text(t, n("node"), &named))
        }
        "text_leaf.shown_texts" => ok(text_leaf::shown_texts(t, n("node"), b("reveal"), b("deferred_layout"))),
        "text_leaf.hidden_by_style" => ok(text_leaf::hidden_by_style(t, n("node"))),
        "text_leaf.text_shows" => ok(text_leaf::text_shows(t, n("node"), b("reveal"), b("deferred_layout"))),
        "snapshot_collapsed_tables.collapsed_table" => {
            let made = snapshot_collapsed_tables::collapsed_table(t, n("node"));
            ok(made.map(|(control, zone)| V::rec("CollapsedTable", vec![("control", control.into()), ("zone", zone.into())])))
        }
        "snapshot_collapsed_tables.opened_table" => ok(snapshot_collapsed_tables::opened_table(t, n("node"))),
        "snapshot_collapsed_tables.text" => ok(snapshot_collapsed_tables::text(t, n("node"))),
        "snapshot_collapsed_tables.hidden" => ok(snapshot_collapsed_tables::hidden(t, n("node"), b("laid_out"))),
        "snapshot_collapsed_tables.ids" => ok(V::Set(snapshot_collapsed_tables::ids(t, n("table")).into_iter().map(V::from).collect())),
        "snapshot_collapsed_tables.descendants" => ok(snapshot_collapsed_tables::descendants(t, n("zone"))),
        "snapshot_collapsed_tables.closed_control" => {
            let inside = a.get("inside").strs().into_iter().collect();
            ok(snapshot_collapsed_tables::closed_control(t, n("node"), &inside, b("laid_out")))
        }
        "snapshot_collapsed_tables.without" => ok(snapshot_collapsed_tables::without(t, n("node"), n("target"))),
        "snapshot_collapsed_tables.rows" => ok(snapshot_collapsed_tables::rows(t, n("table"), b("laid_out"))),
        "snapshot_dom.text_content" | "content.plain" => ok(t.text_content(n("node"))),
        "snapshot_dom.with_children" => ok(t.with_kids(n("node"), &a.get("children").nodes())),
        "snapshot_dom.flat_text" => ok(snapshot_dom::flat_text(t, n("root"))),
        "snapshot_dom.too_deep" => ok(snapshot_dom::too_deep(t, n("root"))),
        "snapshot_dom.flatten_dom" => ok(snapshot_dom::flatten_dom(t, n("root"))),
        "snapshot_dom.revealable" => ok(snapshot_dom::revealable(t, n("node"))),
        "snapshot_page.walk" => ok(t.all(n("node"))),
        "snapshot_page.subtree_stats" => {
            let s = t.stats(n("node"));
            let held = [("chars", s.chars), ("leading", s.leading), ("trailing", s.trailing), ("anchors", s.anchors), ("anchor_chars", s.anchor_chars), ("nodes", s.nodes)];
            ok(V::rec("SubtreeStats", held.map(|(k, v)| (k, v.into())).to_vec()))
        }
        "page_share.shown_chars" => ok(page_share::shown_chars(t, n("node"), b("boxed"))),
        "page_share.link_chars" => ok(page_share::link_chars(t, n("node"))),
        "page_share.story_kept" => ok(page_share::story_kept(t, n("shown"), n("selected"))),
        "content.content_units" => ok(py::units(s("text"))),
        "content.readable_text" => ok(content::readable_text(t, n("node"))),
        "text_links.clean_url" => maybe(text_links::clean_url(s("value"), s("base"))),
        "text_links.home_landing" => maybe(text_links::home_landing(s("requested"), s("final"))),
        "text_urls.without_tracking" => ok(s("query").split('&').filter(|p| !crate::url::is_tracking(p)).collect::<Vec<_>>().join("&")),
        "text_urls.route_fragment" => ok(text_urls::route_fragment(s("fragment"))),
        "text_urls.tracking" => ok(crate::url::is_tracking(s("part"))),
        "text_urls.normalize_url" => maybe(text_urls::normalize_url(s("url"), b("keep_query"), b("keep_route")).map(|u| u.map_or(V::Raise("ValueError".into()), V::Str))),
        "text_markdown_cells.cells" => ok(text_markdown_cells::cells(s("row"))),
        "config_connected_browser_catalog.shop_layout" => ok(shops::shop_layout(s("origin"))),
        "config_connected_browser_catalog.place_markers" => ok(shops::place_markers(s("layout")).to_vec()),
        "config_connected_browser_catalog.product_target" => ok(shops::product_target(s("origin"), s("layout"), s("url"))),
        "config_connected_browser_catalog.public_shop" => maybe(shops::public_shop(s("url"))),
        "config_connected_browser_catalog.public_product" => maybe(shops::public_product(s("url"), s("layout"))),
        "config_connected_browser_catalog.public_listing" => maybe(shops::public_listing(s("url"), s("layout"))),
        "config_connected_browser_catalog.place_listing" => maybe(shops::place_listing(s("url"), s("layout"))),
        _ => None,
    }
}

pub fn shared(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let n = |k: &str| a.get(k).node();
    let s = |k: &str| a.get(k).str();
    match name {
        "archive_wayback.snapshot_of" => maybe(archive_wayback::snapshot_of(s("url")).map(|x| x.map(|x| V::rec("Snapshot", vec![("timestamp", x.timestamp.into()), ("original", x.original.into())])))),
        "detect_subscription.skipped" => {
            let names = a.get("skip").strs();
            ok(detect_subscription::skipped(t, n("node"), |tag| names.contains(&t.name_of(tag))))
        }
        "article_body.element_names" => ok(article_body::element_names(t, n("node"))),
        "article_body.is_article_body" => ok(article_body::is_article_body(t, n("node"))),
        "article_body.declares_article" => ok(article_body::declares_article(t, n("root"))),
        "article_body.is_archive" => ok(article_body::is_archive(t, n("root"))),
        "code_diff.is_section_list" => ok(code_diff::is_section_list(t, n("node"))),
        "code_diff.is_code_heading" => ok(code_diff::is_code_heading(t, n("node"))),
        "code_fields.language_from_attrs" => {
            let held = a.get("attrs").pairs();
            let made = t.make(crate::tree::Kind::Dom, "div", "", &held, &[]);
            ok(code_fields::language_from_attrs(t, made))
        }
        "code_fields.is_editor_ancestor" => ok(code_fields::is_editor_ancestor(t, n("node"))),
        "code_fields.promote_contenteditable" => ok(code_fields::promote_contenteditable(t, n("node"))),
        "collapsed_panels.chrome" => ok(collapsed_panels::chrome(t, n("node"))),
        "collapsed_panels.is_furniture" => ok(collapsed_panels::is_furniture(t, n("node"))),
        "collapsed_panels.missing_names" => ok(collapsed_panels::missing_names(&texts(a.get("names")))),
        "collapsed_panels.Panels.warning" => ok(collapsed_panels::Panels::from(a.get("self")).warning(&texts(a.get("empty_sections")))),
        "drawn_tables.is_table" => ok(drawn_tables::is_table(t, n("node"))),
        "drawn_tables.is_row" => ok(drawn_tables::is_row(t, n("node"))),
        "drawn_tables.is_cell" => ok(drawn_tables::is_cell(t, n("node"))),
        "drawn_tables.own_hidden" => ok(drawn_tables::own_hidden(t, n("node"))),
        "drawn_tables.parts" => ok(drawn_tables::parts(t, n("root"), a.get("rows").bool())),
        "drawn_tables.table_rows" => ok(drawn_tables::table_rows(t, n("table"))),
        "drawn_tables.row_cells" => ok(drawn_tables::row_cells(t, n("row"))),
        "drawn_tables.header_row" => ok(drawn_tables::header_row(t, n("row"))),
        "drawn_tables.indexed_window_row" => ok(drawn_tables::indexed_window_row(t, n("row"))),
        "markdown_headings.page_address" => maybe(markdown_headings::page_address(s("url"))),
        "markdown_headings.document_page" => maybe(markdown_headings::document_page(s("url"))),
        "markdown_math.is_math_node" => ok(markdown_math::is_math_node(t, n("node"))),
        "markdown_math.inline_math" => ok(markdown_math::inline_math(s("source"))),
        "markdown_math.is_equation_table" => ok(markdown_math::is_equation_table(t, n("node"))),
        "page_completeness.promises_text" => ok(page_completeness::promises_text(s("name"))),
        "page_completeness.visible" => ok(page_completeness::visible(t, n("root"))),
        "place_own_words.has_marker" => ok(place_own_words::has_marker(s("text"))),
        "product_data.objects" => ok(product_data::objects(&a.get("value").into()).into_iter().cloned().collect::<Vec<_>>()),
        "product_data.scalar" => ok(json::J::from(a.get("value")).scalar()),
        "product_data.elements" => ok(product_data::elements(t, n("root"))),
        "product_data.property" => ok(product_data::property(t, n("node"))),
        "product_data.micro_item" => ok(product_data::micro_item(t, n("root"))),
        "product_price.money" => ok(product_price::money(s("text"))),
        "product_price.declared_money" => ok(product_price::declared_money(s("text"))),
        "product_price.different" => ok(product_price::different(&a.get("left").into(), &a.get("right").into())),
        "product_reading.literal" => ok(product_reading::literal(s("value"), a.get("limit").int() as usize)),
        "product_text_price.amounts" => ok(product_text_price::amounts(s("text"))),
        "product_text_price.shows_price" => ok(product_text_price::shows_price(s("text"))),
        "product_text_price.main_heading" => ok(product_text_price::main_heading(t, n("root"), &a.get("named").nodes())),
        "product_text_price.elements" => ok(t.all(n("root"))),
        "selection_controls.role" => ok(selection_controls::role(t, n("node"))),
        "selection_controls.hidden" => ok(selection_controls::hidden(t, n("node"))),
        "selection_controls.visible" => ok(selection_controls::visible(t, n("node"))),
        "story_lists.title" => ok(story_lists::title(t, n("root"), &Page::from(a.get("snapshot")).title)),
        "story_lists.site" => maybe(story_lists::site(s("url"))),
        "story_lists.same_site" => maybe(story_lists::same_site(s("first"), s("second"))),
        "story_lists.may_contain_replies" => ok(story_lists::may_contain_replies(t, n("node"))),
        "story_lists.is_inline" => ok(story_lists::is_inline(t, n("node"))),
        "story_lists.run_prose" => ok(story_lists::run_prose(t, &a.get("run").nodes())),
        "story_lists.prose" => ok(story_lists::prose(t, n("node"), &a.get("skip").list().iter().filter_map(V::opt_node).collect())),
        "story_lists.prose_chars" => ok(story_lists::prose_chars(t, n("node"))),
        "structured_data.schema_types" => ok(structured_data::schema_types(&a.get("value").into())),
        "structured_data.ld_items" => ok(structured_data::ld_items(&a.get("data").into()).into_iter().cloned().collect::<Vec<_>>()),
        "structured_data.ld_documents" => maybe(structured_data::ld_documents(a.get("texts").strs())),
        "time_text.date_free" => ok(time_text::date_free(s("text"))),
        "widgets.clean" => ok(widgets::clean(s("text"))),
        "widgets.index" => {
            // Python's dict keeps the order of the markers; the table itself is only ever asked by key.
            let made = widgets::index(a.get("markers").strs());
            let mut firsts: Vec<String> = vec![];
            for marker in a.get("markers").strs().into_iter().map(widgets::words).filter(|m| !m.is_empty()) {
                if !firsts.contains(&marker[0]) {
                    firsts.push(marker[0].clone());
                }
            }
            ok(V::Map(firsts.into_iter().map(|f| (f.as_str().into(), made[&f].clone().into())).collect()))
        }
        "widgets.values" => ok(widgets::values(t, n("node"))),
        "widgets.marked" => {
            let V::Map(held) = a.get("markers") else { panic!("markers") };
            let markers = held.iter().map(|(k, v)| (k.str().to_string(), v.list().iter().map(texts).collect())).collect();
            let options = a.get("options").strs();
            ok(widgets::marked(t, n("node"), &markers, |w| options.contains(&w)))
        }
        "widgets.worded" => ok(widgets::worded(t, n("node"))),
        "widgets.Texts.get" | "widgets.Texts._read" => ok(widgets::Texts::default().get(t, n("node"))),
        "widgets.Texts.text" => ok(widgets::Texts::default().text(t, n("node"))),
        "widgets.Texts.line" => ok(widgets::Texts::default().line(t, n("node"))),
        "snapshot_selection_values.private_field" => ok(snapshot_selection_values::private_field(s("value"))),
        "snapshot_selection_values.short_text" => ok(snapshot_selection_values::short_text(s("value"))),
        "snapshot_selection_values.input_kind" => {
            let held = a.get("attrs").pairs();
            ok(snapshot_selection_values::input_kind(|k| held.iter().find(|x| x.0 == k).map(|x| x.1)))
        }
        "snapshot_selection_values.input_value" => ok(snapshot_selection_values::input_value(s("value"), s("kind"))),
        "snapshot_selection_values.scoped_input" => ok(snapshot_selection_values::scoped_input(s("label"), s("kind"))),
        "output_sections.fence_after_line" => ok(output_sections::fence_after_line(a.get("fence").opt_str(), s("line"))),
        "output_sections.fence_after" => ok(output_sections::fence_after(a.get("fence").opt_str(), s("run"), s("rest"))),
        "text_dates.month_number" => ok(text_dates::month_number(s("word"))),
        "text_dates.When.overlaps" => ok(text_dates::When::from(a.get("self")).overlaps(&a.get("other").into())),
        "text_ordinals.plain_ordinal" => ok(text_ordinals::plain_ordinal(s("before"), s("ending"), s("lang"))),
        "text_page_date_context.prose_lines" => ok(matches(text_page_date_context::prose_lines(s("markdown")))),
        "text_page_date_context.navigation_sections" => ok(text_page_date_context::navigation_sections(s("markdown"))),
        "text_page_date_context.article_heading" => ok(text_page_date_context::article_heading(s("heading"), &Doc::from(a.get("doc")))),
        "text_page_date_context.byline_author" => ok(text_page_date_context::byline_author(s("author"), &Doc::from(a.get("doc")))),
        "text_period_text.Period.relation" => ok(text_period_text::Period::from(a.get("self")).relation(&a.get("other").into())),
        "text_period_text.chronological" => {
            let dates = a.get("dates");
            let one = |k: &str| (!dates.key(k).is_none()).then(|| dates.key(k).into());
            ok(text_period_text::chronological(one("Published").as_ref(), one("Updated").as_ref()))
        }
        _ => None,
    }
}

/// The basics under everything else, for bench/joint_check.py: one function of Python's own for each name.
pub fn basics(_t: &mut Tree, name: &str, v: &V) -> Option<R<V>> {
    let a = |k: &str| v.get(k).str();
    let raise = || V::Raise("ValueError".into());
    let owned = |x: Vec<&str>| V::from(x);
    match name {
        "split" => ok(owned(py::split(a("a")).collect())),
        "lines" => ok(owned(py::lines(a("a")))),
        "strip" => ok(py::strip(a("a"))),
        "fold" => ok(py::fold(a("a"))),
        "lower" => ok(py::lower(a("a"))),
        "upper" => ok(py::upper(a("a"))),
        "cut" => ok(py::cut(a("a"), v.get("b").int() as usize, v.get("c").int() as usize)),
        "tail" => ok(py::tail(a("a"), v.get("b").int() as usize)),
        "units" => ok(py::units(a("a"))),
        "nfkc" => ok(py::nfkc(a("a"))),
        "unescape" => ok(py::unescape(a("a"))),
        "float" => ok(py::float_text(v.get("a").float())),
        "thousands" => ok(py::thousands(v.get("a").int())),
        "decimal" => ok(product_price::Decimal::new(a("a")).to_string()),
        "equal" => ok(product_price::Decimal::new(a("a")) == product_price::Decimal::new(a("b"))),
        "urlsplit" => maybe(crate::url::urlsplit(a("a")).map(|p| {
            p.map_or_else(raise, |p| {
                let port = p.port().map_or(V::from("bad"), |n| n.into());
                let (host, user) = (p.hostname(), p.username().map(str::to_string));
                V::List(vec![p.scheme.into(), p.netloc.into(), p.path.into(), p.query.into(), p.fragment.into(), host.into(), user.into(), port])
            })
        })),
        "urljoin" => maybe(crate::url::urljoin(a("a"), a("b")).map(|u| u.map_or_else(raise, V::Str))),
        "clean_url" => maybe(crate::url::clean_url(a("a"), a("b"))),
        "normalize_url" => maybe(text_urls::normalize_url(a("a"), false, false).map(|u| u.map_or_else(raise, V::Str))),
        "unquote" => ok(crate::url::unquote(a("a"))),
        "parse_qsl" => ok(crate::url::parse_qsl(a("a"), true)),
        "loads" => maybe(json::loads(a("a")).map(|j| j.map_or_else(raise, V::from))),
        "day" => {
            let day = crate::when::Date::from(v.get("a"));
            ok(day.plus(v.get("b").int()).map(|d| (d, day.weekday(), day.ordinal())))
        }
        "time" => {
            let at = crate::when::DateTime::from(v.get("a"));
            ok(if at.offset.is_some() { at.utc()?.iso() } else { at.iso() })
        }
        _ => None,
    }
}
