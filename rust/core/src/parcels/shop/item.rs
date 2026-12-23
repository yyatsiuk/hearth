//! `product.shop_item`: which item an address names, and the two shops whose own state is read.
use crate::data::product_shop_item::ITEM_KEYS;
use crate::fail::{Fail, R};
use crate::joint::archive_wayback::snapshot_of;
use crate::joint::config_connected_browser_catalog::{product_target, public_shop};
use crate::joint::json::{J, loads};
use crate::patterns::product_shop_item::{SHOP_ITEM_1, SHOP_ITEM_2};
use crate::py::{chars, fold, lower, partition, split, squash, word};
use crate::tree::{Id, Tree};
use crate::url::{Split, clean_url, parse_qsl, unquote, urlsplit};

/// `re.search(r"(?<!\w)" + re.escape(sku) + r"(?!\w)", path)`, for a `sku` that is not empty.
fn stands_alone(path: &str, sku: &str) -> bool {
    let step = sku.chars().next().map_or(1, char::len_utf8);
    let mut from = 0;
    while let Some(at) = path[from..].find(sku).map(|i| i + from) {
        if !path[..at].chars().next_back().is_some_and(word) && !path[at + sku.len()..].chars().next().is_some_and(word) {
            return true;
        }
        from = at + step;
    }
    false
}
fn address_has_sku(path: &str, query: &str, sku: &str) -> bool {
    stands_alone(&unquote(path), sku) || parse_qsl(query, false).iter().any(|(k, v)| ITEM_KEYS.contains(&fold(k).as_str()) && v == sku)
}
type Selectors = Vec<(String, Vec<String>)>;
fn selectors(query: &str) -> Selectors {
    let mut result = Selectors::new();
    let mut at = std::collections::HashMap::new();
    for (key, value) in parse_qsl(query, true) {
        let key = fold(&key);
        let i = *at.entry(key.clone()).or_insert_with(|| {
            result.push((key, vec![]));
            result.len() - 1
        });
        result[i].1.push(value);
    }
    result
}
fn selectors_conflict(page: &str, target: &str, sku: &str, sku_match: bool) -> bool {
    let (left, right) = (selectors(page), selectors(target));
    let other: std::collections::HashMap<&str, &Vec<String>> = right.iter().map(|(k, v)| (k.as_str(), v)).collect();
    // Selectors can distinguish products behind one endpoint. Compare repeated keys too.
    if left.iter().any(|(k, v)| other.get(k.as_str()).is_some_and(|w| *w != v)) {
        return true;
    }
    let ids = |held: &Selectors| {
        held.iter()
            .filter(|(k, _)| ITEM_KEYS.contains(&k.as_str()))
            .flat_map(|(_, v)| v.iter().cloned())
            .collect::<std::collections::BTreeSet<String>>()
    };
    let (left_ids, right_ids) = (ids(&left), ids(&right));
    if !left_ids.is_empty() && !right_ids.is_empty() {
        return left_ids != right_ids;
    }
    // A page's query or labelled SKU can independently confirm a one-sided selector.
    let one = if left_ids.is_empty() { &right_ids } else { &left_ids };
    !one.is_empty() && !(sku_match && one.len() == 1 && one.contains(sku))
}
fn parts(url: &str) -> R<Split> {
    urlsplit(url)?.ok_or(Fail::Python("an address that Python refuses to split"))
}
fn page_address(link: &str, base: &str) -> R<String> {
    let clean = clean_url(link, base)?.unwrap_or_default();
    Ok(partition(&clean, "#").0.to_string())
}

/// `product_shop_item.matches_page`
pub fn matches_page(link: &str, url: &str, canonical: &str, product: bool, sku: &str, page_sku: &str) -> R<bool> {
    let (mut link, mut url) = (link.to_string(), url.to_string());
    if let Some(capture) = snapshot_of(&url)? {
        if link.starts_with("/web/")
            && let Some(clean) = clean_url(&link, &url)?.filter(|c| !c.is_empty())
        {
            link = clean;
        }
        (link, url) = (super::unwrap(&link), capture.original);
    }
    let page = page_address(&url, "")?;
    let own_parts = parts(&page)?;
    let sku_match = !sku.is_empty() && (sku == page_sku || address_has_sku(&own_parts.path, &own_parts.query, sku));
    if link.is_empty() {
        return Ok(sku_match);
    }
    let target = page_address(&link, &url)?;
    let dest = parts(&target)?;
    if target.is_empty() || own_parts.netloc.is_empty() || dest.netloc.is_empty() {
        return Ok(false);
    }
    if own_parts.netloc != dest.netloc {
        return Ok(sku_match);
    }
    if target.trim_end_matches('/') == page.trim_end_matches('/') {
        return Ok(true);
    }
    if product && selectors_conflict(&own_parts.query, &dest.query, sku, sku_match) {
        return Ok(false);
    }
    // Catalog routes remove decorative suffixes such as a shared slug after the ID.
    let origin = format!("{}://{}", own_parts.scheme, own_parts.netloc);
    let last = |path: &str| path.rsplit('/').next().unwrap_or("").to_string();
    if let Some(layout) = public_shop(&page)? {
        let target_of = |address: &str| product_target(&origin, layout, address);
        let own = target_of(partition(&page, "?").0);
        let other = target_of(partition(&target, "?").0);
        if own.zip(other).is_some_and(|(a, b)| last(&a) != last(&b)) {
            return Ok(false);
        }
        if let Some(own) = target_of(&page)
            && target_of(&target).is_some_and(|other| other == own)
        {
            return Ok(true);
        }
    }
    if product {
        // A changed slug can retain the terminal item identifier.
        let leaf = last(own_parts.path.trim_end_matches('/'));
        if !leaf.is_empty() && leaf == last(dest.path.trim_end_matches('/')) {
            return Ok(true);
        }
    }
    Ok(sku_match || target.trim_end_matches('/') == canonical.trim_end_matches('/'))
}

fn map<const N: usize>(held: [(&str, J); N]) -> J {
    J::Map(held.into_iter().map(|(k, v)| (k.to_string(), v)).collect())
}
fn visible(tree: &Tree, n: Option<Id>) -> String {
    let Some(n) = n else { return String::new() };
    let mut joined = String::new();
    for k in tree.walk(n).filter(|k| tree.name(*k) == "#text" && tree.boxed(*k)) {
        if !joined.is_empty() {
            joined.push(' ');
        }
        joined.push_str(tree.text(k));
    }
    squash(&joined)
}
/// Whether `json.loads` in its strict form, which `_walmart` uses, would refuse a text that `loads` takes.
fn bare_control(text: &str) -> bool {
    let (mut inside, mut escaped) = (false, false);
    text.bytes().any(|b| {
        if !inside {
            inside = b == b'"';
        } else if escaped {
            escaped = false;
        } else if b == b'\\' {
            escaped = true;
        } else if b == b'"' {
            inside = false;
        } else {
            return b < 0x20;
        }
        false
    })
}
fn walmart(tree: &Tree, nodes: &[Id], url: &str, item_id: &str) -> R<Option<J>> {
    let script = nodes.iter().copied().find(|n| {
        tree.name(*n) == "script" && tree.attr(*n, "id") == Some("__NEXT_DATA__") && tree.attr(*n, "type") == Some("application/json")
    });
    let Some(script) = script else { return Ok(None) };
    let text = tree.text_content(script);
    // Only the named primary item is read.
    if chars(&text) > 2_000_000 {
        return Ok(None);
    }
    let Some(read) = loads(&text)? else { return Ok(None) };
    if bare_control(&text) {
        return Ok(None);
    }
    let data = ["props", "pageProps", "initialData", "data"].into_iter().try_fold(&read, |d, k| d.get(k));
    let under = |d: Option<&J>, key: &str| -> J { d.and_then(|d| d.get(key)).cloned().unwrap_or(J::Null) };
    let item = data.and_then(|d| d.get("product"));
    let same = match item.and_then(|i| i.get("usItemId")) {
        Some(J::Str(s)) => s == item_id,
        Some(J::Int(n)) => n.to_string() == item_id,
        Some(J::Long(n)) => n == item_id,
        _ => false,
    };
    let Some(canonical) = item.and_then(|i| i.get("canonicalUrl")).and_then(J::str).filter(|_| same) else { return Ok(None) };
    let Some(target) = clean_url(canonical, url)?.filter(|t| !t.is_empty()) else { return Ok(None) };
    let found = parts(&target)?;
    if found.netloc != parts(url)?.netloc || found.path.trim_end_matches('/').rsplit('/').next() != Some(item_id) {
        return Ok(None);
    }
    let price = item.and_then(|i| i.get("priceInfo")).and_then(|p| p.get("currentPrice"));
    let reviews = data.and_then(|d| d.get("reviews"));
    Ok(Some(map([
        ("name", under(item, "name")),
        ("brand", under(item, "brand")),
        ("description", under(item, "shortDescription")),
        (
            "aggregateRating",
            map([
                ("ratingValue", under(item, "averageRating")),
                ("ratingCount", under(item, "numberOfReviews")),
                ("reviewCount", under(reviews, "reviewsWithTextCount")),
            ]),
        ),
        (
            "offers",
            map([
                ("price", under(price, "price")),
                ("priceCurrency", under(price, "currencyUnit")),
                ("availability", under(item, "availabilityStatus")),
                ("seller", under(item, "sellerDisplayName")),
            ]),
        ),
    ])))
}
fn amazon(tree: &Tree, nodes: &[Id], asin: &str) -> Option<J> {
    // Responsive layouts can repeat IDs in a hidden copy after the desktop item.
    let mut by_id = std::collections::HashMap::new();
    for n in nodes.iter().copied() {
        if let Some(id) = tree.attr(n, "id").filter(|_| tree.boxed(n)) {
            by_id.entry(id).or_insert(n);
        }
    }
    let held = |id: &str| by_id.get(id).copied();
    let title = visible(tree, held("productTitle"));
    if title.is_empty() {
        return None;
    }
    let mut prices: Vec<(&str, Option<&str>)> = vec![];
    for n in nodes.iter().copied().filter(|n| tree.name(*n) == "form") {
        let (mut stated_asin, mut amount, mut currency) = (None, None, None);
        for input in tree.walk(n).filter(|k| tree.name(*k) == "input") {
            let value = Some(tree.at(input, "value"));
            match tree.attr(input, "name") {
                Some("items[0.base][asin]") => stated_asin = value,
                Some("items[0.base][customerVisiblePrice][amount]") => amount = value,
                Some("items[0.base][customerVisiblePrice][currencyCode]") => currency = value,
                _ => {}
            }
        }
        if stated_asin == Some(asin)
            && let Some(amount) = amount.filter(|a| !a.is_empty())
            && !prices.contains(&(amount, currency))
        {
            prices.push((amount, currency));
        }
    }
    let (amount, currency) = if prices.len() == 1 { (Some(prices[0].0), prices[0].1) } else { (None, None) };
    let classed = |n: Id, name: &str| split(tree.at(n, "class")).any(|c| c == name);
    let display = held("corePrice_feature_div")
        .and_then(|region| tree.walk(region).find(|n| classed(*n, "a-offscreen") && tree.boxed(*n)))
        .map_or_else(String::new, |n| visible(tree, Some(n)));
    let merchant = held("merchantInfoFeature_feature_div");
    let seller = merchant
        .filter(|m| {
            tree.walk(*m)
                .filter(|n| classed(*n, "offer-display-feature-label"))
                .any(|n| matches!(&*lower(&visible(tree, Some(n))), "sold by" | "shipper / seller"))
        })
        .and_then(|m| tree.walk(m).find(|n| tree.boxed(*n) && classed(*n, "offer-display-feature-text-message")))
        .map(|n| visible(tree, Some(n)));
    let text = |v: Option<&str>| v.map_or(J::Null, |v| J::Str(v.to_string()));
    Some(map([
        ("name", J::Str(title)),
        ("displayedPrice", J::Str(display)),
        ("description", J::Str(visible(tree, held("feature-bullets")))),
        (
            "offers",
            map([
                ("price", text(amount)),
                ("priceCurrency", text(currency)),
                ("availability", J::Str(visible(tree, held("availability")))),
                ("seller", seller.map_or(J::Null, J::Str)),
            ]),
        ),
    ]))
}

/// `product_shop_item.shop_item`
pub fn shop_item(tree: &Tree, url: &str, nodes: &[Id]) -> R<Option<(String, J)>> {
    let found = parts(url)?;
    let host = found.hostname().unwrap_or_default();
    if matches!(host.as_str(), "www.walmart.com" | "walmart.com") {
        let Some(m) = SHOP_ITEM_1.whole(&found.path) else { return Ok(None) };
        return Ok(walmart(tree, nodes, url, m.at(1))?.map(|item| ("Walmart page state".to_string(), item)));
    }
    if matches!(host.strip_prefix("www.").unwrap_or(&host), "amazon.com" | "amazon.co.uk" | "amazon.de" | "amazon.ca") {
        let Some(m) = SHOP_ITEM_2.search(&found.path) else { return Ok(None) };
        return Ok(amazon(tree, nodes, m.at(1)).map(|item| ("Amazon product page".to_string(), item)));
    }
    Ok(None)
}
