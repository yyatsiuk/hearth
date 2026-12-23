//! `engine.detect.facts`
use super::policy_throttle::asks_to_wait;
use super::split_url;
use crate::data::detect_facts::SUBSTANTIAL_UNITS;
use crate::fail::R;
use crate::page::Page;
use crate::patterns::detect_facts::FACTS_1 as SECURITY_TITLE;
use crate::py::{lower, strip, units};
use std::cell::OnceCell;

/// The arguments of `detect`.
pub struct Asked<'a> {
    pub http_status: Option<i64>,
    pub headers: Vec<(&'a str, &'a str)>,
    pub final_url: &'a str,
    pub title: &'a str,
    pub visible_text: &'a str,
    pub markers: &'a str,
    pub content_units_read: Option<i64>,
    pub rendered: bool,
    pub content: &'a str,
    pub button_prompt: Option<&'a str>,
    pub consent_only: Option<bool>,
    pub requested_url: &'a str,
    pub snapshot: Option<Page>,
}

pub struct Facts<'a> {
    pub asked: Asked<'a>,
    /// Lower-cased names and values, in the order a dict keeps them.
    pub headers: Vec<(String, String)>,
    pub rate_headers: Vec<(String, String)>,
    pub limited: bool,
    pub html_page: bool,
    text: OnceCell<String>,
    heading: OnceCell<String>,
    dom: OnceCell<String>,
    units: OnceCell<i64>,
}

impl<'a> Facts<'a> {
    pub fn new(asked: Asked<'a>) -> Facts<'a> {
        let mut headers: Vec<(String, String)> = vec![];
        for (key, value) in &asked.headers {
            let (key, value) = (lower(key).into_owned(), lower(value).into_owned());
            match headers.iter_mut().find(|h| h.0 == key) {
                Some(held) => held.1 = value,
                None => headers.push((key, value)),
            }
        }
        let rate_headers = headers
            .iter()
            .filter(|(k, _)| ["x-ratelimit-", "ratelimit-", "x-rate-limit-"].iter().any(|p| k.starts_with(p)) || k == "retry-after")
            .cloned()
            .collect();
        let pairs: Vec<(&str, &str)> = headers.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
        let retry = pairs.iter().find(|h| h.0 == "retry-after").map(|h| h.1);
        let limited = asks_to_wait(asked.http_status, retry, Some(&pairs));
        let html_page = asked.rendered || pairs.iter().find(|h| h.0 == "content-type").is_some_and(|h| h.1.starts_with("text/html"));
        Facts {
            asked,
            headers,
            rate_headers,
            limited,
            html_page,
            text: OnceCell::new(),
            heading: OnceCell::new(),
            dom: OnceCell::new(),
            units: OnceCell::new(),
        }
    }
    /// `headers.get(name)`.
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers.iter().find(|h| h.0 == name).map(|h| h.1.as_str())
    }
    pub fn text(&self) -> &str {
        self.text.get_or_init(|| lower(self.asked.visible_text).into_owned())
    }
    pub fn heading(&self) -> &str {
        self.heading.get_or_init(|| lower(self.asked.title).into_owned())
    }
    pub fn dom(&self) -> &str {
        self.dom.get_or_init(|| lower(self.asked.markers).into_owned())
    }
    pub fn units(&self) -> i64 {
        *self.units.get_or_init(|| units(self.text()) as i64)
    }
    pub fn short(&self) -> bool {
        self.units() < SUBSTANTIAL_UNITS
    }
    pub fn security_heading(&self) -> bool {
        SECURITY_TITLE.whole(strip(self.heading())).is_some()
    }
    pub fn login(&self) -> R<bool> {
        let heading = self.heading();
        let mut login = ["sign in", "log in", "login"].iter().any(|p| heading.starts_with(p));
        if !login {
            let path = split_url(self.asked.final_url)?.path;
            let path = lower(&path);
            login = ["/login", "/signin", "/authwall", "-signin", "/sign-in"].iter().any(|p| path.contains(p));
        }
        Ok(login || (self.security_heading() && self.text().contains("请您登录后查看更多")))
    }
}
