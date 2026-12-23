//! `engine.extract.product.data`
//!
//! Python's `id(item)` is the item's place in its list; an item is a `J` map.
use crate::data::product_data::{EDITORIAL, PRODUCTS};
use crate::fail::{Fail, R};
use crate::joint::archive_wayback::snapshot_of;
use crate::joint::json::J;
use crate::joint::product_data::{elements, micro_item, objects};
use crate::joint::structured_data::{ld_documents, ld_items, schema_types};
use crate::joint::text_links::clean_url;
use crate::names::t;
use crate::page::Page;
use crate::parcels::shop::{matches_page, shop_item, stated_sku};
use crate::patterns::product_data::NAMED_RATING_1;
use crate::py::{fold, lower, split, squash, strip};
use crate::tree::{Id, Tree};
use crate::url::urlsplit;
use crate::value::V;
use std::collections::{HashMap, HashSet};

/// `product.data.ProductData`.
#[derive(Clone, Debug, Default)]
pub struct ProductData {
    /// Where each item was stated, and the item.
    pub sources: Vec<(String, J)>,
    /// Items by their `@id`.
    pub graph: Vec<(String, J)>,
    pub headings: Vec<Id>,
    pub site_names: Vec<String>,
    pub unused_reason: String,
}
impl From<ProductData> for V {
    fn from(d: ProductData) -> V {
        let sources = d.sources.into_iter().map(|(k, v)| V::List(vec![k.into(), v.into()])).collect();
        let graph = d.graph.into_iter().map(|(k, v)| (k.into(), v.into())).collect();
        V::rec("ProductData", vec![
            ("sources", V::List(sources)),
            ("graph", V::Map(graph)),
            ("headings", d.headings.into()),
            ("site_names", V::Set(d.site_names.into_iter().map(V::from).collect())),
            ("unused_reason", d.unused_reason.into()),
        ])
    }
}

type Graph<'a> = HashMap<&'a str, &'a J>;

/// `ProductData.resolve`
fn resolve(graph: &Graph, value: &J) -> J {
    let J::Map(held) = value else { return J::Map(vec![]) };
    if let Some(found) = value.get("@id").and_then(J::str).and_then(|r| graph.get(r)) {
        let J::Map(base) = found else { return value.clone() };
        let mut out = base.clone();
        let mut at: HashMap<&str, usize> = base.iter().enumerate().map(|(i, f)| (f.0.as_str(), i)).collect();
        for (k, v) in held {
            match at.get(k.as_str()) {
                Some(&i) => out[i].1 = v.clone(),
                None => {
                    at.insert(k, out.len());
                    out.push((k.clone(), v.clone()));
                }
            }
        }
        return J::Map(out);
    }
    value.clone()
}

fn scalar(value: Option<&J>) -> String {
    value.map_or_else(String::new, J::scalar)
}

fn types(value: Option<&J>) -> Vec<&str> {
    value.map_or_else(Vec::new, schema_types)
}

fn product(names: &[&str]) -> bool {
    names.iter().any(|n| PRODUCTS.contains(n))
}

/// `schema_types(node.attrs.get("itemtype", "").split()) & _PRODUCTS`
fn product_itemtype(tree: &Tree, n: Id) -> bool {
    let words = tree.at(n, "itemtype");
    !words.is_empty() && product(&schema_types(&J::List(split(words).map(|w| J::Str(w.into())).collect())))
}

/// `_name_key` of a text.
fn name_of_text(value: &str) -> String {
    squash(&fold(&squash(value)))
}

fn name_key(value: Option<&J>) -> String {
    squash(&fold(&scalar(value)))
}

fn truth(value: Option<&J>) -> bool {
    value.is_some_and(J::truth)
}

/// Python's `==` of two JSON values.
fn equal(a: &J, b: &J) -> bool {
    let number = |v: &J| match v {
        J::Bool(b) => Some(f64::from(u8::from(*b))),
        J::Int(n) => Some(*n as f64),
        J::Float(x) => Some(*x),
        _ => None,
    };
    match (a, b) {
        (J::Int(a), J::Int(b)) => a == b,
        (J::List(a), J::List(b)) => a.len() == b.len() && a.iter().zip(b).all(|(a, b)| equal(a, b)),
        (J::Map(x), J::Map(y)) => x.len() == y.len() && x.iter().all(|(k, v)| b.get(k).is_some_and(|w| equal(v, w))),
        _ => match (number(a), number(b)) {
            (Some(a), Some(b)) => a == b,
            _ => a == b,
        },
    }
}

fn primary<'a>(items: &[&'a J], names: &HashSet<String>, declared: bool, url: &str, canonical: &str, page_sku: &str) -> R<Option<&'a J>> {
    let skus: Vec<String> = items.iter().map(|i| scalar(i.get("sku"))).collect();
    let mut counts: HashMap<&str, usize> = HashMap::new();
    for sku in &skus {
        *counts.entry(sku).or_default() += 1;
    }
    let mut identified = vec![false; items.len()];
    for (i, item) in items.iter().enumerate() {
        let (link, sku) = (scalar(item.get("url")), skus[i].as_str());
        let unique = counts[sku] == 1 && (items.len() == 1 || !link.is_empty() || sku == page_sku);
        identified[i] = matches_page(&link, url, canonical, true, if unique { sku } else { "" }, page_sku)?;
    }
    let eligible: Vec<usize> = (0..items.len()).filter(|&i| scalar(items[i].get("url")).is_empty() || identified[i]).collect();
    let named: Vec<usize> = eligible.iter().copied().filter(|&i| names.contains(&name_key(items[i].get("name")))).collect();
    if named.len() == 1 && (items.len() == 1 || (declared && eligible.len() == 1)) {
        return Ok(Some(items[named[0]]));
    }
    let mut linked = vec![];
    for &i in &eligible {
        let mut page = items[i].get("mainEntityOfPage");
        if let Some(held @ J::Map(_)) = page {
            page = held.get("@id").filter(|v| v.truth()).or_else(|| held.get("url"));
        }
        if identified[i] || matches_page(&scalar(page), url, canonical, false, "", "")? {
            linked.push(items[i]);
        }
    }
    if linked.len() == 1 {
        return Ok(Some(linked[0]));
    }
    if declared && eligible.len() == 1 && (names.is_empty() || scalar(items[eligible[0]].get("name")).is_empty()) {
        return Ok(Some(items[eligible[0]]));
    }
    Ok(None)
}

fn page_product(items: &[&J], graph: &Graph, url: &str, canonical: &str) -> R<Vec<J>> {
    let mut main = vec![];
    for page in items {
        if !types(page.get("@type")).iter().any(|n| matches!(*n, "WebPage" | "ItemPage")) {
            continue;
        }
        let link = scalar(page.get("url").filter(|v| v.truth()).or_else(|| page.get("@id")));
        if !link.is_empty() && !matches_page(&link, url, canonical, false, "", "")? {
            continue;
        }
        for entry in page.get("mainEntity").map_or_else(Vec::new, objects) {
            let item = resolve(graph, entry);
            let item_url = scalar(item.get("url"));
            if product(&types(item.get("@type"))) && (item_url.is_empty() || matches_page(&item_url, url, canonical, true, "", "")?) {
                main.push(item);
            }
        }
    }
    Ok(main)
}

fn named_rating(tree: &Tree, nodes: &[Id], names: &HashSet<String>) -> Option<J> {
    for &n in nodes {
        let text = tree.text(n);
        if tree.tag(n) != t::TEXT || !tree.boxed(n) || !text.contains(" reviews for ") {
            continue;
        }
        let Some(m) = NAMED_RATING_1.whole(strip(text)) else { continue };
        if names.contains(&name_of_text(m.at(4))) {
            let held = [("ratingValue", m.at(1)), ("bestRating", m.at(2)), ("reviewCount", m.at(3))];
            let rating = J::Map(held.iter().map(|(k, v)| (k.to_string(), J::Str((*v).into()))).collect());
            return Some(J::Map(vec![("aggregateRating".into(), rating)]));
        }
    }
    None
}

#[derive(Default)]
struct Markup {
    tags: HashMap<String, String>,
    scripts: Vec<String>,
    scopes: Vec<Id>,
    headings: Vec<Id>,
}

fn markup(tree: &Tree, nodes: &[Id]) -> Markup {
    let mut out = Markup::default();
    for &n in nodes {
        let tag = tree.tag(n);
        if tag == t::META {
            let key = tree.attr(n, "property").filter(|p| !p.is_empty()).unwrap_or_else(|| tree.at(n, "name"));
            out.tags.entry(lower(key).into_owned()).or_insert_with(|| tree.at(n, "content").into());
        } else if tag == t::LINK && split(&lower(tree.at(n, "rel"))).any(|w| w == "canonical") {
            out.tags.entry("canonical".into()).or_insert_with(|| tree.at(n, "href").into());
        } else if tag == t::SCRIPT && lower(tree.at(n, "type")).split(';').next() == Some("application/ld+json") {
            out.scripts.push(tree.text_content(n));
        } else if tag == t::H1 && tree.boxed(n) {
            out.headings.push(n);
        }
        if tree.has(n, "itemscope") && tree.at(n, "itemprop").is_empty() && product_itemtype(tree, n) {
            out.scopes.push(n);
        }
    }
    out
}

fn text_or_null(value: Option<&String>) -> J {
    value.map_or(J::Null, |v| J::Str(v.clone()))
}

fn filled<'a>(tags: &'a HashMap<String, String>, name: &str) -> Option<&'a str> {
    tags.get(name).map(String::as_str).filter(|v| !v.is_empty())
}

fn open_graph(tags: &HashMap<String, String>, declared: bool) -> J {
    let held = |k: &str, name: &str| (k.to_string(), text_or_null(tags.get(name)));
    let mut og = vec![held("name", "og:title"), held("brand", "product:brand")];
    if declared {
        og.push(held("description", "og:description"));
    }
    if filled(tags, "product:price:amount").is_some() || filled(tags, "product:availability").is_some() {
        let offers = vec![
            held("price", "product:price:amount"),
            held("priceCurrency", "product:price:currency"),
            held("availability", "product:availability"),
        ];
        og.push(("offers".into(), J::Map(offers)));
    }
    J::Map(og)
}

fn heading_data(tree: &Tree, headings: &[Id], title: &str, reason: &str) -> ProductData {
    let (source, name) = match headings.first() {
        Some(&h) => ("page heading", tree.text_content(h)),
        None => ("page title", title.to_string()),
    };
    ProductData {
        sources: vec![(source.into(), J::Map(vec![("name".into(), J::Str(name))]))],
        headings: headings.iter().copied().take(1).collect(),
        unused_reason: reason.into(),
        ..ProductData::default()
    }
}

fn listing(item: &J, graph: &Graph, primary: Option<&J>) -> bool {
    let mut rows = vec![];
    for entry in item.get("itemListElement").map_or_else(Vec::new, objects) {
        let row = resolve(graph, entry);
        let value = row.get("item").unwrap_or(&row);
        rows.push(if value.is_map() { resolve(graph, value) } else { J::Map(vec![("url".into(), J::Str(value.scalar()))]) });
    }
    if !rows.is_empty() && rows.iter().all(|r| types(r.get("@type")).contains(&"VideoObject")) {
        return false;
    }
    let Some(primary) = primary.filter(|p| truth(p.get("url"))) else { return true };
    rows.iter().any(|row| {
        ["@id", "url", "sku"].iter().any(|key| {
            row.get(key).filter(|v| v.truth()).is_some_and(|v| equal(v, primary.get(key).unwrap_or(&J::Null)))
        })
    })
}

fn unused_reason(products: &[&J], primary: Option<&J>) -> &'static str {
    if products.is_empty() || (products.len() == 1 && primary.is_some()) {
        ""
    } else if primary.is_some() {
        "other_product"
    } else if products.len() > 1 {
        "ambiguous"
    } else if !scalar(products[0].get("url")).is_empty() {
        "url_mismatch"
    } else {
        "no_primary"
    }
}

/// `urlsplit(url)`, where Python would raise on a refused one.
fn parts(url: &str) -> R<crate::url::Split> {
    urlsplit(url)?.ok_or(Fail::Python("an address that urlsplit refuses"))
}

pub fn product_data(tree: &Tree, page: &Page, known_product: bool) -> R<Option<ProductData>> {
    let nodes = elements(tree, page.root);
    let Markup { tags, scripts, scopes, headings } = markup(tree, &nodes);
    let capture = snapshot_of(&page.final_url)?;
    let url = capture.as_ref().map_or(page.final_url.as_str(), |c| c.original.as_str());
    let retail = shop_item(tree, url, &nodes)?;
    let og_type = fold(tags.get("og:type").map_or("", String::as_str));
    let declared = matches!(og_type.as_str(), "product" | "product.item" | "og:product");
    if !(known_product || retail.is_some() || declared || !scopes.is_empty() || scripts.iter().any(|s| s.contains("Product"))) {
        return Ok(None);
    }
    let documents = ld_documents(scripts.iter().map(String::as_str))?;
    let items: Vec<&J> = documents.iter().flat_map(ld_items).collect();
    let kinds: HashSet<&str> = items.iter().flat_map(|i| types(i.get("@type"))).collect();
    let mut canonical = clean_url(tags.get("canonical").map_or("", String::as_str), url)?.unwrap_or_default();
    if parts(&canonical)?.netloc != parts(url)?.netloc {
        canonical.clear();
    }
    let mut graph = Graph::new();
    let mut graph_keys: Vec<&str> = vec![];
    for &i in &items {
        if let (Some(key), J::Map(held)) = (i.get("@id").and_then(J::str), i) {
            if held.len() > 1 && graph.insert(key, i).is_none() {
                graph_keys.push(key);
            }
        }
    }
    let products: Vec<&J> = items.iter().copied().filter(|i| product(&types(i.get("@type")))).collect();
    let main = page_product(&items, &graph, &page.final_url, &canonical)?;
    let editorial_heading = !(!main.is_empty() || declared || retail.is_some())
        && headings.first().is_some_and(|&h| {
            nodes.iter().any(|&n| tree.tag(n) == t::ARTICLE && !product_itemtype(tree, n) && elements(tree, n).contains(&h))
        });
    let mut names: HashSet<String> = headings.iter().take(1).map(|&n| name_of_text(&tree.text_content(n))).collect();
    names.insert(name_of_text(&page.title));
    names.insert(name_of_text(tags.get("og:title").map_or("", String::as_str)));
    names.remove("");
    let sku = match filled(&tags, "product:retailer_item_id").or_else(|| filled(&tags, "product:sku")) {
        Some(sku) => sku.to_string(),
        None if products.iter().any(|i| truth(i.get("sku"))) => stated_sku(tree, page.root)?,
        None => String::new(),
    };
    let ld: Option<&J> = if main.len() == 1 {
        Some(&main[0])
    } else {
        primary(&products, &names, declared, &page.final_url, &canonical, &sku)?
    };
    let reason = unused_reason(&products, ld);
    if editorial_heading
        || og_type == "article"
        || kinds.iter().any(|k| EDITORIAL.contains(k) || matches!(*k, "SearchResultsPage" | "CollectionPage"))
        || (!(main.len() == 1 || retail.is_some())
            && items.iter().any(|i| types(i.get("@type")).contains(&"ItemList") && listing(i, &graph, ld)))
        || (products.len() > 1 && !(ld.is_some() || retail.is_some()))
    {
        return Ok(None);
    }
    let held_graph = || graph_keys.iter().map(|&k| (k.to_string(), graph[k].clone())).collect::<Vec<_>>();
    let heading_name = |n: Id| name_of_text(&tree.text_content(n));
    let reviewed = if products.is_empty() { "" } else { "review" };
    if kinds.contains("Review") {
        let confirmed = match ld {
            None => false,
            Some(ld) => {
                main.len() == 1
                    || retail.as_ref().is_some_and(|r| name_key(r.1.get("name")) == name_key(ld.get("name")))
                    || ((declared || known_product) && {
                        let own = if sku.is_empty() { String::new() } else { scalar(ld.get("sku")) };
                        matches_page(&scalar(ld.get("url")), &page.final_url, &canonical, true, &own, &sku)?
                    })
            }
        };
        if !confirmed {
            let Some(retail) = retail else {
                return Ok(known_product.then(|| heading_data(tree, &headings, &page.title, reviewed)));
            };
            let name = name_key(retail.1.get("name"));
            return Ok(Some(ProductData {
                headings: headings.iter().copied().filter(|&n| heading_name(n) == name).collect(),
                sources: vec![retail],
                unused_reason: reviewed.into(),
                ..ProductData::default()
            }));
        }
    }
    let mut sources: Vec<(String, J)> = vec![];
    if let Some(ld) = ld {
        sources.push(("JSON-LD".into(), ld.clone()));
        names.insert(name_key(ld.get("name")));
    }
    let micro_items: Vec<J> = scopes.iter().map(|&n| micro_item(tree, n)).collect();
    let micro_items: Vec<&J> = micro_items.iter().collect();
    if let Some(micro) = primary(&micro_items, &names, declared, &page.final_url, &canonical, &sku)? {
        sources.push(("microdata".into(), micro.clone()));
    }
    sources.extend(retail);
    if !(!sources.is_empty() || declared) {
        return Ok(known_product.then(|| heading_data(tree, &headings, &page.title, reason)));
    }
    if declared || filled(&tags, "product:price:amount").is_some() {
        sources.push(("Open Graph".into(), open_graph(&tags, declared)));
    }
    if let Some(rating) = named_rating(tree, &nodes, &names) {
        sources.push(("visible rating".into(), rating));
    }
    let host = parts(url)?.hostname().unwrap_or_default();
    let host = host.strip_prefix("www.").unwrap_or(&host);
    let label = if host.matches('.').count() == 1 { host.split('.').next().unwrap_or("") } else { "" };
    let site = name_of_text(tags.get("og:site_name").map_or("", String::as_str));
    let mut site_names: Vec<String> = vec![];
    for name in [site.as_str(), host, label] {
        if !name.is_empty() && !site_names.iter().any(|s| s == name) {
            site_names.push(name.into());
        }
    }
    Ok(Some(ProductData {
        sources,
        graph: held_graph(),
        headings: headings.iter().copied().filter(|&n| names.contains(&heading_name(n))).collect(),
        site_names,
        unused_reason: reason.into(),
    }))
}
