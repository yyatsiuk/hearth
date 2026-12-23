//! What surrounds the tree: `PageSnapshot` and the options a read was asked with.
use crate::tree::Id;
use crate::value::V;

/// `snapshot.page.PageSnapshot`. Header names are lower case and cookies are already left out.
#[derive(Clone, Debug)]
pub struct Page {
    pub url: String,
    pub final_url: String,
    pub root: Id,
    pub status: Option<i64>,
    pub headers: Vec<(String, String)>,
    pub title: String,
    pub viewport: (i64, i64),
    pub scroll: (i64, i64),
    /// ISO text, as `captured_at.isoformat()`; `when::DateTime::parse` reads it.
    pub captured_at: String,
    pub diagrams: Vec<(String, String)>,
    pub number_warnings: Vec<String>,
}
fn owned(v: &V) -> Vec<(String, String)> {
    v.pairs().into_iter().map(|(k, v)| (k.to_string(), v.to_string())).collect()
}
fn pair(v: &V) -> (i64, i64) {
    (v.list()[0].int(), v.list()[1].int())
}
impl Page {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers.iter().find(|h| h.0 == name).map(|h| h.1.as_str())
    }
    /// `replace(snapshot, root=root)`.
    pub fn with_root(&self, root: Id) -> Page {
        Page { root, ..self.clone() }
    }
}
impl From<&V> for Page {
    fn from(v: &V) -> Page {
        Page {
            url: v.get("url").str().into(),
            final_url: v.get("final_url").str().into(),
            root: v.get("root").node(),
            status: (!v.get("http_status").is_none()).then(|| v.get("http_status").int()),
            headers: owned(v.get("headers")),
            title: v.get("title").str().into(),
            viewport: pair(v.get("viewport")),
            scroll: pair(v.get("scroll_size")),
            captured_at: v.get("captured_at").get("iso").str().into(),
            diagrams: owned(v.get("diagrams")),
            number_warnings: v.get("number_warnings").strs().iter().map(|s| s.to_string()).collect(),
        }
    }
}
impl From<Page> for V {
    fn from(p: Page) -> V {
        let map = |held: Vec<(String, String)>| V::Map(held.into_iter().map(|(k, v)| (k.into(), v.into())).collect());
        V::rec("PageSnapshot", vec![
            ("url", p.url.into()), ("final_url", p.final_url.into()), ("root", p.root.into()), ("http_status", p.status.into()),
            ("headers", map(p.headers)), ("title", p.title.into()), ("viewport", p.viewport.into()), ("scroll_size", p.scroll.into()),
            ("captured_at", V::rec("datetime", vec![("iso", p.captured_at.into())])), ("diagrams", map(p.diagrams)),
            ("number_warnings", p.number_warnings.into()),
        ])
    }
}
/// The parts of `ScrapeOptions` that change what a read gives.
#[derive(Clone, Copy, Debug)]
pub struct Options {
    /// `mode == "full"`
    pub full: bool,
    pub links: bool,
    pub images: bool,
    pub screenshots: bool,
}
impl From<&V> for Options {
    fn from(v: &V) -> Options {
        let is = |name: &str| v.get(name).bool();
        Options { full: v.get("mode").str() == "full", links: is("include_links"), images: is("include_images"), screenshots: is("screenshots") }
    }
}
impl From<Options> for V {
    fn from(o: Options) -> V {
        let mode = if o.full { "full" } else { "main" };
        V::rec("ScrapeOptions", vec![("mode", mode.into()), ("include_links", o.links.into()), ("include_images", o.images.into()), ("screenshots", o.screenshots.into())])
    }
}
/// What the date readers use of `models.Document`.
#[derive(Clone, Debug, Default)]
pub struct Doc {
    pub title: Option<String>,
    pub final_url: String,
    pub markdown: String,
    pub content_type: String,
    pub meta: Vec<(String, String)>,
    /// ISO text of `fetched_at`.
    pub fetched_at: String,
}
impl Doc {
    pub fn meta(&self, name: &str) -> Option<&str> {
        self.meta.iter().find(|m| m.0 == name).map(|m| m.1.as_str())
    }
}
impl From<&V> for Doc {
    fn from(v: &V) -> Doc {
        Doc {
            title: v.get("title").opt_str().map(Into::into),
            final_url: v.get("final_url").str().into(),
            markdown: v.get("markdown").str().into(),
            content_type: v.get("content_type").str().into(),
            meta: owned(v.get("meta")),
            fetched_at: v.get("fetched_at").get("iso").str().into(),
        }
    }
}
