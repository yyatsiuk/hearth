//! `engine.extract.place.facts`: the block of facts about a page's places.
use super::closures::special_statements;
use super::fields::{self, Data};
use super::hours::{Resolve, maps, regular_hours, scalar, special_hours};
use super::micro::place_item;
use super::text::{link_phone, page_lines, per_site_ratings, stated_status, unique, written_hours};
use super::Line;
use crate::data::place_facts::{EDITORIAL, MAX_DEPARTMENTS, MAX_PLACES, TEXT_MARKERS};
use crate::data::place_types::PLACE_TYPES;
use crate::fail::{Fail, R};
use crate::joint::json::J;
use crate::joint::product_data::elements;
use crate::joint::product_reading;
use crate::joint::structured_data::{ld_documents, ld_items, schema_types};
use crate::page::Page;
use crate::py;
use crate::tree::{Id, Tree};
use crate::when::DateTime;
use std::collections::{HashMap, HashSet};

pub struct PlaceReading {
    pub prefix: String,
    pub source: String,
}
/// What the page's own text says, read once for the whole page.
pub struct Said<'a> {
    pub lines: Vec<Line>,
    pub per_site: bool,
    /// The page is about one place, so its text speaks for that place.
    pub single: bool,
    pub snapshot: &'a Page,
}

fn literal(value: &str) -> String {
    product_reading::literal(value, 400)
}

fn resolver(data: &Data) -> impl Fn(Option<&J>) -> R<J> + '_ {
    move |value| Ok(data.resolve(value).into_owned())
}

pub fn data(tree: &mut Tree, snapshot: &Page) -> R<Data> {
    let nodes = elements(tree, snapshot.root);
    let ld = |n: &Id| tree.name(*n) == "script" && py::lower(tree.at(*n, "type")).split(';').next() == Some("application/ld+json");
    let scripts: Vec<String> = nodes.iter().filter(|n| ld(n)).map(|&n| tree.text_content(n)).collect();
    let documents = ld_documents(scripts.iter().map(String::as_str))?;
    let items: Vec<&J> = documents.iter().flat_map(ld_items).collect();
    let scopes: Vec<(Id, J)> = nodes
        .iter()
        .filter(|&&n| tree.has(n, "itemscope") && tree.at(n, "itemprop").is_empty())
        .map(|&n| (n, J::List(py::split(tree.at(n, "itemtype")).map(|w| J::Str(w.into())).collect())))
        .collect();
    let kinds_of = |item: &J| item.get("@type").map_or_else(Vec::new, |v| schema_types(v).into_iter().map(str::to_string).collect::<Vec<_>>());
    let mut types: HashSet<String> = items.iter().flat_map(|i| kinds_of(i)).collect();
    let mut graph = HashMap::new();
    let mut places = vec![];
    for &item in &items {
        if let (Some(key), J::Map(held)) = (item.get("@id").and_then(J::str), item)
            && held.len() > 1
        {
            graph.insert(key.to_string(), item.clone());
        }
        if kinds_of(item).iter().any(|k| PLACE_TYPES.contains(&k.as_str())) {
            places.push(("JSON-LD".to_string(), item.clone()));
        }
    }
    for (n, stated) in &scopes {
        let kinds = schema_types(stated);
        types.extend(kinds.iter().map(|k| k.to_string()));
        if kinds.iter().any(|k| PLACE_TYPES.contains(k)) {
            places.push(("microdata".to_string(), place_item(tree, *n)?));
        }
    }
    let editorial = types.iter().any(|t| EDITORIAL.contains(&t.as_str()));
    Ok(Data { places, graph, editorial })
}

pub fn department(part: &J, data: &Data) -> R<String> {
    let name = scalar(part.get("name")); // "Pharmacy" names a department well enough
    let hours = regular_hours(part, &resolver(data) as &Resolve)?;
    let mut facts = vec![fields::phone(part, data)];
    facts.extend(hours.into_iter().map(|(label, text)| if label != "Hours as written" { text } else { format!("\"{text}\"") }));
    facts.retain(|f| !f.is_empty());
    if name.is_empty() || facts.is_empty() {
        return Ok(String::new());
    }
    Ok(format!("- **{}** {}", literal(&name), literal(&facts.join(" \u{b7} "))))
}

pub fn departments(item: &J, data: &Data) -> R<Vec<String>> {
    let mut lines = vec![];
    for entry in maps(item.get("department")) {
        let line = department(&data.resolve(Some(entry)), data)?;
        if !line.is_empty() {
            lines.push(line);
        }
    }
    let max = MAX_DEPARTMENTS as usize;
    if lines.len() > max {
        let more = lines.len() - max;
        lines.truncate(max);
        lines.push(format!("- {more} more departments."));
    }
    Ok(lines)
}

/// Status and dated hours first: the data's, then what the page's text states.
pub fn closures(item: &J, data: &Data, page: &Said) -> R<Vec<String>> {
    let mut lines = vec![];
    if page.single {
        let status = stated_status(&page.lines);
        if !status.is_empty() {
            lines.push(format!("- **Status, as the page says** {}", literal(&status)));
        }
    }
    let special = special_hours(item, &resolver(data) as &Resolve)?;
    if !special.is_empty() {
        lines.push(format!("- **Special hours** {}", literal(&special)));
    }
    let (said, more) = if page.single { special_statements(&page.lines) } else { (vec![], 0) };
    if !said.is_empty() {
        lines.push("- **Special hours, as the page writes them**".to_string());
        lines.extend(said.iter().map(|text| format!("  - {}", literal(text))));
        if more > 0 {
            lines.push(format!("  - {more} more dated lines on the page."));
        }
    }
    Ok(lines)
}

pub fn contact_and_hours(tree: &Tree, item: &J, data: &Data, page: &Said) -> R<Vec<String>> {
    let mut lines = vec![];
    let place = fields::address(item, data)?;
    if !place.is_empty() {
        lines.push(format!("- **Address** {}", literal(&place)));
    }
    let number = fields::phone(item, data);
    if !number.is_empty() {
        lines.push(format!("- **Phone** {}", literal(&number)));
    } else if page.single {
        let linked = link_phone(tree, page.snapshot);
        if !linked.is_empty() {
            lines.push(format!("- **Phone, from the page's link** {}", literal(&linked)));
        }
    }
    let hours = regular_hours(item, &resolver(data) as &Resolve)?;
    lines.extend(hours.iter().map(|(label, text)| format!("- **{label}** {}", literal(text))));
    if hours.is_empty() && page.single {
        let written = written_hours(&page.lines);
        if !written.is_empty() {
            lines.push(format!("- **Hours, as the page's text writes them** {}", literal(&written)));
        }
    }
    Ok(lines)
}

pub fn block(tree: &Tree, item: &J, data: &Data, page: &Said, read_on: &str) -> R<Vec<String>> {
    let mut out = vec![format!("**Place** {} ({})", literal(&fields::real_name(item)), fields::kind(item))];
    let mut timed = closures(item, data, page)?;
    timed.extend(contact_and_hours(tree, item, data, page)?);
    let hours = timed.iter().filter(|l| l.starts_with("- **")).any(|l| py::fold(l.split("**").nth(1).unwrap_or("")).contains("hours"));
    if !read_on.is_empty() && hours {
        timed.push(format!("- **Read by hearth on** {read_on}"));
    }
    out.extend(timed);
    let rest = [
        ("Rating", fields::rating(item, data, page.per_site)),
        ("Ratings by source", fields::ratings_by_source(item, data)),
        ("Price range", scalar(item.get("priceRange"))),
        ("Coordinates", fields::geo(item, data)),
    ];
    out.extend(rest.iter().filter(|r| !r.1.is_empty()).map(|(k, v)| format!("- **{k}** {}", literal(v))));
    out.extend(departments(item, data)?);
    Ok(out)
}

/// The capture's own time, a field of the page value: the reader never reads the clock.
pub fn read_on(snapshot: &Page) -> R<String> {
    const WEEK: [&str; 7] = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
    let unread = Fail::Python("a capture time this port cannot read");
    let captured = DateTime::parse(&snapshot.captured_at).ok_or(unread.clone())?;
    let moment = if captured.offset.is_some() { captured.utc().ok_or(unread)? } else { captured };
    Ok(format!("{}, {} (UTC)", WEEK[moment.date.weekday() as usize], moment.date.iso()))
}

/// Places with a real name and an address or a phone, each once.
pub fn places(data: &Data) -> R<Vec<(&str, &J)>> {
    let mut seen = HashSet::new();
    let mut chosen = vec![];
    for (source, item) in &data.places {
        let (name, place) = (fields::real_name(item), fields::address(item, data)?);
        if name.is_empty() || (place.is_empty() && fields::phone(item, data).is_empty()) {
            continue; // a type word or a bare name says nothing a visitor can use
        }
        if seen.insert((py::fold(&name), place)) {
            chosen.push((source.as_str(), item));
        }
    }
    Ok(chosen)
}

pub fn place_reading(tree: &mut Tree, snapshot: &Page) -> R<Option<PlaceReading>> {
    let data = data(tree, snapshot)?;
    if data.editorial || data.places.is_empty() {
        return Ok(None);
    }
    let places = places(&data)?;
    if places.is_empty() {
        return Ok(None);
    }
    let lines = page_lines(tree, snapshot)?;
    let per_site = per_site_ratings(&lines);
    let page = Said { lines, per_site, single: places.len() == 1, snapshot };
    let mut read_on = read_on(snapshot)?;
    let max = MAX_PLACES as usize;
    let mut blocks = vec![];
    for (_, item) in places.iter().take(max) {
        let lines = block(tree, item, &data, &page, &read_on)?;
        if lines.iter().any(|line| line.starts_with("- **Read by hearth on**")) {
            read_on.clear(); // said once, under the first hours shown
        }
        blocks.push(lines.join("\n"));
    }
    if places.len() > max {
        blocks.push(format!("*{} places on this page; the first {max} are shown.*", places.len()));
    }
    let source = unique(places.iter().map(|p| p.0)).join(" and ");
    let quoted = TEXT_MARKERS.iter().any(|m| blocks.iter().any(|b| b.contains(m)));
    let marked = if quoted { " and, where marked, its text" } else { "" };
    let closing = format!("*Place facts from this page's own structured data ({source}){marked}.*");
    Ok(Some(PlaceReading { prefix: format!("{}\n\n{closing}", blocks.join("\n\n")), source }))
}
