//! `product.fulfillment`: what a shop shows about delivery, place and ratings.
use crate::data::place_own_words::{OWN_PLACE, OWN_STORE};
use crate::data::product_fulfillment::MARKERS;
use crate::fail::R;
use crate::joint::place_own_words::has_marker;
use crate::parcels::place::{place_runs, withhold_text};
use crate::patterns::product_fulfillment::{
    AMAZON_1, AMAZON_2, AMAZON_3, AMAZON_4, LABEL_1, NEIGHBOR_HEADING, SECONDARY, SKU_LABEL, SKU_VALUE, TARGET_1, TARGET_3, WALMART_1, WALMART_2,
};
use crate::py::{capitalize, lower, split, squash, strip};
use crate::tree::{Id, Tree, set};

/// A dict of texts, in the order Python filled it.
pub type Fields = Vec<(String, String)>;

fn get<'a>(fields: &'a Fields, name: &str) -> Option<&'a str> {
    fields.iter().find(|f| f.0 == name).map(|f| f.1.as_str())
}
fn set_default(fields: &mut Fields, name: &str, value: &str) {
    if get(fields, name).is_none() {
        fields.push((name.into(), value.into()));
    }
}

fn neighbor_section(tree: &Tree, n: Id) -> bool {
    if !matches!(tree.name(n), "section" | "div" | "li") {
        return false;
    }
    let first = tree.kids(n).iter().copied().find(|c| tree.name(*c) != "#text" || !strip(tree.text(*c)).is_empty());
    first.is_some_and(|c| matches!(tree.name(c), "h2" | "h3" | "h4") && NEIGHBOR_HEADING.starts(strip(&tree.text_content(c))).is_some())
}

fn left_out(tree: &Tree, n: Id) -> bool {
    if matches!(tree.name(n), "aside" | "footer" | "template" | "script" | "style" | "noscript" | "iframe" | "input" | "textarea" | "select")
        || tree.frame_url(n).is_some_and(|u| !u.is_empty())
        || tree.has(n, "hidden")
        || tree.has(n, "contenteditable")
        || matches!(tree.style(n, "visibility"), Some("hidden" | "collapse"))
        || tree.style(n, "display") == Some("none")
        || tree.style(n, "opacity") == Some("0")
        || neighbor_section(tree, n)
    {
        return true;
    }
    // Every marker pattern needs a letter, so blanks alone never match.
    if MARKERS.iter().all(|k| tree.at(n, k).is_empty()) {
        return false;
    }
    SECONDARY.is(&MARKERS.iter().map(|k| tree.at(n, k)).collect::<Vec<_>>().join(" "))
}

/// `shown(root)`, read to its end: no caller changes anything while it goes.
pub fn shown(tree: &Tree, root: Id) -> Vec<Id> {
    let (mut stack, mut out) = (vec![root], vec![]);
    while let Some(n) = stack.pop() {
        if left_out(tree, n) {
            continue;
        }
        if tree.boxed(n) {
            out.push(n);
        }
        stack.extend(tree.kids(n).iter().rev());
    }
    out
}

pub fn label(tree: &Tree, n: Id) -> String {
    let mut joined = String::new();
    for (i, k) in shown(tree, n).into_iter().filter(|k| tree.name(*k) == "#text").enumerate() {
        if i > 0 {
            joined.push(' ');
        }
        joined.push_str(tree.text(k));
    }
    LABEL_1.sub(&squash(&joined), |m, out| out.push_str(m.all().trim_start_matches(crate::py::space))).into_owned()
}

fn marked<'a>(tree: &'a Tree, nodes: &'a [Id], key: &'a str, values: &'a [&'a str]) -> impl Iterator<Item = Id> + 'a {
    nodes.iter().copied().filter(move |n| tree.attr(*n, key).is_some_and(|v| values.contains(&v)))
}

/// `product_fulfillment.stated_sku`: one labelled item number in the product heading's own section.
pub fn stated_sku(tree: &Tree, root: Id) -> R<String> {
    let mut values: Vec<String> = vec![];
    let mut active = false;
    let add = |values: &mut Vec<String>, v: String| {
        if !values.contains(&v) {
            values.push(v);
        }
    };
    for n in shown(tree, root) {
        if matches!(tree.name(n), "h1" | "h2" | "h3" | "h4" | "h5" | "h6") {
            if active {
                break;
            }
            active = tree.name(n) == "h1";
        }
        if !active {
            continue;
        }
        if split(tree.at(n, "itemprop")).any(|w| w == "sku") {
            let content = tree.at(n, "content");
            let value = if content.is_empty() { label(tree, n) } else { content.to_string() };
            add(&mut values, value);
        } else if tree.kids(n).iter().any(|child| {
            let own = [*child];
            let inner: &[Id] = if tree.name(*child) == "#text" { &own } else { tree.kids(*child) };
            inner.iter().any(|c| tree.name(*c) == "#text" && SKU_LABEL.starts(strip(tree.text(*c))).is_some())
        }) && let Some(m) = SKU_VALUE.whole(&label(tree, n))
        {
            add(&mut values, m.at(1).to_string());
        }
    }
    Ok(if values.len() == 1 { values.remove(0) } else { String::new() })
}

fn first(tree: &Tree, nodes: impl IntoIterator<Item = Id>) -> String {
    nodes.into_iter().map(|n| label(tree, n)).find(|v| !v.is_empty()).unwrap_or_default()
}

/// The one text of a set of texts, when the set has exactly one.
fn only(mut texts: Vec<String>) -> Option<String> {
    texts.sort();
    texts.dedup();
    if texts.len() == 1 { texts.pop() } else { None }
}

fn amazon(tree: &Tree, nodes: &[Id]) -> Fields {
    let mut fields = Fields::new();
    let column = marked(tree, nodes, "id", &["rightCol", "desktop_buybox", "buybox"]).next();
    let inside = column.map(|c| shown(tree, c));
    let purchase = inside.as_deref().unwrap_or(nodes);
    let boxes: Vec<Id> = marked(tree, purchase, "id", &["deliveryBlock_feature_div", "deliveryBlockMessage", "mir-layout-DELIVERY_BLOCK"]).collect();
    for (field, slot) in [("Delivery", "PRIMARY"), ("Delivery option", "SECONDARY")] {
        let region = format!("mir-layout-DELIVERY_BLOCK-slot-{slot}_DELIVERY_MESSAGE_LARGE");
        let mut values = vec![];
        for b in &boxes {
            let held = shown(tree, *b);
            values.extend(marked(tree, &held, "id", &[&region]).map(|r| label(tree, r)).filter(|v| !v.is_empty()));
        }
        if let Some(v) = only(values) {
            set(&mut fields, field, &v);
        }
    }
    // Compact buy boxes sometimes expose only a day. Never fill it from another tile.
    if get(&fields, "Delivery").is_none()
        && let Some(text) = only(boxes.iter().map(|b| label(tree, *b)).filter(|v| !v.is_empty()).collect())
        && AMAZON_3.whole(&text).is_some()
    {
        set(&mut fields, "Delivery", &text);
    }
    let one = first(tree, marked(tree, nodes, "id", &["glow-ingress-line1"]));
    let two = first(tree, marked(tree, nodes, "id", &["glow-ingress-line2"]));
    if AMAZON_1.is(&one) {
        set(&mut fields, "Location", &one);
    } else if !two.is_empty() && !AMAZON_4.is(&two) {
        let value = if matches!(&*lower(&one), "deliver to" | "liefern an" | "livrer \u{e0}") {
            strip(&format!("{one} {two}")).to_string()
        } else {
            two
        };
        set(&mut fields, "Location", &value);
    }
    let ratings = marked(tree, nodes, "id", &["averageCustomerReviews"]).next();
    let inside = ratings.map(|r| shown(tree, r));
    let reviews = inside.as_deref().unwrap_or(nodes);
    for n in marked(tree, reviews, "id", &["acrPopover"]) {
        let stated = [tree.at(n, "title"), tree.at(n, "aria-label")].into_iter().find(|v| !v.is_empty());
        let text = stated.map_or_else(|| label(tree, n), str::to_string);
        if !text.is_empty() {
            set(&mut fields, "Rating", &text);
            break;
        }
    }
    for n in marked(tree, reviews, "id", &["acrCustomerReviewText"]) {
        let stated = tree.at(n, "aria-label");
        let text = if stated.is_empty() { label(tree, n) } else { stated.to_string() };
        if let Some(m) = AMAZON_2.search(&text) {
            let key = if matches!(&*lower(m.at(2)), "review" | "reviews" | "kundenrezensionen" | "avis") { "Reviews" } else { "Ratings" };
            set(&mut fields, key, m.at(1));
            break;
        }
    }
    fields
}
fn walmart(tree: &Tree, nodes: &[Id]) -> Fields {
    let mut fields = Fields::new();
    for b in marked(tree, nodes, "data-testid", &["ip-fulfillment-container-div"]) {
        for slot in ["Pickup", "Delivery", "Shipping"] {
            let id = format!("fulfillment-{slot}-content");
            let held = shown(tree, b);
            let value = first(tree, marked(tree, &held, "id", &[&id]));
            if !value.is_empty() && value != slot {
                set_default(&mut fields, slot, &value);
            }
        }
    }
    for region in marked(tree, nodes, "data-testid", &["reviews-and-ratings"]) {
        let text = label(tree, region);
        if let Some(m) = WALMART_2.search(&text) {
            set(&mut fields, "Rating", m.all());
        }
        for m in WALMART_1.each(&text) {
            set(&mut fields, &capitalize(m.at(2)), m.at(1));
        }
    }
    let location = first(tree, marked(tree, nodes, "data-automation-id", &["fulfillment-banner"]));
    let value = strip(location.strip_prefix("How do you want your items?").unwrap_or(&location));
    if !value.is_empty() {
        set(&mut fields, "Location", value);
    }
    fields
}
fn target(tree: &Tree, nodes: &[Id]) -> Fields {
    let mut fields = Fields::new();
    for b in marked(tree, nodes, "aria-label", &["Fulfillment"]) {
        let held = shown(tree, b);
        for line in marked(tree, &held, "data-test", &["text-quill"]) {
            let text = label(tree, line);
            for (field, prefix) in ["Location", "Pickup", "Delivery"].into_iter().zip(prefixes()) {
                if prefix.is_match(&text).unwrap_or(false) {
                    set_default(&mut fields, field, &text);
                }
            }
            if TARGET_1.starts(&text).is_some() {
                set_default(&mut fields, "Store", &text);
            }
        }
    }
    for region in marked(tree, nodes, "data-test", &["ratingFeedbackContainer"]) {
        let held = shown(tree, region);
        for n in marked(tree, &held, "data-test", &["rating-stars"]) {
            if let Some(m) = TARGET_3.search(tree.at(n, "aria-label")) {
                set(&mut fields, "Rating", m.at(1));
                if !m.at(2).is_empty() {
                    set(&mut fields, "Reviews", m.at(2));
                }
            }
        }
    }
    fields
}
/// The three prefixes of `_target`, which Python hands to `re.match` as texts, so `patterns.rs` has no copy of them.
/// Written by the rules of PLAN.md section 5: `(?i)` spelled out, `\s` with U+001C to U+001F, `\b` by `\w`.
fn prefixes() -> &'static [fancy_regex::Regex; 3] {
    static MADE: std::sync::LazyLock<[fancy_regex::Regex; 3]> = std::sync::LazyLock::new(|| {
        const END: &str = r"(?![\p{L}\p{N}_])";
        const UP: &str = r"(?:[\s\x1c-\x1f])?[Uu][Pp]";
        let pickup = format!(r"[Pp][Ii\x{{130}}\x{{131}}][Cc][Kk\x{{212a}}]{UP}");
        let order = format!(r"[Oo][Rr][Dd][Ee][Rr] {pickup_word}", pickup_word = r"[Pp][Ii\x{130}\x{131}][Cc][Kk\x{212a}][Uu][Pp]");
        [
            format!(r"^[Ss\x{{17f}}][Hh][Ii\x{{130}}\x{{131}}][Pp] [Tt][Oo]{END}"),
            format!(r"^(?:{pickup}|{order}|[Dd][Rr][Ii\x{{130}}\x{{131}}][Vv][Ee] [Uu][Pp]){END}"),
            format!(r"^(?:[Aa][Rr][Rr][Ii\x{{130}}\x{{131}}][Vv][Ee][Ss\x{{17f}}]|[Dd][Ee][Ll][Ii\x{{130}}\x{{131}}][Vv][Ee][Rr][Yy]|[Gg][Ee][Tt] [Ii\x{{130}}\x{{131}}][Tt]){END}"),
        ]
        .map(|p| crate::re::dynamic(&p))
    });
    &MADE
}

fn aliexpress(tree: &Tree, nodes: &[Id]) -> Fields {
    let classed = |n: Id, name: &str| split(tree.at(n, "class")).any(|c| c == name);
    let mut fields = Fields::new();
    for sidebar in nodes.iter().copied().filter(|n| classed(*n, "pdp-body-top-right")) {
        for b in shown(tree, sidebar).into_iter().filter(|n| classed(*n, "dynamic-shipping")) {
            for line in shown(tree, b).into_iter().filter(|n| classed(*n, "dynamic-shipping-line")) {
                let text = label(tree, line);
                if text.starts_with("Delivery:") {
                    set_default(&mut fields, "Delivery", &text);
                } else if text == "Free shipping" {
                    set_default(&mut fields, "Shipping", &text);
                }
            }
        }
    }
    fields
}

/// A field without the reader's own place, should the page pass have missed one.
fn withheld(field: &str, value: &str) -> R<String> {
    let value = withhold_text(value)?;
    if !matches!(field, "Location" | "Store") || has_marker(&value) || place_runs(&value)?.is_empty() {
        return Ok(value);
    }
    Ok(if field == "Location" { OWN_PLACE } else { OWN_STORE }.to_string())
}

/// `product_fulfillment.location_line`
pub fn location_line(tree: &Tree, root: Id, layout: &str) -> R<String> {
    let nodes = shown(tree, root);
    let line = if layout == "target" {
        first(tree, marked(tree, &nodes, "id", &["zip-code-id-btn"]))
    } else {
        get(&shop_fields(tree, &nodes, layout), "Location").unwrap_or("").to_string()
    };
    if line.is_empty() { Ok(line) } else { withheld("Location", &line) }
}

fn shop_fields(tree: &Tree, nodes: &[Id], layout: &str) -> Fields {
    match layout {
        "amazon" => amazon(tree, nodes),
        "walmart" => walmart(tree, nodes),
        "target" => target(tree, nodes),
        "aliexpress" | "aliexpress_us" => aliexpress(tree, nodes),
        "ebay" => {
            let mut fields = Fields::new();
            for (field, kind) in [("Delivery", "delivery"), ("Pickup", "pickup")] {
                let name = format!("ux-labels-values--{kind}");
                for n in nodes.iter().copied().filter(|n| split(tree.at(*n, "class")).any(|c| c == name)) {
                    let text = label(tree, n);
                    if !text.is_empty() {
                        set(&mut fields, field, &text);
                    }
                }
            }
            fields
        }
        _ => Fields::new(),
    }
}

/// `product_fulfillment.fulfillment_fields`
pub fn fulfillment_fields(tree: &Tree, root: Id, layout: &str) -> R<Fields> {
    let nodes = shown(tree, root);
    let mut fields = shop_fields(tree, &nodes, layout);
    if layout == "target" && get(&fields, "Location").is_none() {
        let location = first(tree, marked(tree, &nodes, "id", &["zip-code-id-btn"]));
        if !location.is_empty() {
            set(&mut fields, "Location", &location);
        }
    }
    fields.into_iter().map(|(field, value)| withheld(&field, &value).map(|v| (field, v))).collect()
}
