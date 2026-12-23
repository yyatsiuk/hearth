//! `engine.document.assemble.from_snapshot`: a page read once or, when little is shown, twice; the verdict; the reply's fields.
use super::distill::{Distilled, distill};
use super::stages::{ask, page as page_value, text, texts};
use crate::data::{document_empty_app as empty_app, hidden_text, output_warning_text, place_own as own, posting_board_line, posting_facts};
use crate::fail::R;
use crate::joint::config_connected_browser_catalog::{public_listing, public_shop};
use crate::joint::content::readable_text;
use crate::joint::detect_verdict::{Block, Verdict};
use crate::joint::product_reading::literal;
use crate::names::t as tag;
use crate::page::{Options, Page};
use crate::py::{lower, squash, strip, units};
use crate::tree::{Id, Tree};
use crate::url::clean_url;
use crate::value::V;

/// `Document`, without the address, status and time that every reply copies from the page.
#[derive(Clone, Debug, Default)]
pub struct Reply {
    pub status: String,
    pub block: Option<Block>,
    pub title: Option<String>,
    pub markdown: String,
    pub links: Vec<String>,
    pub meta: Vec<(String, String)>,
    pub stats: Stats,
    pub main_confidence: Option<f64>,
    pub removed_blocks: Option<i64>,
    pub warnings: Vec<String>,
    /// False for a redirect to a general page: the reply then has no diagnostics at all.
    pub read: bool,
}
/// `DocStats`
#[derive(Clone, Copy, Debug, Default)]
pub struct Stats {
    pub words: i64,
    pub chars: i64,
    pub links: i64,
    pub headings: i64,
    pub code_blocks: i64,
    pub tables: i64,
}
impl From<Stats> for V {
    fn from(s: Stats) -> V {
        V::rec("DocStats", vec![
            ("words", s.words.into()), ("chars", s.chars.into()), ("links", s.links.into()), ("headings", s.headings.into()),
            ("code_blocks", s.code_blocks.into()), ("tables", s.tables.into()), ("pages", V::None),
        ])
    }
}
fn stats(t: &mut Tree, markdown: &str, links: &[String]) -> R<Stats> {
    let v = ask(t, "notes: doc_stats.stats", vec![("markdown", markdown.into()), ("links", links.to_vec().into())])?;
    let n = |name: &str| v.get(name).int();
    Ok(Stats { words: n("words"), chars: n("chars"), links: n("links"), headings: n("headings"), code_blocks: n("code_blocks"), tables: n("tables") })
}
/// `dict[key] = value`: a known key keeps its place.
fn put(meta: &mut Vec<(String, String)>, key: &str, value: impl Into<String>) {
    crate::tree::set(meta, key, &value.into());
}
impl Reply {
    fn ok(&self) -> bool {
        self.status == "ok"
    }
    /// Lines that say what the page is, before its text.
    fn open_with(&mut self, prefix: &str, words: bool) {
        self.markdown = if self.markdown.is_empty() { prefix.into() } else { format!("{prefix}\n\n{}", self.markdown) };
        self.stats.chars = crate::py::chars(&self.markdown) as i64;
        if words {
            self.stats.words += units(prefix) as i64;
        }
    }
    /// The whole `Document`, as the bench records it and as stages that read one expect it.
    pub fn document(&self, page: &Page, settle_ms: Option<i64>) -> V {
        let time = V::rec("datetime", vec![("iso", page.captured_at.as_str().into())]);
        let none = || V::None;
        let diagnostics = V::rec("Diagnostics", vec![
            ("navigation_ms", none()), ("settle_ms", settle_ms.filter(|_| self.read).into()), ("scroll_ms", none()), ("snapshot_ms", none()),
            ("extraction_ms", none()), ("egress", "direct".into()), ("egress_routes", V::List(vec![])), ("total_ms", 0i64.into()), ("attempts", 1i64.into()),
            ("main_confidence", self.main_confidence.into()), ("removed_blocks", self.removed_blocks.into()), ("closed_child_targets", 0i64.into()),
            ("connected_ip_version", none()), ("warnings", self.warnings.clone().into()),
        ]);
        let meta = V::Map(self.meta.iter().map(|(k, v)| (k.as_str().into(), v.as_str().into())).collect());
        V::rec("Document", vec![
            ("url", page.url.as_str().into()), ("final_url", page.final_url.as_str().into()), ("status", self.status.as_str().into()),
            ("http_status", page.status.into()), ("title", self.title.clone().into()), ("markdown", self.markdown.as_str().into()),
            ("content_type", "html".into()), ("tier", "browser".into()), ("block", self.block.clone().into()), ("error", none()), ("saved_path", none()),
            ("links", self.links.clone().into()), ("meta", meta), ("stats", self.stats.into()), ("diagnostics", diagnostics), ("fetched_at", time),
            ("cached", false.into()),
        ])
    }
}

/// `SnapshotReading`
pub struct Reading {
    pub page: Page,
    pub nodes: Vec<Id>,
    pub visible: String,
    pub result: Distilled,
    pub readable: String,
    pub words: i64,
    pub prompt: Option<String>,
    pub withheld: i64,
    pub verdict: Verdict,
    pub hidden_source: String,
}
/// How the page is asked for: what `from_snapshot` takes beside the page.
#[derive(Clone, Copy, Debug)]
pub struct Asked {
    pub options: Options,
    pub settle_ms: Option<i64>,
    /// The part of the page that holds the product, when the caller knows it.
    pub product_root: Option<Id>,
    pub include_selections: bool,
}

fn metadata(t: &mut Tree, page: &Page) -> R<Vec<(String, String)>> {
    let mut meta = vec![];
    for n in t.walk(page.root) {
        if t.tag(n) == tag::HTML && !t.at(n, "lang").is_empty() {
            put(&mut meta, "lang", t.at(n, "lang"));
        }
        if t.tag(n) == tag::META {
            let name = match &*lower(t.attr(n, "name").unwrap_or(t.at(n, "property"))) {
                "description" | "og:description" => "description",
                "author" => "author",
                "og:site_name" => "site_name",
                "og:locale" => "lang",
                _ => "",
            };
            let content = t.at(n, "content");
            if !name.is_empty() && !content.is_empty() && !meta.iter().any(|m| m.0 == name) {
                put(&mut meta, name, content);
            }
        }
        if t.tag(n) == tag::LINK
            && t.attr(n, "rel") == Some("canonical")
            && let Some(url) = clean_url(t.at(n, "href"), &page.final_url)?
        {
            put(&mut meta, "canonical", url);
        }
    }
    let canonical = meta.iter().find(|m| m.0 == "canonical").map_or("", |m| m.1.as_str());
    let addresses = V::List([page.url.as_str(), page.final_url.as_str(), canonical].map(V::from).into());
    let V::Rec(_, snapshot) = page_value(page) else { unreachable!() };
    let part = |name: &str| snapshot.iter().find(|f| f.0 == name).unwrap().1.clone();
    let given = vec![("root", page.root.into()), ("headers", part("headers")), ("read_at", part("captured_at")), ("page_urls", addresses)];
    let dates = ask(t, "dates: page_dates.page_dates", given)?;
    for (key, field) in [("published_time", "published"), ("modified_time", "modified"), ("http_last_modified", "served")] {
        if !dates.get(field).is_none() {
            put(&mut meta, key, dates.get(field).get("text").str());
        }
    }
    for (key, value) in ask(t, "dates: visible_dates.visible_dates", vec![("snapshot", page_value(page))])?.pairs() {
        put(&mut meta, key, value);
    }
    Ok(meta)
}
/// The page's own title when appended pages moved the document's to the last of them.
fn own_title(t: &Tree, root: Id) -> String {
    let named = |n: &Id| t.tag(*n) == tag::META && lower(t.at(*n, "property")) == "og:title";
    t.walk(root).find(named).map_or(String::new(), |n| squash(t.at(n, "content")))
}
fn login_evidence(t: &mut Tree, reading: &Reading) -> R<Option<&'static str>> {
    let page = &reading.page;
    let used_up = |(key, value): &(String, String)| {
        ["x-ratelimit-", "ratelimit-", "x-rate-limit-"].iter().any(|p| key.starts_with(p)) && key.ends_with("remaining") && strip(value) == "0"
    };
    if !matches!(page.status, Some(200 | 401))
        || page.header("www-authenticate").is_some()
        || page.header("retry-after").is_some()
        || page.headers.iter().any(used_up)
    {
        return Ok(None);
    }
    if reading.nodes.iter().any(|n| t.tag(*n) == tag::INPUT && lower(t.at(*n, "type")) == "password") {
        return Ok(Some("password_form"));
    }
    if page.status == Some(401) {
        let title = lower(&page.title);
        return Ok(["log in", "login", "sign in"].iter().any(|p| title.starts_with(p)).then_some("http_401"));
    }
    let coded = ask(t, "signs: detect_form_checks.has_email_code_form", vec![("snapshot", page_value(page))])?.bool();
    Ok(coded.then_some("email_code_form"))
}

/// `_prepare`: the first reading, or a second one of the text that the page keeps hidden.
fn prepare(t: &mut Tree, page: &Page, asked: Asked) -> R<Reading> {
    // Before every reader below: a shop page's own choice of the reader's store or ZIP.
    let given = vec![("root", page.root.into()), ("url", page.final_url.as_str().into()), ("saved", false.into())];
    let own = ask(t, "place: place_own.withhold_own_place", given)?;
    let withheld = own.list()[1].int();
    let page = if withheld > 0 { page.with_root(own.list()[0].node()) } else { page.clone() };
    let first = reading(t, &page, asked, withheld)?;
    // Detection has run on what is shown and keeps its status: only an `ok` reading is tried again.
    if first.verdict.status != "ok" {
        return Ok(first);
    }
    let says = first.words - first.result.series_words;
    let prose = |t: &mut Tree, r: &Reading| ask(t, "notes: hidden_text.prose_units", vec![("root", r.result.root.into())]).map(|v| v.int());
    for hidden in ask(t, "notes: hidden_text.readings", vec![("snapshot", page_value(&page))])?.list() {
        let shown = hidden.get("words").clone();
        if !ask(t, "notes: hidden_text.reveals_enough", vec![("few", says.into()), ("shown", shown)])?.bool() {
            continue;
        }
        let mut second = reading(t, &Page::from(hidden.get("snapshot")), asked, withheld)?;
        let more = prose(t, &second)? - prose(t, &first)?;
        let given = vec![("few", says.into()), ("more", second.words.into()), ("prose", more.into())];
        let enough = ask(t, "notes: hidden_text.enough", given)?.bool();
        if second.verdict.status == "ok" && enough {
            second.result.warnings.push(hidden_text::WARNING.into());
            second.hidden_source = hidden.get("source").str().into();
            return Ok(second);
        }
    }
    Ok(first)
}
fn reading(t: &mut Tree, page: &Page, asked: Asked, withheld: i64) -> R<Reading> {
    let options = asked.options;
    let nodes = t.all(page.root);
    let list = V::List(nodes.iter().map(|n| V::Node(*n)).collect());
    let cleaned = Page::from(&ask(t, "signs: detect_consent_dialog.without_consent", vec![("snapshot", page_value(page)), ("nodes", list)])?);
    let had_dialog = cleaned.root != page.root;
    let (page, nodes) = if had_dialog { (cleaned.clone(), t.all(cleaned.root)) } else { (page.clone(), nodes) };
    let visible = nodes.iter().filter(|n| t.boxed(**n)).map(|n| t.text(*n)).collect::<Vec<_>>().join(" ");
    let mut markers = String::new();
    for (i, n) in nodes.iter().enumerate() {
        for (j, (_, value)) in t.attrs(*n).enumerate() {
            markers.push_str(if i + j > 0 { " " } else { "" });
            markers.push_str(value);
        }
        if i > 0 && t.attrs(*n).len() == 0 {
            markers.push(' ');
        }
    }
    let result = distill(t, &page, options, asked.include_selections)?;
    let readable = readable_text(t, result.root);
    let words = units(&readable) as i64;
    // A copy left out of the reading was still on the page.
    let shown = words + result.dropped_words;
    let given = vec![("snapshot", page_value(&page)), ("visible", visible.as_str().into())];
    let prompt = text(&ask(t, "signs: detect_form_checks.visitor_check_prompt", given)?);
    let consent_only = if had_dialog {
        V::Bool(!ask(t, "signs: detect_consent_dialog.has_page_body", vec![("node", result.root.into()), ("in_main", false.into())])?.bool())
    } else {
        V::None
    };
    let V::Rec(_, held) = page_value(&page) else { unreachable!() };
    let headers = held.into_iter().find(|f| f.0 == "headers").unwrap().1;
    let given = vec![
        ("http_status", page.status.into()), ("headers", headers), ("final_url", page.final_url.as_str().into()), ("title", page.title.as_str().into()),
        ("visible_text", visible.as_str().into()), ("markers", markers.into()), ("content_units_read", shown.into()), ("rendered", true.into()),
        ("content", readable.as_str().into()), ("button_prompt", prompt.clone().into()), ("consent_only", consent_only),
        ("requested_url", page.url.as_str().into()), ("snapshot", page_value(&page)),
    ];
    let mut verdict = Verdict::from(&ask(t, "verdict: detect_verdict.detect", given)?);
    if verdict.status == "ok" && !options.screenshots && result.warnings.iter().any(|w| w == "distill_low_confidence") {
        let given = vec![("snapshot", page_value(&page)), ("retained", result.root.into()), ("retained_units", shown.into())];
        let other = ask(t, "signs: document_empty_article.unrendered_article", given)?;
        if !other.is_none() {
            verdict = Verdict::from(&other);
        }
    }
    Ok(Reading { page, nodes, visible, result, readable, words, prompt, withheld, verdict, hidden_source: String::new() })
}

/// `reading_warnings`: in this order, each once.
pub fn reading_warnings(t: &mut Tree, r: &Reading, markdown: &str, unfilled: bool, image: Option<String>) -> R<Vec<String>> {
    use output_warning_text::{INCOMPLETE, UNFILLED_VALUES};
    let ok = r.verdict.status == "ok";
    let root = || ("root", V::from(r.page.root));
    let missing = if ok { text(&ask(t, "notes: page_completeness.missing_content", vec![root(), ("reading", r.readable.as_str().into())])?) } else { None };
    let mut all = vec![];
    if ok {
        all.extend(texts(&ask(t, "notes: table_coverage.drawing_warnings", vec![root(), ("page_url", r.page.final_url.as_str().into())])?));
    }
    all.extend(missing.map(|m| format!("{INCOMPLETE}{m}")));
    all.extend(image);
    if ok && unfilled {
        all.push(UNFILLED_VALUES.into());
    }
    all.extend(r.page.number_warnings.iter().map(|w| format!("{INCOMPLETE}{w}")));
    all.extend(r.result.warnings.iter().chain(&r.verdict.warnings).cloned());
    if ok {
        all.extend(texts(&ask(t, "signs: output_withheld_content.access_warnings", vec![("markdown", markdown.into())])?));
        if r.words < 50 {
            all.push("thin_content".into());
        }
    }
    if r.withheld > 0 {
        all.push(format!("{}:{}", own::WARNING, r.withheld));
    }
    let mut once: Vec<String> = vec![];
    for w in all {
        if !once.contains(&w) {
            once.push(w);
        }
    }
    Ok(once)
}

/// `_read_snapshot`, with `_document_content` and `_short_page_notes`
fn read_snapshot(t: &mut Tree, r: &Reading, options: Options) -> R<Reply> {
    let (page, verdict, result, ok) = (&r.page, &r.verdict, &r.result, r.verdict.status == "ok");
    let status = verdict.status.clone();
    if verdict.block.as_ref().is_some_and(|b| b.kind == "home_redirect" || b.kind == "error_redirect") {
        return Ok(Reply { status, block: verdict.block.clone(), ..Reply::default() });
    }
    let mut meta = metadata(t, page)?;
    if !r.hidden_source.is_empty() {
        put(&mut meta, hidden_text::SOURCE_META, r.hidden_source.as_str());
    }
    let language = meta.iter().find(|m| m.0 == "lang").map_or(String::new(), |m| m.1.clone());
    let (mut markdown, unfilled) = super::markdown::page_markdown(t, result.root, &result.base, &result.diagrams, options, &language)?;
    let images = if ok { ask(t, "notes: content_images.content_images", vec![("tree", result.tree()), ("words", r.words.into())])? } else { V::None };
    let mut image = None;
    if !images.is_none() {
        image = text(&images.list()[0]);
        images.list()[1].pairs().into_iter().for_each(|(k, v)| put(&mut meta, k, v));
    }
    let mut words = if ok { r.words } else { 0 };
    let mut warnings = reading_warnings(t, r, &markdown, unfilled, image)?;
    if let Some(prompt) = &r.prompt
        && verdict.block.as_ref().is_some_and(|b| b.kind == "waf_generic")
        && !prompt.is_empty()
    {
        put(&mut meta, "check_prompt", prompt.as_str());
    }
    let own = if result.appended_pages > 0 { own_title(t, page.root) } else { String::new() };
    let title = if own.is_empty() { page.title.clone() } else { own };
    if !ok {
        markdown.clear();
    } else if !options.full {
        for stage in ["posting: adapters_github_repo.reading", "posting: adapters_github_tree.reading"] {
            let found = ask(t, stage, vec![("snapshot", page_value(page)), ("tree", result.tree()), ("options", options.into())])?;
            if !found.is_none() {
                markdown = found.get("markdown").str().into();
                words = units(&markdown) as i64;
                found.get("meta").pairs().into_iter().for_each(|(k, v)| put(&mut meta, k, v));
                break;
            }
        }
    }
    if status == "login_wall"
        && let Some(evidence) = login_evidence(t, r)?
    {
        put(&mut meta, "login_evidence", evidence);
    }
    if ok {
        let given = vec![("markdown", markdown.as_str().into()), ("page_url", page.final_url.as_str().into()), ("words", words.into())];
        if let Some(link) = text(&ask(t, "signs: document_link.document_link", given)?).filter(|l| !l.is_empty()) {
            put(&mut meta, "document_link", link);
            warnings.push("document_link".into());
        }
        if words < crate::data::wait_notice::THIN_WORDS && ask(t, "signs: wait_notice.asks_to_wait", vec![("markdown", markdown.as_str().into())])?.bool() {
            // The page asks the reader to wait for its text: "thin" would mislead.
            warnings.retain(|w| w != "thin_content");
            warnings.push("still_loading".into());
        }
    }
    Ok(Reply {
        status,
        block: verdict.block.clone(),
        title: Some(title).filter(|t| !t.is_empty()),
        stats: Stats { words, ..stats(t, &markdown, &result.links)? },
        markdown,
        links: result.links.clone(),
        meta,
        main_confidence: Some(result.main_confidence),
        removed_blocks: Some(result.removed_blocks),
        warnings,
        read: true,
    })
}

/// `with_product_facts`: a shop's place, a product, a posting or a place, whichever the page declares first.
fn with_facts(t: &mut Tree, reply: &mut Reply, page: &Page, known_product: bool) -> R<()> {
    let url = page.final_url.as_str();
    let snapshot = || ("snapshot", page_value(page));
    if let Some(layout) = public_shop(url)?
        && public_listing(url, layout)?
    {
        let place = ask(t, "shop: product_fulfillment.location_line", vec![("root", page.root.into()), ("layout", layout.into())])?;
        if !place.str().is_empty() {
            reply.markdown = format!("**Location** {}\n\n{}", literal(place.str(), 400), reply.markdown);
            reply.stats = stats(t, &reply.markdown, &reply.links)?;
        }
        return Ok(());
    }
    let given = vec![snapshot(), ("known_product", known_product.into()), ("text", reply.markdown.as_str().into())];
    let product = ask(t, "shop: product_reading.product_reading", given)?;
    if !product.is_none() {
        reply.open_with(product.get("prefix").str(), true);
        put(&mut reply.meta, "product_source", product.get("source").str());
        reply.warnings.extend(texts(product.get("warnings")));
        return Ok(());
    }
    let posting = ask(t, "posting: posting_facts.posting_reading", vec![snapshot()])?;
    if !posting.is_none() {
        let expired = posting.get("expired").str();
        reply.open_with(posting.get("prefix").str(), true);
        put(&mut reply.meta, "posting_source", posting.get("source").str());
        if !expired.is_empty() {
            put(&mut reply.meta, "posting_expired", expired);
            reply.warnings.push(posting_facts::WARNING.into());
        }
        return Ok(());
    }
    // A shop's own page names its chosen store in place data: never the reader's facts.
    if ask(t, "place: place_own.own_place_page", vec![("url", url.into())])?.bool() {
        return Ok(());
    }
    let place = ask(t, "place: place_facts.place_reading", vec![snapshot()])?;
    if !place.is_none() {
        reply.open_with(place.get("prefix").str(), true);
        put(&mut reply.meta, "place_source", place.get("source").str());
    }
    Ok(())
}
/// `with_empty_app`: an app read before any search, or a board whose list is not in the text, says so first.
fn with_empty_app(t: &mut Tree, reply: &mut Reply, page: &Page) -> R<()> {
    if !reply.ok() {
        return Ok(());
    }
    let given = vec![("snapshot", page_value(page)), ("markdown", reply.markdown.as_str().into()), ("words", reply.stats.words.into())];
    let app = ask(t, "signs: document_empty_app.empty_app", given)?;
    let (line, warning) = if !app.is_none() {
        (app.get("line").str().to_string(), empty_app::WARNING)
    } else {
        let given = vec![("url", page.final_url.as_str().into()), ("markdown", reply.markdown.as_str().into())];
        (ask(t, "posting: posting_board_line.board_line", given)?.str().to_string(), posting_board_line::WARNING)
    };
    if !line.is_empty() {
        reply.open_with(&line, false);
        reply.warnings.push(warning.into());
    }
    Ok(())
}
/// `_finish_snapshot`, without the page hooks: those stay in Python (engine/core.py).
fn finish(t: &mut Tree, mut reply: Reply, r: &Reading, asked: Asked) -> R<Reply> {
    let page = asked.product_root.map_or(r.page.clone(), |root| r.page.with_root(root));
    with_facts(t, &mut reply, &page, asked.product_root.is_some())?;
    with_empty_app(t, &mut reply, &r.page)?;
    if asked.options.screenshots {
        return Ok(reply);
    }
    let document = reply.document(&r.page, asked.settle_ms);
    let given = vec![("document", document), ("visible", r.visible.as_str().into()), ("retained", r.readable.as_str().into())];
    let block = ask(t, "verdict: detect_verdict.unreadable_body", given)?;
    if !block.is_none() {
        let part = |name: &str| block.get(name).str().to_string();
        reply.block = Some(Block { kind: part("kind"), evidence: part("evidence"), suggestion: part("suggestion") });
        reply.status = "error".into();
        reply.warnings.retain(|w| w != "thin_content");
        reply.markdown.clear();
        reply.stats = stats(t, "", &reply.links)?;
    }
    Ok(reply)
}

pub fn from_snapshot(t: &mut Tree, page: &Page, asked: Asked) -> R<Reply> {
    let mut read = |options: Options| {
        let asked = Asked { options, ..asked };
        let r = prepare(t, page, asked)?;
        let reply = read_snapshot(t, &r, options)?;
        if reply.ok() { finish(t, reply, &r, asked) } else { Ok(reply) }
    };
    let mut full = read(asked.options)?;
    if asked.options.full && full.ok() {
        let main = read(Options { full: false, ..asked.options })?;
        let given = vec![("full", full.document(page, asked.settle_ms)), ("main", main.document(page, asked.settle_ms))];
        let dated = ask(t, "dates: temporal_projection.with_main_dates", given)?;
        full.meta = dated.get("meta").pairs().into_iter().map(|(k, v)| (k.into(), v.into())).collect();
    }
    Ok(full)
}
