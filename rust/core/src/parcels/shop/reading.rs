//! `product.reading`: the facts written above a product page's text.
//!
//! `ProductData` is the grids parcel's; `resolve` is its method, which that file keeps to itself.
use std::borrow::Cow;
use std::collections::HashSet;

use crate::data::product_reading::{MAX_OFFERS, UNVERIFIED};
use crate::fail::R;
use crate::joint::archive_wayback::snapshot_of;
use crate::joint::config_connected_browser_catalog::{public_product, public_shop};
use crate::joint::json::J;
use crate::joint::product_data::objects;
use crate::joint::product_price::{Decimal, Price, declared_money, different, money};
use crate::joint::product_reading::literal;
use crate::joint::product_text_price::{main_heading, shows_price};
use crate::joint::structured_data::schema_types;
use crate::page::Page;
use crate::parcels::grids::{ProductData, declared_unit, item_price, product_data};
use crate::parcels::options::{buy_box_price, visible_price};
use crate::parcels::posting::html_tree;
use crate::patterns::product_reading::{AMOUNT, DESCRIPTION_1, STOCK_LABEL_1};
use crate::py::{capitalize, chars, fold, head, rstrip};
use crate::tree::Tree;
use crate::value::V;

const NULL: &J = &J::Null;
const SHOWN: usize = MAX_OFFERS as usize;

fn get<'a>(item: &'a J, name: &str) -> &'a J {
    item.get(name).unwrap_or(NULL)
}
/// `a or b` of two values.
fn either<'a>(a: &'a J, b: &'a J) -> &'a J {
    if a.truth() { a } else { b }
}
/// `ProductData.resolve`
fn resolve<'a>(data: &ProductData, value: &'a J) -> Cow<'a, J> {
    if !value.is_map() {
        return Cow::Owned(J::Map(vec![]));
    }
    let known = get(value, "@id").str().and_then(|r| data.graph.iter().find(|f| f.0 == r));
    match (known, value) {
        (Some((_, J::Map(base))), J::Map(held)) => {
            let mut out = base.clone();
            for (k, v) in held {
                match out.iter_mut().find(|f| &f.0 == k) {
                    Some(f) => f.1 = v.clone(),
                    None => out.push((k.clone(), v.clone())),
                }
            }
            Cow::Owned(J::Map(out))
        }
        _ => Cow::Borrowed(value),
    }
}
fn amount(value: &J) -> String {
    let text = value.scalar();
    if chars(&text) <= 40 && AMOUNT.whole(&text).is_some() { text } else { String::new() }
}
fn name(value: &J, data: &ProductData) -> String {
    let named = get(&resolve(data, value), "name").scalar();
    if named.is_empty() { value.scalar() } else { named }
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
pub struct Offer {
    pub price: String,
    pub seller: String,
    pub availability: String,
    pub variant: String,
    pub condition: String,
    pub other_sellers: String,
    pub other_offers: String,
    pub sku: String,
}
impl Offer {
    fn fields(&self) -> impl Iterator<Item = (&'static str, &str)> {
        [
            ("Price", &self.price),
            ("Availability", &self.availability),
            ("Seller", &self.seller),
            ("Variant", &self.variant),
            ("SKU", &self.sku),
            ("Condition", &self.condition),
            ("Other sellers", &self.other_sellers),
            ("Other offers", &self.other_offers),
        ]
        .into_iter()
        .filter(|(_, v)| !v.is_empty())
        .map(|(k, v)| (k, v.as_str()))
    }
}
/// `" ".join(filter(None, (a, b)))`.
fn spaced(a: &str, b: &str) -> String {
    [a, b].into_iter().filter(|x| !x.is_empty()).collect::<Vec<_>>().join(" ")
}
fn price(offer: &J) -> String {
    let currency = get(offer, "priceCurrency").scalar();
    let (low, high) = (amount(get(offer, "lowPrice")), amount(get(offer, "highPrice")));
    let mut stated = amount(get(offer, "price"));
    if !low.is_empty() && !high.is_empty() {
        stated = if low == high { low } else { format!("{low}\u{2013}{high}") };
    } else if !low.is_empty() || !high.is_empty() {
        let (word, bound) = if low.is_empty() { ("Up to ", high) } else { ("From ", low) };
        return format!("{word}{}", spaced(&currency, &bound));
    }
    if stated.is_empty() { stated } else { spaced(&currency, &stated) }
}
fn aggregate(offer: &J) -> bool {
    schema_types(get(offer, "@type")).contains(&"AggregateOffer")
}
fn offer_items(item: &J, data: &ProductData) -> Vec<(J, String)> {
    let mut entries: Vec<(J, String)> = objects(get(item, "offers")).into_iter().map(|e| (e.clone(), String::new())).collect();
    if entries.is_empty() {
        for linked in objects(get(item, "hasVariant")) {
            let variant = resolve(data, linked);
            let name = either(get(&variant, "name"), get(&variant, "sku")).scalar();
            entries.extend(objects(get(&variant, "offers")).into_iter().map(|o| (o.clone(), name.clone())));
        }
    }
    let mut out = vec![];
    for (entry, variant) in entries {
        let offer = resolve(data, &entry).into_owned();
        // The aggregate may name individual sellers without publishing its own bounds.
        let children: Vec<(J, String)> = if aggregate(&offer) {
            objects(get(&offer, "offers")).into_iter().map(|c| (resolve(data, c).into_owned(), variant.clone())).collect()
        } else {
            vec![]
        };
        out.push((offer, variant));
        out.extend(children);
    }
    out
}
fn same_item(offered: &J, item: &J, data: &ProductData) -> bool {
    if !offered.truth() {
        return true;
    }
    let linked = resolve(data, offered);
    let compared: Vec<(String, String)> = ["@id", "sku", "url"]
        .into_iter()
        .filter(|k| get(&linked, k).truth() && get(item, k).truth())
        .map(|k| (get(&linked, k).scalar(), get(item, k).scalar()))
        .collect();
    !compared.is_empty() && compared.iter().all(|(a, b)| !a.is_empty() && a == b)
}
fn offers(item: &J, data: &ProductData) -> Vec<Offer> {
    let (mut records, mut seen) = (vec![], HashSet::new());
    // Group only offers made directly on one Product; aggregates and variants carry their own boundaries.
    let mut direct = schema_types(get(item, "@type")).contains(&"Product") && get(item, "offers").truth();
    for (offer, mut variant) in offer_items(item, data) {
        if aggregate(&offer) {
            direct = false;
        }
        if !same_item(get(&offer, "itemOffered"), item, data) {
            direct = false;
            let subject = resolve(data, get(&offer, "itemOffered"));
            if variant.is_empty() {
                let named = ["name", "sku", "@id"].into_iter().map(|k| get(&subject, k)).find(|v| v.truth());
                variant = named.unwrap_or_else(|| get(&subject, "url")).scalar();
            }
        }
        let mut stated = price(&offer);
        if stated.is_empty() {
            let mut prices = HashSet::new();
            for spec in objects(get(&offer, "priceSpecification")) {
                let spec = resolve(data, spec);
                // A list or members-only price cannot stand in for the selling price.
                if get(&spec, "priceType").truth() || get(&spec, "validForMemberTier").truth() {
                    continue;
                }
                let J::Map(held) = &*spec else { continue };
                let mut merged = held.clone();
                if spec.get("priceCurrency").is_none() {
                    merged.push(("priceCurrency".into(), get(&offer, "priceCurrency").clone()));
                }
                prices.insert(price(&J::Map(merged)));
            }
            if prices.len() == 1 {
                stated = prices.into_iter().next().unwrap_or_default();
            }
        }
        let raw = get(&offer, "availability").scalar();
        let availability = if raw.contains("schema.org/") { raw.rsplit('/').next().unwrap_or("") } else { &raw };
        let condition = get(&offer, "itemCondition").scalar();
        let condition = condition.rsplit('/').next().unwrap_or("");
        let record = Offer {
            price: stated,
            seller: name(get(&offer, "seller"), data),
            availability: stock_label(availability),
            variant,
            condition: condition.strip_prefix("schema:").unwrap_or(condition).to_string(),
            sku: get(&offer, "sku").scalar(),
            ..Offer::default()
        };
        if record.fields().next().is_some() && seen.insert(record.clone()) {
            records.push(record);
        }
    }
    if direct { seller_offers(records, &get(item, "sku").scalar(), &data.site_names) } else { records }
}
fn stock_label(value: &str) -> String {
    // Keep the source token alongside the readable status for exact evidence lookups.
    let token = value.strip_prefix("schema:").unwrap_or(value);
    let words = STOCK_LABEL_1.put(token, " ").replace('_', " ");
    if words != token { format!("{} ({token})", capitalize(&words)) } else { value.to_string() }
}
fn ranges(others: &[(&Offer, &Price)], condition: &str) -> String {
    let mut groups: Vec<((&str, &str), Vec<&Decimal>)> = vec![];
    for (offer, price) in others {
        let key = (price.currency.as_str(), offer.condition.as_str());
        match groups.iter_mut().find(|g| g.0 == key) {
            Some(g) => g.1.push(&price.number),
            None => groups.push((key, vec![&price.number])),
        }
    }
    let mut bounds = vec![];
    for ((currency, kind), numbers) in groups {
        // The first of equals, as Python's `min` and `max` keep it: "1.5" and "1.50" print apart.
        let (mut low, mut high) = (numbers[0], numbers[0]);
        for n in numbers {
            if n < low {
                low = n;
            }
            if n > high {
                high = n;
            }
        }
        let amount = if low == high { low.to_string() } else { format!("{low}\u{2013}{high}") };
        let text = spaced(currency, &amount);
        bounds.push(if !kind.is_empty() && kind != condition {
            format!("{text} ({})", kind.strip_suffix("Condition").unwrap_or(kind))
        } else {
            text
        });
    }
    bounds.join(", ")
}
fn seller_offers(records: Vec<Offer>, sku: &str, site_names: &[String]) -> Vec<Offer> {
    let priced: Vec<(&Offer, Price)> = records.iter().filter_map(|o| declared_money(&o.price).map(|p| (o, p))).collect();
    if records.len() < 2 || priced.is_empty() {
        return records;
    }
    // One merchant's different SKUs can be different sizes or models.
    let mut seller_skus = std::collections::HashMap::new();
    for offer in records.iter().filter(|o| !o.sku.is_empty() && !o.seller.is_empty()) {
        if *seller_skus.entry(fold(&offer.seller)).or_insert(&offer.sku) != &offer.sku {
            return records;
        }
    }
    let mut matches: Vec<&Offer> = records.iter().filter(|o| !sku.is_empty() && o.sku == sku).collect();
    if matches.len() != 1 {
        let pool = if matches.is_empty() { records.iter().collect() } else { matches };
        matches = pool.into_iter().filter(|o| site_names.contains(&fold(&o.seller))).collect();
    }
    let primary = if matches.len() == 1 { Some(matches[0]) } else { None };
    if priced.len() != records.len() {
        // Keep partial declarations, with the attributable price ahead of the output cap.
        return match primary.filter(|p| !p.price.is_empty()) {
            Some(p) => std::iter::once(p).chain(records.iter().filter(|o| *o != p)).cloned().collect(),
            None => records,
        };
    }
    let stated = |(o, p): &(&Offer, Price)| (p.currency.clone(), p.number.clone(), o.condition.clone());
    let first = stated(&priced[0]);
    if priced.iter().all(|x| stated(x) == first) {
        return vec![primary.cloned().unwrap_or_else(|| shared_offer(&records))];
    }
    if let Some(primary) = primary {
        let (mut sellers, mut others) = (vec![], vec![]);
        for (offer, price) in &priced {
            if *offer != primary {
                let group = if !offer.seller.is_empty() && fold(&offer.seller) != fold(&primary.seller) { &mut sellers } else { &mut others };
                group.push((*offer, price));
            }
        }
        return vec![Offer {
            other_sellers: ranges(&sellers, &primary.condition),
            other_offers: ranges(&others, &primary.condition),
            ..primary.clone()
        }];
    }
    records
}
fn shared_offer(records: &[Offer]) -> Offer {
    // No seller owns the shared price. Keep differing stock tied to the seller who stated it.
    let first = &records[0];
    let shown = &records[..records.len().min(SHOWN)];
    let mut sellers: Vec<&str> = vec![];
    for o in shown {
        if !o.seller.is_empty() && !sellers.contains(&o.seller.as_str()) {
            sellers.push(&o.seller);
        }
    }
    let mut names = sellers.join(", ");
    let stock = if records.iter().all(|o| o.availability == first.availability) {
        first.availability.clone()
    } else {
        shown
            .iter()
            .filter(|o| !o.availability.is_empty())
            .map(|o| if o.seller.is_empty() { o.availability.clone() } else { format!("{}: {}", o.seller, o.availability) })
            .collect::<Vec<_>>()
            .join(", ")
    };
    if records.len() > SHOWN {
        names += &format!(" ({} additional offers omitted)", records.len() - SHOWN);
    }
    Offer { seller: names, availability: stock, sku: String::new(), ..first.clone() }
}

pub struct Reading {
    pub prefix: String,
    pub source: String,
    pub warnings: Vec<String>,
}
impl From<Reading> for V {
    fn from(r: Reading) -> V {
        V::rec("Reading", vec![("prefix", r.prefix.into()), ("source", r.source.into()), ("warnings", r.warnings.into())])
    }
}
fn description(t: &mut Tree, value: &J) -> R<String> {
    let text = value.scalar();
    if DESCRIPTION_1.is(&text) {
        // The HTML fragment parser used by API readers drops active content. Where Python's parser would raise,
        // the port of `html_tree` leaves the page to Python.
        let root = html_tree(t, head(&text, 32000), "")?;
        return Ok(t.text_content(root));
    }
    Ok(text)
}
fn combine(first: Vec<Offer>, other: Vec<Offer>) -> Vec<Offer> {
    if first.is_empty() || other.is_empty() {
        return if first.is_empty() { other } else { first };
    }
    if first.len() == 1 && other.len() == 1 {
        let (old, new) = (&first[0], &other[0]);
        let mut stated = if old.price.is_empty() { new.price.clone() } else { old.price.clone() };
        if !amount(&J::Str(old.price.clone())).is_empty()
            && let Some(said) = money(&new.price)
            && let Some(qualified) = money(&format!("{} {}", said.currency, old.price))
            && qualified.number == said.number
        {
            stated = new.price.clone();
        }
        // Two sellers, currencies or variants may legitimately disagree. Only fill holes when all the stated offer
        // fields are compatible.
        let pairs = [
            (&old.seller, &new.seller),
            (&old.variant, &new.variant),
            (&old.condition, &new.condition),
            (&old.sku, &new.sku),
            (&stated, &new.price),
            (&old.availability, &new.availability),
        ];
        if pairs.iter().all(|(a, b)| a.is_empty() || b.is_empty() || a == b) {
            let or = |a: &String, b: &String| if a.is_empty() { b.clone() } else { a.clone() };
            return vec![Offer {
                price: stated,
                seller: or(&old.seller, &new.seller),
                availability: or(&old.availability, &new.availability),
                variant: or(&old.variant, &new.variant),
                condition: or(&old.condition, &new.condition),
                sku: or(&old.sku, &new.sku),
                ..old.clone()
            }];
        }
    }
    let priced = |held: &[Offer]| held.iter().any(|o| !o.price.is_empty());
    if priced(&first) || !priced(&other) { first } else { other }
}
type Facts = (Vec<(String, String)>, Vec<Offer>, Vec<String>);
fn facts(t: &mut Tree, data: &ProductData) -> R<Facts> {
    let mut fields: Vec<(String, String)> = vec![];
    let mut sources = vec![];
    let mut held: Vec<Offer> = vec![];
    for (source, item) in &data.sources {
        let rating = resolve(data, get(item, "aggregateRating"));
        let mut rating_text = get(&rating, "ratingValue").scalar();
        let scale = get(&rating, "bestRating").scalar();
        if !rating_text.is_empty() && !scale.is_empty() {
            rating_text = format!("{rating_text} out of {scale}");
        }
        let values = [
            ("Product", get(item, "name").scalar()),
            ("Brand", name(get(item, "brand"), data)),
            ("Rating", rating_text),
            ("Reviews", get(&rating, "reviewCount").scalar()),
            ("Ratings", get(&rating, "ratingCount").scalar()),
            ("Description", description(t, get(item, "description"))?),
        ];
        let before = fields.len();
        for (k, v) in values {
            if !v.is_empty() && !fields.iter().any(|f| f.0 == k) {
                fields.push((k.to_string(), v));
            }
        }
        let combined = combine(held.clone(), offers(item, data));
        if fields.len() > before || combined != held {
            sources.push(source.clone());
        }
        held = combined;
    }
    if !fields.iter().any(|f| f.0 == "Product")
        && let Some(heading) = data.headings.first()
    {
        fields.push(("Product".to_string(), t.text_content(*heading)));
        sources.push("page heading".to_string());
    }
    Ok((fields, held, sources))
}
fn price_shown(t: &Tree, page: &Page, data: &ProductData, missing: bool) -> R<Option<Price>> {
    let mut shown = data.sources.iter().find_map(|(_, item)| money(&get(item, "displayedPrice").scalar()));
    if shown.is_none() {
        shown = visible_price(t, page.root, &data.headings)?;
    }
    // A buy box away from the heading only fills a price nothing else supplied.
    if shown.is_none() && missing {
        shown = buy_box_price(t, page.root)?;
    }
    Ok(shown)
}
/// Price line, source and warnings for an item whose data and labels give no price.
type Unpriced = (Vec<String>, Vec<String>, Vec<String>);
fn unpriced(t: &Tree, page: &Page, data: &ProductData, text: &str, as_of: &str, denied: bool) -> R<Unpriced> {
    let missing = vec!["product_price_missing".to_string()];
    if let Some(shown) = item_price(t, page.root, main_heading(t, page.root, &data.headings))?.filter(|s| !s.is_empty()) {
        let line = format!("- **Price** {}{as_of} (read from the page text)", literal(&shown, 400));
        return Ok((vec![line], vec!["page text".to_string()], vec![]));
    }
    if shows_price(text) {
        return Ok((vec![format!("- **Price** {UNVERIFIED}")], vec![], missing));
    }
    let denial = if denied { vec!["- **Price** No identifiable price on this page.".to_string()] } else { vec![] };
    Ok((denial, vec![], missing))
}
/// A declared price keeps the unit or qualifier the item's block prints beside it.
fn with_unit(t: &Tree, page: &Page, data: &ProductData, held: Vec<Offer>, warnings: &[String]) -> R<Vec<Offer>> {
    if held.len() != 1 || warnings.iter().any(|w| w == "product_price_mismatch") {
        return Ok(held);
    }
    let Some(stated) = money(&held[0].price) else { return Ok(held) };
    let heading = main_heading(t, page.root, &data.headings);
    let Some((before, unit)) = declared_unit(t, page.root, heading, &stated.number)? else { return Ok(held) };
    let gap = if unit.starts_with('/') || unit.is_empty() { "" } else { " " };
    let mut whole = format!("{}{gap}{unit}", held[0].price);
    if !before.is_empty() {
        whole = format!("{before} {whole}");
    }
    Ok(vec![Offer { price: whole, ..held[0].clone() }])
}

/// The product facts, or None for a page that is not one product's. `text` is the reading the facts go above.
pub fn product_reading(t: &mut Tree, page: &Page, known_product: bool, text: &str) -> R<Option<Reading>> {
    let capture = snapshot_of(&page.final_url)?;
    let url = capture.as_ref().map_or(page.final_url.as_str(), |c| c.original.as_str());
    let layout = public_shop(url)?;
    let catalog = match layout {
        Some(layout) => public_product(url, layout)?,
        None => false,
    };
    let Some(data) = product_data(t, page, known_product || catalog)? else { return Ok(None) };
    let as_of = capture
        .as_ref()
        .and_then(|c| c.captured())
        .map_or_else(String::new, |at| format!(" (as of {})", at.date.iso()));
    let (mut fields, held, mut sources) = facts(t, &data)?;
    if let Some(layout) = layout.filter(|_| catalog) {
        let shown = super::fulfillment::fulfillment_fields(t, page.root, layout)?;
        if !shown.is_empty() {
            for (key, value) in shown {
                if !fields.iter().any(|f| f.0 == key) {
                    fields.push((key, value));
                }
            }
            // The description goes last.
            if let Some(i) = fields.iter().position(|f| f.0 == "Description") {
                let description = fields.remove(i);
                if !description.1.is_empty() {
                    fields.push(description);
                }
            }
            sources.push("visible shop details".to_string());
        }
    }
    let product = fields.iter().position(|f| f.0 == "Product").map_or_else(String::new, |i| fields.remove(i).1);
    let mut lines = vec![rstrip(&format!("**Product** {}", literal(&product, 400))).to_string()];
    let priced = held.iter().any(|o| !o.price.is_empty());
    let visible = price_shown(t, page, &data, !priced)?;
    let mut warnings: Vec<String> = vec![];
    let mismatched = visible.as_ref().filter(|v| priced && held.len() == 1 && money(&held[0].price).is_some_and(|s| different(v, &s)));
    if let Some(v) = visible.as_ref().filter(|_| !priced) {
        lines.push(format!("- **Price** {}{as_of}", literal(&v.text, 400)));
        sources.push("visible price".to_string());
    } else if let Some(v) = mismatched {
        lines.push(format!("- **Displayed price** {}{as_of}", literal(&v.text, 400)));
        sources.push("visible price".to_string());
        warnings.push("product_price_mismatch".to_string());
    } else if !priced {
        let denied = known_product || catalog || !data.unused_reason.is_empty();
        let (added, read_from, warned) = unpriced(t, page, &data, text, &as_of, denied)?;
        warnings = warned;
        lines.extend(added);
        sources.extend(read_from);
    }
    if !data.unused_reason.is_empty() {
        warnings.push(format!("product_data_unused:{}", data.unused_reason));
    }
    if data.sources.iter().any(|(source, _)| source == "JSON-LD") && !sources.iter().any(|s| s == "JSON-LD") {
        warnings.push("product_data_unused:no_facts".to_string());
    }
    let held = with_unit(t, page, &data, held, &warnings)?;
    let mismatch = warnings.iter().any(|w| w == "product_price_mismatch");
    for offer in held.iter().take(SHOWN) {
        let parts: Vec<String> = offer
            .fields()
            .map(|(key, value)| {
                let shown = if key == "Price" && mismatch { "Declared price" } else { key };
                let date = if matches!(key, "Price" | "Availability" | "Other sellers" | "Other offers") { as_of.as_str() } else { "" };
                format!("**{shown}** {}{date}", literal(value, 400))
            })
            .collect();
        if held.len() == 1 {
            lines.extend(parts.iter().map(|p| format!("- {p}")));
        } else {
            lines.push(format!("- {}", parts.join(" \u{b7} ")));
        }
    }
    if held.len() > SHOWN {
        lines.push(format!("- {} additional offers omitted.", held.len() - SHOWN));
    }
    lines.extend(fields.iter().map(|(k, v)| format!("- **{k}** {}", literal(v, 400))));
    let named: Vec<&str> = if sources.is_empty() {
        data.sources.iter().map(|s| s.0.as_str()).collect()
    } else {
        sources.iter().map(String::as_str).collect()
    };
    let mut once: Vec<&str> = vec![];
    for s in named {
        if !once.contains(&s) {
            once.push(s);
        }
    }
    let source = once.join(", ");
    let prefix = format!("{}\n\n*Product facts from {source}.*", lines.join("\n"));
    Ok(Some(Reading { prefix, source, warnings }))
}
