//! `engine.extract.place.fields`: the values one place's structured data states.
use super::hours::{maps, scalar};
use crate::data::place_fields::{MAX_HOPS, MAX_SOURCES, TYPE_WORDS};
use crate::data::place_types::PLACE_TYPES;
use crate::fail::R;
use crate::joint::json::J;
use crate::patterns::place_fields::{DIGITS, REVIEW_SITES};
use crate::py;
use std::borrow::Cow;
use std::collections::HashMap;

pub struct Data {
    /// Where each was stated, and the item.
    pub places: Vec<(String, J)>,
    pub graph: HashMap<String, J>,
    pub editorial: bool,
}

static NOTHING: J = J::Map(Vec::new());

impl Data {
    pub fn resolve<'a>(&'a self, value: Option<&'a J>) -> Cow<'a, J> {
        let Some(value) = value else { return Cow::Borrowed(&NOTHING) };
        if let Some(held) = value.str().and_then(|s| self.graph.get(s)) {
            return Cow::Borrowed(held); // an address given as a reference by URL (costco.com)
        }
        let J::Map(own) = value else { return Cow::Borrowed(&NOTHING) };
        if let Some(J::Map(held)) = value.get("@id").and_then(J::str).and_then(|r| self.graph.get(r)) {
            let mut merged = held.clone();
            for (key, v) in own {
                match merged.iter_mut().find(|f| f.0 == *key) {
                    Some(f) => f.1 = v.clone(),
                    None => merged.push((key.clone(), v.clone())),
                }
            }
            return Cow::Owned(J::Map(merged));
        }
        Cow::Borrowed(value)
    }
}

pub fn real_name(item: &J) -> String {
    let name = scalar(item.get("name"));
    if TYPE_WORDS.contains(&py::fold(&name.replace(' ', "")).as_str()) { String::new() } else { name }
}

pub fn kind(item: &J) -> String {
    let values = item.get("@type").map_or(&[][..], J::each);
    let kinds: Vec<&str> = values
        .iter()
        .filter_map(J::str)
        .map(|v| v.rsplit('/').next().unwrap_or("").rsplit(':').next().unwrap_or(""))
        .flat_map(py::split)
        .filter(|n| PLACE_TYPES.contains(n))
        .collect();
    let specific = kinds.iter().find(|k| **k != "LocalBusiness");
    specific.or(kinds.first()).map_or("LocalBusiness", |k| *k).to_string()
}

fn postal(value: Option<&J>, data: &Data, hops: i64) -> R<String> {
    let empty = J::Str(String::new());
    let mut value = value;
    if let Some(J::List(list)) = value {
        value = Some(maps(value).first().copied().or(list.first()).unwrap_or(&empty));
    }
    if let Some(text) = value.and_then(J::str)
        && !data.graph.contains_key(text)
    {
        if text.contains("://") {
            return Ok(String::new());
        }
        let lines: Vec<String> = py::lines(text).into_iter().map(py::squash).filter(|l| !l.is_empty()).collect();
        return Ok(lines.join(", "));
    }
    let address = data.resolve(value);
    if address.get("streetAddress").is_none()
        && let Some(inner @ (J::Map(_) | J::Str(_))) = address.get("address")
    {
        // A Place given as the location; one that refers back to itself states no address.
        return if hops == 0 { Ok(String::new()) } else { postal(Some(inner), data, hops - 1) };
    }
    let country = address.get("addressCountry");
    let region = [scalar(address.get("addressRegion")), scalar(address.get("postalCode"))];
    let region = region.into_iter().filter(|s| !s.is_empty()).collect::<Vec<_>>().join(" ");
    let parts = [
        scalar(address.get("streetAddress")),
        scalar(address.get("addressLocality")),
        region,
        scalar(match country {
            Some(c) if c.is_map() => c.get("name"),
            other => other,
        }),
    ];
    Ok(parts.into_iter().filter(|p| !p.is_empty()).collect::<Vec<_>>().join(", "))
}

/// The address, or the location's when the address field is empty (costco.com).
pub fn address(item: &J, data: &Data) -> R<String> {
    let own = postal(item.get("address"), data, MAX_HOPS)?;
    if own.is_empty() { postal(item.get("location"), data, MAX_HOPS) } else { Ok(own) }
}

/// A phone, or "" for a list of different numbers that are not this place's one.
pub fn one_number(value: Option<&J>) -> String {
    let mut numbers: Vec<(String, String)> = vec![];
    for v in value.map_or(&[][..], J::each) {
        let shown = v.scalar();
        if shown.is_empty() {
            continue;
        }
        let all = DIGITS.all(&shown).concat();
        let key = py::tail(&all, 10);
        match numbers.iter_mut().find(|n| n.0 == key) {
            Some(n) => n.1 = shown,
            None => numbers.push((key.to_string(), shown)),
        }
    }
    if numbers.len() == 1 { numbers.remove(0).1 } else { String::new() }
}

pub fn phone(item: &J, data: &Data) -> String {
    let location = data.resolve(item.get("location"));
    let mut found = one_number(item.get("telephone"));
    if found.is_empty() {
        found = one_number(location.get("telephone"));
    }
    if found.is_empty() {
        let points = maps(item.get("contactPoint")).into_iter();
        found = points.map(|p| one_number(data.resolve(Some(p)).get("telephone"))).find(|t| !t.is_empty()).unwrap_or_default();
    }
    found
}

pub fn source(rating: &J, data: &Data) -> String {
    for key in ["author", "publisher", "provider"] {
        let stated = rating.get(key);
        let named = data.resolve(stated.filter(|v| v.is_map()));
        let mut name = scalar(named.get("name"));
        if name.is_empty() {
            name = scalar(stated);
        }
        if !name.is_empty() {
            return name;
        }
    }
    String::new()
}

/// The aggregate rating as the data states it, with its source when the data names one.
pub fn rating(item: &J, data: &Data, per_site_text: bool) -> String {
    let stated = data.resolve(item.get("aggregateRating"));
    let mut value = scalar(stated.get("ratingValue"));
    let source = source(&stated, data);
    if value.is_empty() || (per_site_text && source.is_empty()) {
        return String::new();
    }
    let scale = scalar(stated.get("bestRating"));
    if !scale.is_empty() {
        value = format!("{value} out of {scale}");
    }
    let mut parts = vec![value];
    for (key, label) in [("reviewCount", "reviews"), ("ratingCount", "ratings")] {
        let n = scalar(stated.get(key));
        if !n.is_empty() {
            parts.push(format!("{n} {label}"));
        }
    }
    let origin = if source.is_empty() { "from the page's own data".to_string() } else { format!("{source}, from the page's own data") };
    format!("{} ({origin})", parts.join(" \u{b7} "))
}

/// Whether "Organization" stands in `str(value)`.
fn organization(value: &J) -> bool {
    match value {
        J::Str(s) => s.contains("Organization"),
        J::List(l) => l.iter().any(organization),
        J::Map(m) => m.iter().any(|(k, v)| k.contains("Organization") || organization(v)),
        _ => false,
    }
}

/// Per-site ratings the data attributes to a review site, never to a person.
pub fn ratings_by_source(item: &J, data: &Data) -> String {
    let mut found: Vec<(String, String)> = vec![];
    for entry in maps(item.get("review")) {
        let review = data.resolve(Some(entry));
        let author = data.resolve(review.get("author"));
        let name = scalar(author.get("name"));
        let site = author.get("@type").is_some_and(organization) || REVIEW_SITES.starts(&name).is_some();
        let value = scalar(data.resolve(review.get("reviewRating")).get("ratingValue"));
        if !name.is_empty() && !value.is_empty() && site && !found.iter().any(|f| f.0 == name) {
            found.push((name, value));
        }
    }
    let shown: Vec<String> = found.iter().take(MAX_SOURCES as usize).map(|(k, v)| format!("{k} {v}")).collect();
    if shown.is_empty() { String::new() } else { format!("{} (from the page's own data)", shown.join(" \u{b7} ")) }
}

/// `float(text)` of a text with no blanks at its ends.
fn float(text: &str) -> Option<f64> {
    let mut plain = String::new();
    let mut held = text.chars().peekable();
    let mut digit_before = false;
    while let Some(c) = held.next() {
        if py::decimal(c) {
            plain.push(char::from_digit(py::digit_value(c)?, 10)?);
            digit_before = true;
            continue;
        }
        // An underscore stands only between two digits.
        if c == '_' {
            if !digit_before || !held.peek().is_some_and(|n| py::decimal(*n)) {
                return None;
            }
        } else {
            plain.push(c);
        }
        digit_before = false;
    }
    plain.parse().ok()
}

pub fn coordinate(value: Option<&J>) -> String {
    let text = scalar(value);
    let Some(number) = float(py::strip(&text)) else { return String::new() };
    if number.is_nan() {
        return "nan".into();
    }
    // Floating noise in the page's own number ("-121.88525579999998") says nothing more.
    format!("{number:.7}").trim_end_matches('0').trim_end_matches('.').to_string()
}

pub fn geo(item: &J, data: &Data) -> String {
    let stated = data.resolve(item.get("geo"));
    let (latitude, longitude) = (coordinate(stated.get("latitude")), coordinate(stated.get("longitude")));
    if latitude.is_empty() || longitude.is_empty() { String::new() } else { format!("{latitude}, {longitude}") }
}
