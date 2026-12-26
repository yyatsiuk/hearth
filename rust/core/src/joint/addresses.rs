//! Addresses: links, shops, archived copies.

/// `text.links`. `clean_url` and the remembering cleaner are in `url`.
pub mod text_links {
    use crate::data::text_links::HOME_PATHS;
    use crate::fail::R;
    use crate::py::lower;
    pub use crate::url::{Cleaner, clean_url};
    use crate::url::{Split, urlsplit};

    fn home(p: &Split) -> bool {
        HOME_PATHS.contains(&&*lower(p.path.trim_end_matches('/')))
    }
    /// Whether an address of a detail page ended on the site's home page.
    pub fn home_landing(requested: &str, end: &str) -> R<bool> {
        // Python raises ValueError out of this function; the pages that reach it have valid addresses.
        let (Some(a), Some(b)) = (urlsplit(requested)?, urlsplit(end)?) else { return Ok(false) };
        let site = |p: &Split| lower(&p.netloc).trim_start_matches_once("www.").to_string();
        if a.hostname().is_none() || b.hostname().is_none() || site(&a) != site(&b) || home(&a) || !home(&b) || !b.fragment.is_empty() {
            return Ok(false);
        }
        if b.query.is_empty() {
            return Ok(true);
        }
        let clean = clean_url(end, "")?;
        Ok(urlsplit(clean.as_deref().filter(|c| !c.is_empty()).unwrap_or(end))?.is_some_and(|p| p.query.is_empty()))
    }
    trait Once {
        fn trim_start_matches_once(&self, start: &str) -> &str;
    }
    impl Once for str {
        fn trim_start_matches_once(&self, start: &str) -> &str {
            self.strip_prefix(start).unwrap_or(self)
        }
    }
}

/// `text.urls`. `without_tracking` is part of `url::clean_url`.
pub mod text_urls {
    use crate::fail::{Fail, R};
    use crate::patterns::text_urls::CONTROL;
    use crate::url::{is_tracking, urlsplit};

    pub fn route_fragment(fragment: &str) -> &str {
        if fragment.starts_with(['/', '!']) || fragment.starts_with("gid=") { fragment } else { "" }
    }
    /// None where Python raises ValueError. Hosts that need IDNA or IP rules are left to Python.
    pub fn normalize_url(url: &str, keep_query: bool, keep_route: bool) -> R<Option<String>> {
        if CONTROL.is(url) || url.contains('\\') {
            return Ok(None);
        }
        let Some(mut p) = urlsplit(url)? else { return Ok(None) };
        let Some(host) = p.hostname() else { return Ok(None) };
        if !matches!(p.scheme.as_str(), "http" | "https") || p.username().is_some() {
            return Ok(None);
        }
        let plain = host.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-') && !host.starts_with('.') && !host.contains("..");
        let last = host.trim_end_matches('.').rsplit('.').next().unwrap_or("");
        if !plain || last.bytes().all(|b| b.is_ascii_digit()) || last.starts_with("0x") || host.split('.').any(|l| l.len() > 63 || l.starts_with("xn--")) {
            return Err(Fail::Python("a host that needs IDNA or IP rules"));
        }
        let Ok(port) = p.port() else { return Ok(None) };
        let standard = if p.scheme == "http" { 80 } else { 443 };
        p.netloc = host.trim_end_matches('.').to_string();
        if let Some(port) = port.filter(|n| *n != standard) {
            p.netloc += &format!(":{port}");
        }
        if !keep_query {
            p.query = p.query.split('&').filter(|part| !part.is_empty() && !is_tracking(part)).collect::<Vec<_>>().join("&");
        }
        p.fragment = if keep_route { route_fragment(&p.fragment).to_string() } else { String::new() };
        if p.path.is_empty() {
            p.path = "/".into();
        }
        Ok(Some(p.join()))
    }
}

/// `engine.extract.markdown_headings`, the part other parcels use
pub mod markdown_headings {
    use crate::fail::R;
    use crate::py::partition;
    use crate::url::{clean_url, urlsplit};

    /// An address without the port that its scheme has anyway.
    pub fn page_address(url: &str) -> R<Option<String>> {
        let Some(mut p) = urlsplit(url)? else { return Ok(None) };
        let port = if p.scheme == "https" { ":443" } else { ":80" };
        if let Some(short) = p.netloc.strip_suffix(port) {
            p.netloc = short.to_string();
        }
        if p.path.is_empty() {
            p.path = "/".into();
        }
        Ok(Some(p.join()))
    }
    pub fn document_page(url: &str) -> R<String> {
        match clean_url(url, "")? {
            Some(clean) => Ok(page_address(partition(&clean, "#").0)?.unwrap_or_default()),
            None => Ok(partition(url, "#").0.to_string()),
        }
    }
}

/// `engine.archive.wayback`
pub mod archive_wayback {
    use crate::fail::{Fail, R};
    use crate::patterns::archive_wayback::ARCHIVE_URL;
    use crate::url::urlsplit;
    use crate::when::{Date, DateTime};

    #[derive(Clone, Debug, PartialEq)]
    pub struct Snapshot {
        pub timestamp: String,
        pub original: String,
    }
    impl Snapshot {
        /// None where Python raises ValueError.
        pub fn captured(&self) -> Option<DateTime> {
            let s = &self.timestamp;
            let n = |a: usize, b: usize| s.get(a..b).and_then(crate::py::int);
            let (hour, minute, second) = (n(8, 10)?, n(10, 12)?, n(12, 14)?);
            let ok = s.len() == 14 && hour < 24 && minute < 60 && second < 60;
            let date = Date::new(n(0, 4)?, n(4, 6)?, n(6, 8)?)?;
            ok.then_some(DateTime { date, micros: (hour * 3600 + minute * 60 + second) * 1_000_000, offset: Some(0) })
        }
    }
    pub fn snapshot_of(url: &str) -> R<Option<Snapshot>> {
        let Some(m) = ARCHIVE_URL.starts(url) else { return Ok(None) };
        let (stamp, original) = (m.at(1), m.at(2));
        if crate::py::chars(stamp) != 14 || !original.starts_with("http://") && !original.starts_with("https://") {
            return Ok(None);
        }
        if !stamp.is_ascii() {
            return Err(Fail::Python("digits beyond ASCII in an archive address"));
        }
        let made = Snapshot { timestamp: stamp.into(), original: original.into() };
        let known = made.captured().is_some() && urlsplit(original)?.and_then(|p| p.hostname()).is_some();
        Ok(known.then_some(made))
    }
}

/// `config.connected_browser.catalog`. A layout is named by its text, as in Python.
pub mod config_connected_browser_catalog {
    use crate::data::config_connected_browser_catalog::{RESERVED, SLOTS};
    use crate::data::shops::{LAYOUTS, Layout, Route};
    use crate::fail::R;
    use crate::py::{chars, lower, partition};
    use crate::re::escape;
    use crate::url::urlsplit;
    use regex::Regex;
    use std::sync::LazyLock;

    pub fn layout(name: &str) -> &'static Layout {
        LAYOUTS.iter().find(|l| l.name == name).expect("a layout of the catalog")
    }
    pub fn shop_layout(origin: &str) -> Option<&'static str> {
        let host = origin.strip_prefix("https://")?;
        LAYOUTS.iter().rev().find(|l| l.hosts.contains(&host)).map(|l| l.name)
    }
    pub fn place_markers(name: &str) -> &'static [&'static str] {
        layout(name).places
    }
    struct Rule {
        layout: &'static str,
        route: &'static Route,
        path: Regex,
        id: Regex,
    }
    static RULES: LazyLock<Vec<Rule>> = LazyLock::new(|| {
        let whole = |p: &str| Regex::new(&format!(r"\A(?:{p})\z")).expect("a catalog pattern");
        let mut out = vec![];
        for l in LAYOUTS {
            for r in l.routes {
                for shape in std::iter::once(&r.bare).chain(r.aliases) {
                    for ending in if r.suffix.is_empty() { vec![""] } else { vec!["", r.suffix] } {
                        out.push(Rule { layout: l.name, route: r, path: whole(&template(&format!("{shape}{ending}"))), id: whole(r.id) });
                    }
                }
            }
        }
        out
    });
    /// The template's slots as groups, everything else as it is.
    fn template(shape: &str) -> String {
        let (mut out, mut rest) = (String::new(), shape);
        while !rest.is_empty() {
            let slot = SLOTS.iter().find(|s| rest.starts_with(s.0));
            let end = slot.map_or_else(|| rest[1..].find('{').map_or(rest.len(), |i| i + 1), |s| s.0.len());
            out += &slot.map_or_else(|| escape(&rest[..end]), |s| s.1.to_string());
            rest = &rest[end..];
        }
        out
    }
    fn target(rule: &Rule, path: &str, query: Option<&str>) -> Option<String> {
        let m = rule.path.captures(path)?;
        let get = |name: &str| m.name(name).map(|x| x.as_str());
        if !rule.id.is_match(get("id")?) || get("slug").is_some_and(|s| RESERVED.contains(&&*lower(s))) {
            return None;
        }
        let fill = |shape: &str| ["id", "sku", "slug", "tag"].iter().fold(shape.to_string(), |s, k| get(k).map_or(s.clone(), |v| s.replace(&format!("{{{k}}}"), v)));
        if let Some(query) = query {
            let allowed: Vec<String> = rule.route.selectors.iter().map(|s| fill(s)).collect();
            let fields: Vec<&str> = query.split('&').collect();
            let names: std::collections::HashSet<&str> = fields.iter().map(|f| partition(f, "=").0).collect();
            if fields.iter().any(|f| !allowed.iter().any(|a| a == f)) || names.len() != fields.len() {
                return None;
            }
        }
        Some(fill(rule.route.bare))
    }
    fn rules(name: &str) -> impl Iterator<Item = &'static Rule> {
        RULES.iter().filter(move |r| r.layout == name)
    }
    pub fn product_target(origin: &str, name: &str, url: &str) -> Option<String> {
        if chars(url) > 8192 || !url.starts_with(&format!("{origin}/")) || url.contains('#') {
            return None;
        }
        let (path, sep, query) = partition(&url[origin.len()..], "?");
        let path = path.strip_suffix('/').unwrap_or(path);
        rules(name).find_map(|r| target(r, path, sep.then_some(query))).map(|t| format!("{origin}{t}"))
    }
    fn path_of(url: &str) -> R<String> {
        Ok(urlsplit(url)?.map(|p| p.path).unwrap_or_default())
    }
    /// The catalog layout of the page's shop, for reading only.
    pub fn public_shop(url: &str) -> R<Option<&'static str>> {
        let host = urlsplit(url)?.and_then(|p| p.hostname()).unwrap_or_default();
        Ok(shop_layout(&format!("https://www.{}", host.strip_prefix("www.").unwrap_or(&host))))
    }
    pub fn public_product(url: &str, name: &str) -> R<bool> {
        let path = path_of(url)?;
        let path = path.trim_end_matches('/');
        Ok(rules(name).any(|r| target(r, path, None).is_some()))
    }
    pub fn public_listing(url: &str, name: &str) -> R<bool> {
        let path = path_of(url)?;
        let path = path.trim_end_matches('/');
        let search = layout(name).search;
        let category = match name {
            "walmart" => "/browse",
            "target" => "/c",
            _ => return Ok(!search.is_empty() && path == search),
        };
        Ok((!search.is_empty() && path == search) || path == category || path.starts_with(&format!("{category}/")))
    }
    pub fn place_listing(url: &str, name: &str) -> R<bool> {
        let path = path_of(url)?;
        Ok(layout(name).listings.iter().any(|e| if e.ends_with('/') { path.starts_with(e) } else { path.trim_end_matches('/') == *e }))
    }
}
