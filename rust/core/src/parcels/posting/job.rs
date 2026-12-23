//! `engine.extract.posting.board_line`, `data`, `facts` and `panel`.
use super::text::{chips, expired, open_dates, page_text, relative_posted, statements, Chip, PageText};
use crate::data::posting_board_line::{BOARDS, OPENING_CHARS};
use crate::data::posting_data::{EDITORIAL, TYPES, UNITS};
use crate::data::posting_facts::TEXT_MARKERS;
use crate::data::posting_panel::{HEADINGS, MIN_FIELDS};
use crate::fail::{Fail, R};
use crate::joint::json::J;
use crate::joint::product_data::{elements, micro_item, objects};
use crate::joint::product_reading::literal;
use crate::joint::structured_data::{ld_documents, ld_items, schema_types};
use crate::names::t;
use crate::page::Page;
use crate::patterns::posting_board_line::{STATED, TOKEN};
use crate::patterns::posting_data::{KEY_1, US_DATE};
use crate::patterns::posting_facts::{AMOUNT, BOARD_POSTING, JOB_PATH, K};
use crate::patterns::posting_panel::{FIELDS_1, FIELDS_2, FIELDS_3, FIELDS_4, FIELDS_5, FIELDS_6, GRADE_TAIL};
use crate::py::{chars, decimal, digit_value, fold, head, lower, split, squash, strip, thousands, upper};
use crate::tree::{Id, Tree};
use crate::url::{urlsplit, Split};
use crate::value::V;
use crate::when::{Date, DateTime};
use std::collections::HashSet;

pub fn call(tree: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    Some(match name {
        "posting_board_line.board_line" => board_line(a.get("url").str(), a.get("markdown").str()).map(V::from),
        "posting_data.posting_data" => posting_data(tree, &a.get("snapshot").into()).map(|d| d.map_or(V::None, V::from)),
        "posting_data.stated_date" => stated_date(&J::from(a.get("value"))).map(V::from),
        "posting_facts.posting_reading" => posting_reading(tree, &a.get("snapshot").into()).map(|r| r.map_or(V::None, V::from)),
        "posting_panel.overview_panel" => Ok(overview_panel(tree, a.get("snapshot").get("root").node()).map_or(V::None, V::from)),
        _ => return None,
    })
}
fn parts(url: &str) -> R<Split> {
    urlsplit(url)?.ok_or(Fail::Python("an address Python cannot split"))
}

// --- board_line ------------------------------------------------------------------------------

/// One line for a board's front page that lists more than it shows.
pub fn board_line(url: &str, markdown: &str) -> R<String> {
    let parts = parts(url)?;
    let Some(token) = TOKEN.starts(&parts.path) else { return Ok(String::new()) };
    if !BOARDS.contains(&lower(&parts.hostname().unwrap_or_default()).as_ref()) || !parts.query.is_empty() {
        return Ok(String::new());
    }
    let Some(stated) = STATED.search(head(markdown, OPENING_CHARS as usize)) else { return Ok(String::new()) };
    let total = crate::py::int(&stated.at(1).replace(',', "")).ok_or(Fail::Python("a count of jobs too long to read"))?;
    let token = token.at(1);
    let blank = r"\s\x1c-\x1f";
    let links = crate::re::dynamic(&format!(r"\]\((https?://[^){blank}]*/{token}/[^){blank}/][^){blank}]*)\)"));
    let mut found = HashSet::new();
    for m in links.captures_iter(markdown) {
        let m = m.map_err(|_| Fail::Python("a board page the pattern engine gave up on"))?;
        found.insert(m.get(1).map_or("", |g| g.as_str()));
    }
    let shown = found.len() as i64;
    if shown >= total {
        return Ok(String::new());
    }
    Ok(format!("This board lists {} jobs and the text read holds {} of them.", thousands(total), thousands(shown)))
}

// --- data ------------------------------------------------------------------------------------

pub struct Salary {
    currency: String,
    low: Option<f64>,
    high: Option<f64>,
    unit: &'static str,
}
impl Salary {
    fn text(&self) -> String {
        let mut amounts: Vec<String> = vec![];
        for v in [self.low, self.high].into_iter().flatten() {
            let shown = money(v);
            if !amounts.contains(&shown) {
                amounts.push(shown);
            }
        }
        let span = amounts.join("-");
        [self.currency.as_str(), &span, self.unit].into_iter().filter(|p| !p.is_empty()).collect::<Vec<_>>().join(" ")
    }
}
impl From<Salary> for V {
    fn from(s: Salary) -> V {
        V::rec("Salary", vec![("currency", s.currency.into()), ("low", s.low.into()), ("high", s.high.into()), ("unit", s.unit.into())])
    }
}
pub struct PostingData {
    title: String,
    employer: String,
    places: Vec<String>,
    remote: bool,
    employment: Vec<String>,
    salary: Option<Salary>,
    estimate: Option<Salary>,
    posted: Option<Date>,
    valid_through: Option<Date>,
}
impl From<PostingData> for V {
    fn from(d: PostingData) -> V {
        V::rec("PostingData", vec![
            ("title", d.title.into()), ("employer", d.employer.into()), ("places", d.places.into()), ("remote", d.remote.into()),
            ("employment", d.employment.into()), ("salary", d.salary.into()), ("estimate", d.estimate.into()),
            ("posted", d.posted.into()), ("valid_through", d.valid_through.into()),
        ])
    }
}
pub fn money(value: f64) -> String {
    if !value.is_finite() {
        return crate::py::float_text(value);
    }
    let digits = if value.fract() == 0.0 { format!("{value:.0}") } else { format!("{value:.2}") };
    let (sign, digits) = digits.split_at(usize::from(digits.starts_with('-')));
    let (whole, rest) = digits.split_at(digits.find('.').unwrap_or(digits.len()));
    let mut out = sign.to_string();
    for (i, c) in whole.chars().enumerate() {
        if i > 0 && (whole.len() - i) % 3 == 0 {
            out.push(',');
        }
        out.push(c);
    }
    out + rest
}
/// The rest of an ISO time after the date: "T05:00:00.000Z". None for a form this does not know.
fn iso_time(s: &str) -> Option<()> {
    let mut chars = s.chars();
    chars.next()?;
    let mut s = chars.as_str().as_bytes();
    let two = |s: &mut &[u8], top: u8| -> Option<()> {
        let (a, b) = (*s.first()?, *s.get(1)?);
        if !a.is_ascii_digit() || !b.is_ascii_digit() || (a - b'0') * 10 + b - b'0' > top {
            return None;
        }
        *s = &s[2..];
        Some(())
    };
    let clock = |s: &mut &[u8]| -> Option<()> {
        two(s, 23)?;
        for top in [59, 59] {
            if s.first() != Some(&b':') {
                return Some(());
            }
            *s = &s[1..];
            two(s, top)?;
        }
        if matches!(s.first(), Some(b'.' | b',')) {
            let n = s[1..].iter().take_while(|b| b.is_ascii_digit()).count();
            if n == 0 {
                return None;
            }
            *s = &s[1 + n..];
        }
        Some(())
    };
    clock(&mut s)?;
    match s.first() {
        None => Some(()),
        Some(b'Z') => (s.len() == 1).then_some(()),
        Some(b'+' | b'-') => {
            s = &s[1..];
            clock(&mut s)?;
            s.is_empty().then_some(())
        }
        Some(_) => None,
    }
}
/// `datetime.fromisoformat(text).date()`: None where it raises.
fn iso_date(text: &str) -> R<Option<Date>> {
    let odd = Err(Fail::Python("a date written in another ISO form"));
    let b = text.as_bytes();
    let digits = |from: usize, to: usize| b.get(from..to).is_some_and(|x| x.iter().all(u8::is_ascii_digit));
    if !digits(0, 4) {
        return Ok(None);
    }
    if b.get(4) != Some(&b'-') {
        return if digits(4, 8) || b.get(4) == Some(&b'W') { odd } else { Ok(None) };
    }
    if b.get(5) == Some(&b'W') {
        return odd;
    }
    if !(digits(5, 7) && b.get(7) == Some(&b'-') && digits(8, 10)) {
        return Ok(None);
    }
    let day = Date::parse(&text[..10]);
    if day.is_none() || text.len() == 10 {
        return Ok(day);
    }
    if iso_time(&text[10..]).is_some() { Ok(day) } else { odd }
}
/// ISO or US ("11/24/2026") dates.
pub fn stated_date(value: &J) -> R<Option<Date>> {
    let text = value.scalar();
    if let Some(m) = US_DATE.starts(&text) {
        let n = |i: usize| crate::py::int(m.at(i)).unwrap_or(0);
        return Ok(Date::new(n(3), n(1), n(2)));
    }
    iso_date(&text.replace('Z', "+00:00"))
}
/// Python's `float(text)` of a line: None where it raises.
fn number_of(text: &str) -> R<Option<f64>> {
    if text.chars().any(|c| c == '_' || (!c.is_ascii() && decimal(c))) {
        return Err(Fail::Python("a number written with underscores or other digits"));
    }
    Ok(strip(text).parse::<f64>().ok())
}
fn number(value: Option<&J>) -> R<Option<f64>> {
    let text = value.map_or_else(String::new, J::scalar).replace(',', "");
    Ok(number_of(&text)?.filter(|n| *n > 0.0))
}
fn salary(value: Option<&J>) -> R<Option<Salary>> {
    let Some(value) = value.filter(|v| v.is_map()) else { return Ok(None) };
    let amount = value.get("value");
    let nested = amount.filter(|a| a.is_map());
    let stated = |name: &str| match nested {
        Some(m) => m.get(name),
        None => amount.filter(|_| name == "value"),
    };
    let low = match number(stated("minValue"))? {
        Some(n) => Some(n),
        None => number(stated("value"))?,
    };
    let high = number(stated("maxValue"))?;
    if low.is_none() && high.is_none() {
        return Ok(None);
    }
    let unit = stated("unitText").filter(|u| u.truth()).or_else(|| value.get("unitText"));
    let unit = upper(&unit.map_or_else(String::new, J::scalar));
    let unit = UNITS.iter().find(|u| u.0 == unit).map_or("", |u| u.1);
    Ok(Some(Salary { currency: value.get("currency").map_or_else(String::new, J::scalar), low, high, unit }))
}
fn scalar(value: Option<&J>) -> String {
    value.map_or_else(String::new, J::scalar)
}
fn name(value: Option<&J>) -> String {
    match value.and_then(|v| objects(v).first().copied()) {
        Some(named) => scalar(named.get("name")),
        None => scalar(value),
    }
}
fn place(value: &J) -> String {
    let address = value.get("address").unwrap_or(value);
    if let Some(s) = address.str() {
        return squash(s);
    }
    if !address.is_map() {
        return String::new();
    }
    let country = address.get("addressCountry");
    let country = country.and_then(|c| if c.is_map() { c.get("name") } else { Some(c) });
    let parts = [scalar(address.get("addressLocality")), scalar(address.get("addressRegion")), scalar(country)];
    parts.into_iter().filter(|p| !p.is_empty()).collect::<Vec<_>>().join(", ")
}
fn parse(item: &J) -> R<PostingData> {
    let mut places: Vec<String> = vec![];
    for found in item.get("jobLocation").map(objects).unwrap_or_default() {
        let p = place(found);
        if !p.is_empty() && !places.contains(&p) {
            places.push(p);
        }
    }
    let kinds = item.get("employmentType").map_or(&[][..], J::each);
    let employment = kinds.iter().filter_map(|k| {
        let key = upper(&k.scalar());
        TYPES.iter().find(|t| t.0 == key).map(|t| t.1.to_string())
    });
    let date = |name: &str| item.get(name).map_or(Ok(None), stated_date);
    Ok(PostingData {
        title: scalar(item.get("title")),
        employer: name(item.get("hiringOrganization")),
        places,
        remote: upper(&scalar(item.get("jobLocationType"))).contains("TELECOMMUTE"),
        employment: employment.collect(),
        salary: salary(item.get("baseSalary"))?,
        estimate: salary(item.get("estimatedSalary"))?,
        posted: date("datePosted")?,
        valid_through: date("validThrough")?,
    })
}
fn key(text: &str) -> String {
    KEY_1.all(&fold(text)).join(" ")
}
fn headings(tree: &Tree, root: Id, title: &str) -> Vec<String> {
    let named = elements(tree, root).into_iter().filter(|n| tree.tag(*n) == t::H1).map(|n| key(&tree.text_content(n)));
    named.chain([key(title)]).filter(|k| !k.is_empty()).collect()
}
/// The one JobPosting that is the page's subject, or None.
pub fn posting_data(tree: &Tree, snapshot: &Page) -> R<Option<PostingData>> {
    let nodes = elements(tree, snapshot.root);
    let scripts: Vec<String> = nodes.iter().filter(|n| tree.tag(**n) == t::SCRIPT && lower(tree.at(**n, "type")).contains("ld+json")).map(|n| tree.text_content(*n)).collect();
    let documents = ld_documents(scripts.iter().map(String::as_str))?;
    let items: Vec<&J> = documents.iter().flat_map(ld_items).collect();
    let kind = |i: &J| i.get("@type").map(|t| schema_types(t).into_iter().map(str::to_string).collect::<Vec<_>>()).unwrap_or_default();
    let kinds: Vec<Vec<String>> = items.iter().map(|i| kind(i)).collect();
    let mut postings: Vec<J> = items.iter().zip(&kinds).filter(|(_, k)| k.iter().any(|t| t == "JobPosting")).map(|(i, _)| (*i).clone()).collect();
    for n in &nodes {
        if tree.has(*n, "itemscope") && tree.at(*n, "itemprop").is_empty() {
            let types = J::List(split(tree.at(*n, "itemtype")).map(|s| J::Str(s.into())).collect());
            if schema_types(&types).contains(&"JobPosting") {
                postings.push(micro_item(tree, *n));
            }
        }
    }
    if kinds.iter().flatten().any(|t| EDITORIAL.contains(&t.as_str())) || postings.is_empty() {
        return Ok(None);
    }
    let mut titled: Vec<(String, &J)> = vec![];
    for p in &postings {
        let title = scalar(p.get("title"));
        if title.is_empty() {
            continue;
        }
        let k = key(&title);
        match titled.iter_mut().find(|x| x.0 == k) {
            Some(x) => x.1 = p,
            None => titled.push((k, p)),
        }
    }
    if titled.len() != 1 || postings.len() > 2 {
        return Ok(None);
    }
    let headings = headings(tree, snapshot.root, &snapshot.title);
    let (k, p) = &titled[0];
    let named = headings.iter().any(|h| h.contains(k.as_str()) || (chars(h) >= 12 && k.contains(h.as_str())));
    if named { parse(p).map(Some) } else { Ok(None) }
}

// --- panel -----------------------------------------------------------------------------------

pub struct Field {
    kind: &'static str,
    label: String,
    value: String,
}
pub struct Panel {
    name: String,
    fields: Vec<Field>,
}
impl From<Field> for V {
    fn from(f: Field) -> V {
        V::rec("Field", vec![("kind", f.kind.into()), ("label", f.label.into()), ("value", f.value.into())])
    }
}
impl From<Panel> for V {
    fn from(p: Panel) -> V {
        V::rec("Panel", vec![("name", p.name.into()), ("fields", p.fields.into())])
    }
}
fn text_of(tree: &Tree, n: Id) -> String {
    squash(&tree.text_content(n))
}
fn pairs(tree: &Tree, dl: Id, drawn: bool) -> Vec<Field> {
    let rules = [("pay", &FIELDS_1), ("grade", &FIELDS_2), ("dates", &FIELDS_3), ("place", &FIELDS_4), ("type", &FIELDS_5), ("remote", &FIELDS_6)];
    let mut found = vec![];
    let mut label = String::new();
    for &child in tree.kids(dl) {
        if drawn && !tree.boxed(child) {
            continue;
        }
        if tree.name(child) == "dt" {
            label = text_of(tree, child).trim_end_matches(':').to_string();
        } else if tree.name(child) == "dd" && !label.is_empty() {
            let kind = rules.iter().find(|r| r.1.starts(&label).is_some()).map_or("", |r| r.0);
            let mut value = text_of(tree, child);
            if kind == "grade" {
                value = GRADE_TAIL.put(&value, "").into_owned();
            }
            if !kind.is_empty() && !value.is_empty() {
                found.push(Field { kind, label: label.clone(), value: head(&value, 200).to_string() });
            }
            label.clear();
        }
    }
    found
}
/// The last heading met before the panel, in page order.
fn heading_before(tree: &Tree, root: Id, target: Id) -> String {
    let mut last = String::new();
    for n in tree.walk(root) {
        if n == target {
            return last;
        }
        if HEADINGS.has(tree.tag(n)) {
            last = text_of(tree, n);
        }
    }
    last
}
/// The page's first drawn group of `<dl>`s holding at least two posting fields.
pub fn overview_panel(tree: &Tree, root: Id) -> Option<Panel> {
    let drawn = tree.walk(root).any(|n| tree.boxed(n));
    for node in tree.walk(root) {
        let lists: Vec<Id> = tree.kids(node).iter().copied().filter(|c| tree.name(*c) == "dl" && (!drawn || tree.boxed(*c))).collect();
        if lists.is_empty() {
            continue;
        }
        let fields: Vec<Field> = lists.iter().flat_map(|dl| pairs(tree, *dl, drawn)).collect();
        if fields.iter().map(|f| f.kind).collect::<HashSet<_>>().len() as i64 >= MIN_FIELDS {
            return Some(Panel { name: heading_before(tree, root, lists[0]), fields });
        }
    }
    None
}

// --- facts -----------------------------------------------------------------------------------

pub struct PostingReading {
    prefix: String,
    source: String,
    expired: String,
}
impl From<PostingReading> for V {
    fn from(r: PostingReading) -> V {
        V::rec("PostingReading", vec![("prefix", r.prefix.into()), ("source", r.source.into()), ("expired", r.expired.into())])
    }
}
fn read_date(snapshot: &Page) -> R<Date> {
    let at = DateTime::parse(&snapshot.captured_at).ok_or(Fail::Python("a capture time that cannot be read"))?;
    let at = if at.offset.is_some() { at.utc().ok_or(Fail::Python("a capture time out of range"))? } else { at };
    Ok(at.date)
}
/// The amounts a chip states, with "250K" written out.
fn numbers(text: &str) -> R<Vec<f64>> {
    let ascii = |s: &str| s.chars().map(|c| digit_value(c).and_then(|d| char::from_digit(d, 10)).unwrap_or(c)).collect::<String>();
    let mut endless = false;
    let text = K.sub(text, |m, out| {
        let value = (ascii(m.at(1)).parse::<f64>().unwrap_or(f64::INFINITY) * 1000.0).round_ties_even();
        endless |= !value.is_finite();
        out.push_str(&money(value));
    });
    if endless {
        return Err(Fail::Python("an amount too large to read"));
    }
    Ok(AMOUNT.all(&text).iter().map(|n| ascii(&n.replace(',', "")).parse().unwrap_or(f64::INFINITY)).collect())
}
fn agrees(salary: &Salary, chip: &str) -> R<bool> {
    let stated: Vec<f64> = [salary.low, salary.high].into_iter().flatten().collect();
    Ok(!stated.is_empty() && numbers(chip)? == stated)
}
fn pay(data: Option<&PostingData>, panel: Option<&Panel>, text: &PageText) -> R<Vec<String>> {
    let mut head = chips(text);
    let mut lines = vec![];
    let line = |v: &str| literal(v, 400);
    if let Some(salary) = data.and_then(|d| d.salary.as_ref()) {
        let mut agreeing: Vec<Chip> = vec![];
        for c in &head {
            if agrees(salary, &c.text)? {
                agreeing.push(c.clone());
            }
        }
        let whose = if agreeing.is_empty() { "the page's data" } else { "the page's data; its head block agrees" };
        lines.push(format!("- **Pay** {} ({whose})", line(&salary.text())));
        head.retain(|c| !agreeing.contains(c));
    }
    if let Some(estimate) = data.and_then(|d| d.estimate.as_ref()) {
        lines.push(format!("- **Pay, the job site's estimate** {}", line(&estimate.text())));
    }
    let fields = panel.map_or(&[][..], |p| &p.fields[..]);
    for field in fields.iter().filter(|f| f.kind == "pay") {
        let name = match panel {
            Some(p) if !p.name.is_empty() => format!("{}: {}", p.name, field.label),
            _ => field.label.clone(),
        };
        lines.push(format!("- **Pay** {} (the page's {})", line(&field.value), line(&name)));
    }
    for chip in &head {
        let whose = if chip.estimate { "the job site's estimate" } else { "the page's head block" };
        lines.push(format!("- **Pay** {} ({whose})", line(&chip.text)));
    }
    let shown: HashSet<String> = chips(text).into_iter().map(|c| c.text).chain(fields.iter().map(|f| f.value.clone())).collect();
    let (said, more) = statements(text, &shown);
    lines.extend(said.iter().map(|s| format!("- **Pay, as the posting writes it** \"{}\"", line(s))));
    if more > 0 {
        lines.push(format!("- {more} more pay sentences in the posting."));
    }
    Ok(lines)
}
fn fields<'a>(panel: Option<&'a Panel>, kind: &'a str) -> impl Iterator<Item = &'a Field> {
    panel.into_iter().flat_map(|p| &p.fields).filter(move |f| f.kind == kind)
}
fn who_and_where(data: Option<&PostingData>, panel: Option<&Panel>) -> Vec<String> {
    let mut lines = vec![];
    let line = |v: &str| literal(v, 400);
    let stated = |f: &Field| format!("- **{}** {}", line(&f.label), line(&f.value));
    if let Some(d) = data.filter(|d| !d.employer.is_empty()) {
        lines.push(format!("- **Employer** {}", line(&d.employer)));
    }
    let held: Vec<&str> = data.map_or_else(Vec::new, |d| d.places.iter().map(String::as_str).collect());
    let mut places = held.clone();
    places.extend(fields(panel, "place").map(|f| f.value.as_str()).filter(|v| !held.contains(v)));
    if !places.is_empty() {
        lines.push(format!("- **Place** {}", line(&places[..places.len().min(6)].join(" \u{b7} "))));
    }
    if data.is_some_and(|d| d.remote) {
        lines.push("- **Remote** yes (the page's data)".into());
    }
    lines.extend(fields(panel, "remote").map(stated));
    if let Some(d) = data.filter(|d| !d.employment.is_empty()) {
        lines.push(format!("- **Employment type** {}", line(&d.employment.join(", "))));
    }
    lines.extend(fields(panel, "type").map(stated));
    lines
}
fn iso(us: &str) -> R<String> {
    Ok(stated_date(&J::Str(us.into()))?.map_or_else(|| us.to_string(), Date::iso))
}
fn dates(data: Option<&PostingData>, text: &PageText, opened: Option<(String, String)>, read: Date) -> R<Vec<String>> {
    let mut lines = vec![];
    if let Some(posted) = data.and_then(|d| d.posted) {
        lines.push(format!("- **Posted** {}", posted.iso()));
    } else {
        let (label, day) = relative_posted(text, read)?;
        if let Some(day) = day.filter(|_| !label.is_empty()) {
            lines.push(format!("- **Posted** {} (the page says \"{label}\" on {})", day.iso(), read.iso()));
        }
    }
    if let Some((first, last)) = opened {
        let (first, last) = (iso(&first)?, iso(&last)?);
        lines.push(format!("- **Open** {first} to {last} (the page's Overview)"));
    }
    if let Some(until) = data.and_then(|d| d.valid_through) {
        lines.push(format!("- **Valid through** {}", until.iso()));
    }
    Ok(lines)
}
fn status(data: Option<&PostingData>, text: &PageText, read: Date) -> String {
    let said = expired(text);
    if !said.is_empty() {
        return said;
    }
    match data.and_then(|d| d.valid_through) {
        Some(until) if until < read => format!("Valid through {}, before this read on {}.", until.iso(), read.iso()),
        _ => String::new(),
    }
}
/// A page without posting data that is still one posting, by its address.
fn text_posting(url: &str, status: &str) -> R<bool> {
    let parts = parts(url)?;
    let address = format!("{}{}", parts.hostname().unwrap_or_default(), parts.path);
    Ok(BOARD_POSTING.starts(&address).is_some() || (!status.is_empty() && JOB_PATH.is(&parts.path)))
}
pub fn posting_reading(tree: &Tree, snapshot: &Page) -> R<Option<PostingReading>> {
    let data = posting_data(tree, snapshot)?;
    let data = data.as_ref();
    // Without posting data only an address that some status would let pass can be a posting.
    if data.is_none() && !text_posting(&snapshot.final_url, "any")? {
        return Ok(None);
    }
    let lines = crate::parcels::place::page_lines(tree, snapshot)?;
    let Some(text) = page_text(&lines, data.map_or("", |d| &d.title)) else { return Ok(None) };
    let read = read_date(snapshot)?;
    let status = status(data, &text, read);
    if data.is_none() && !text_posting(&snapshot.final_url, &status)? {
        return Ok(None);
    }
    let panel = data.and_then(|_| overview_panel(tree, snapshot.root));
    let panel = panel.as_ref();
    let title = data.map_or(text.title.as_str(), |d| &d.title);
    let heading = format!("**Job posting{}** {}", if status.is_empty() { "" } else { ", expired" }, literal(title, 400));
    let mut body = vec![];
    if !status.is_empty() {
        body.push(format!("- **Status** {}", literal(&status, 400)));
    }
    body.extend(who_and_where(data, panel));
    body.extend(pay(data, panel, &text)?);
    body.extend(fields(panel, "grade").map(|f| format!("- **Pay scale and grade** {}", literal(&f.value, 400))));
    body.extend(dates(data, &text, panel.and_then(|_| open_dates(&lines)), read)?);
    if data.is_none() && body.is_empty() {
        return Ok(None);
    }
    let mut sources: Vec<&str> = [("JSON-LD", data.is_some()), ("Overview panel", panel.is_some())].iter().filter(|s| s.1).map(|s| s.0).collect();
    if body.iter().any(|line| TEXT_MARKERS.iter().any(|m| line.contains(m))) {
        sources.push("text");
    }
    let source = sources.join(", ");
    let closing = format!("*Posting facts from this page's own {source}.*");
    let prefix = [vec![heading], body].concat().join("\n") + "\n\n" + &closing;
    Ok(Some(PostingReading { prefix, source, expired: status }))
}
