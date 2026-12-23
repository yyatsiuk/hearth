//! `engine.adapters.github_page`, `github_repo` and `github_tree`.
//!
//! The pydantic models are read by hand: a payload that does not fit gives no page. A value pydantic would turn into
//! the field's type by rules this file does not copy leaves the page to Python.
use crate::data::adapters_github_page::{HOSTS, MAX_NAMES};
use crate::data::adapters_github_repo::KINDS as REPO_KINDS;
use crate::data::adapters_github_tree::KINDS as TREE_KINDS;
use crate::fail::{Fail, R};
use crate::joint::json::{loads, J};
use crate::names::t;
use crate::page::{Options, Page};
use crate::patterns::adapters_github_page::NAME;
use crate::patterns::adapters_github_repo::ARCHIVED;
use crate::py::{chars, from, head, lower, split, squash, strip, thousands};
use crate::tree::{Id, Tree};
use crate::url::{unquote, urlsplit, Split};
use crate::value::V;

fn parts(url: &str) -> R<Split> {
    urlsplit(url)?.ok_or(Fail::Python("an address Python cannot split"))
}
pub fn call(tree: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let pair = |found: R<Option<(String, String)>>| found.map(|f| f.map_or(V::None, |(o, n)| V::List(vec![o.into(), n.into()])));
    let text = |found: Option<String>| found.map_or(V::None, V::from);
    Some(match name {
        "adapters_github_page.folder_page" => pair(folder_page(a.get("url").str())),
        "adapters_github_page.embedded_data" => embedded_data(tree, a.get("root").node()).map(|d| d.map_or(V::None, V::from)),
        "adapters_github_page.link" => Ok(link(a.get("text").str(), a.get("url").str(), a.get("options").into()).into()),
        "adapters_github_page.names_line" => {
            let items: Vec<TreeItem> = a.get("items").list().iter().map(|i| TreeItem { name: i.get("name").str().into(), content_type: i.get("content_type").str().into() }).collect();
            let total = Some(a.get("total")).filter(|v| !v.is_none()).map(V::int);
            Ok(names_line(&items, total).into())
        }
        "adapters_github_page.readme_markdown" => {
            let held = content_tree(a.get("tree"));
            readme_markdown(tree, &held, a.get("rich_text").opt_str(), a.get("options").into()).map(text)
        }
        "adapters_github_repo.reading" => {
            let (page, held) = (Page::from(a.get("snapshot")), content_tree(a.get("tree")));
            repo_reading(tree, &page, &held, a.get("options").into()).map(|r| r.map_or(V::None, V::from))
        }
        "adapters_github_tree.reading" => {
            let (page, held) = (Page::from(a.get("snapshot")), content_tree(a.get("tree")));
            tree_reading(tree, &page, &held, a.get("options").into()).map(|r| r.map_or(V::None, V::from))
        }
        _ => return None,
    })
}

/// `ContentTree`.
pub struct Content {
    root: Id,
    base_url: String,
    diagrams: Vec<(String, String)>,
}
fn content_tree(v: &V) -> Content {
    let diagrams = v.get("diagrams").pairs().into_iter().map(|(k, v)| (k.to_string(), v.to_string())).collect();
    Content { root: v.get("root").node(), base_url: v.get("base_url").str().into(), diagrams }
}

// --- github_page -----------------------------------------------------------------------------

fn segments(url: &str) -> R<Option<Vec<String>>> {
    let p = parts(url)?;
    if !HOSTS.contains(&lower(&p.hostname().unwrap_or_default()).as_ref()) || !p.query.is_empty() {
        return Ok(None);
    }
    Ok(Some(p.path.split('/').filter(|s| !s.is_empty()).map(str::to_string).collect()))
}
fn named(pair: &[String]) -> bool {
    pair.iter().all(|s| NAME.whole(s).is_some())
}
pub fn folder_page(url: &str) -> R<Option<(String, String)>> {
    let Some(s) = segments(url)? else { return Ok(None) };
    let found = s.len() >= 4 && s[2] == "tree" && named(&s[..2]);
    Ok(found.then(|| (s[0].clone(), s[1].clone())))
}
/// `json.loads` refuses what the shared reader takes: a byte order mark and a control character inside a text.
fn strictly(text: &str) -> bool {
    let (mut inside, mut escaped) = (false, false);
    for b in text.bytes() {
        if escaped {
            escaped = false;
        } else if inside && b == b'\\' {
            escaped = true;
        } else if b == b'"' {
            inside = !inside;
        } else if inside && b < 0x20 {
            return false;
        }
    }
    !text.starts_with('\u{feff}')
}
pub fn embedded_data(tree: &Tree, root: Id) -> R<Option<J>> {
    for n in tree.walk(root) {
        if tree.tag(n) != t::SCRIPT || tree.attr(n, "data-target") != Some("react-app.embeddedData") {
            continue;
        }
        let text = tree.text_content(n);
        if !strictly(&text) {
            return Ok(None);
        }
        return loads(&text);
    }
    Ok(None)
}
pub fn link(text: &str, url: &str, options: Options) -> String {
    if options.links { format!("[{text}]({url})") } else { text.to_string() }
}
pub struct TreeItem {
    name: String,
    content_type: String,
}
/// Names in the page's order, folders marked `/`, at most `MAX_NAMES`, the rest counted.
pub fn names_line(items: &[TreeItem], total: Option<i64>) -> String {
    let names: Vec<String> = items.iter().map(|i| format!("{}{}", i.name, if i.content_type == "directory" { "/" } else { "" })).collect();
    let shown = &names[..names.len().min(MAX_NAMES as usize)];
    let count = total.unwrap_or(0).max(names.len() as i64);
    let rest = count - shown.len() as i64;
    let more = if rest > 0 { format!(" \u{b7} and {} more", thousands(rest)) } else { String::new() };
    shown.join(" \u{b7} ") + &more
}
fn readme_node(tree: &Tree, node: Id) -> Option<Id> {
    let mut pending = vec![node];
    let mut shared = None;
    while let Some(n) = pending.pop() {
        let has = |name: &str| split(tree.at(n, "class")).any(|c| c == name);
        if has("markdown-body") {
            return Some(n);
        }
        if shared.is_none() && has("SharedMarkdownContent") {
            shared = Some(n);
        }
        pending.extend(tree.kids(n).iter().rev());
    }
    shared
}
/// The README the page shows as Markdown, else the page data's rendered copy; None when neither is there.
pub fn readme_markdown(tree: &mut Tree, held: &Content, rich_text: Option<&str>, options: Options) -> R<Option<String>> {
    if let Some(n) = readme_node(tree, held.root) {
        return crate::parcels::join::to_markdown(tree, n, &held.base_url, &held.diagrams, options, "").map(Some);
    }
    let Some(text) = rich_text.filter(|s| !s.is_empty()) else { return Ok(None) };
    let root = super::html_tree(tree, text, &held.base_url)?;
    crate::parcels::join::to_markdown(tree, root, &held.base_url, &[], options, "").map(Some)
}

// --- the models ------------------------------------------------------------------------------

enum Bad {
    /// `ValidationError`
    Invalid,
    Left(Fail),
}
type Checked<T> = Result<T, Bad>;
/// A dict read as a model.
#[derive(Clone, Copy)]
struct Model<'a>(Option<&'a J>);

impl<'a> Model<'a> {
    fn of(value: &'a J) -> Checked<Model<'a>> {
        if value.is_map() { Ok(Model(Some(value))) } else { Err(Bad::Invalid) }
    }
    /// The value under the camelCase alias, else under the field's own name.
    fn get(self, alias: &str, name: &str) -> Option<&'a J> {
        let held = self.0?;
        held.get(alias).or_else(|| held.get(name))
    }
    fn str(self, alias: &str, name: &str, or: &str) -> Checked<String> {
        match self.get(alias, name) {
            None => Ok(or.into()),
            Some(v) => v.str().map(Into::into).ok_or(Bad::Invalid),
        }
    }
    fn required(self, alias: &str, name: &str) -> Checked<&'a J> {
        self.get(alias, name).ok_or(Bad::Invalid)
    }
    fn text(self, alias: &str, name: &str) -> Checked<Option<String>> {
        match self.get(alias, name) {
            None | Some(J::Null) => Ok(None),
            Some(v) => v.str().map(|s| Some(s.into())).ok_or(Bad::Invalid),
        }
    }
    fn int(self, alias: &str, name: &str) -> Checked<Option<i64>> {
        match self.get(alias, name) {
            None | Some(J::Null) => Ok(None),
            Some(J::Int(n)) => Ok(Some(*n)),
            Some(J::Bool(b)) => Ok(Some(i64::from(*b))),
            Some(J::Float(x)) if x.fract() == 0.0 && x.abs() < 9e15 => Ok(Some(*x as i64)),
            Some(J::Float(x)) if x.abs() < 9e15 || !x.is_finite() => Err(Bad::Invalid),
            Some(J::List(_) | J::Map(_)) => Err(Bad::Invalid),
            Some(J::Str(s)) if !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()) && s.len() < 16 => Ok(s.parse().ok()),
            Some(J::Str(s)) if !s.chars().any(crate::py::decimal) => Err(Bad::Invalid),
            Some(_) => Err(Bad::Left(Fail::Python("GitHub count in an unusual form"))),
        }
    }
    fn bool(self, alias: &str, name: &str) -> Checked<bool> {
        let yes = |s: &str| ["1", "on", "t", "true", "y", "yes"].contains(&s);
        let no = |s: &str| ["0", "off", "f", "false", "n", "no"].contains(&s);
        match self.get(alias, name) {
            None => Ok(false),
            Some(J::Bool(b)) => Ok(*b),
            Some(J::Int(n @ (0 | 1))) => Ok(*n == 1),
            Some(J::Float(x)) if *x == 0.0 || *x == 1.0 => Ok(*x == 1.0),
            Some(J::Str(s)) if yes(&s.to_ascii_lowercase()) => Ok(true),
            Some(J::Str(s)) if no(&s.to_ascii_lowercase()) => Ok(false),
            Some(_) => Err(Bad::Invalid),
        }
    }
    /// A nested model with a default: absent is the empty model.
    fn model(self, alias: &str, name: &str) -> Checked<Model<'a>> {
        self.get(alias, name).map_or(Ok(Model(None)), Model::of)
    }
    /// `_Model | None` behind `_object_or_none`: anything but a dict is absent.
    fn object_or_none(self, alias: &str, name: &str) -> Option<Model<'a>> {
        self.get(alias, name).filter(|v| v.is_map()).map(|v| Model(Some(v)))
    }
    fn many<T>(self, alias: &str, name: &str, read: impl Fn(Model<'a>) -> Checked<T>) -> Checked<Vec<T>> {
        match self.get(alias, name) {
            None => Ok(vec![]),
            Some(J::List(l)) => l.iter().map(|v| Model::of(v).and_then(&read)).collect(),
            Some(_) => Err(Bad::Invalid),
        }
    }
}
fn items(m: Model) -> Checked<Vec<TreeItem>> {
    m.many("items", "items", |i| {
        let name = i.required("name", "name")?.str().ok_or(Bad::Invalid)?.to_string();
        Ok(TreeItem { name, content_type: i.str("contentType", "content_type", "file")? })
    })
}
#[derive(Default)]
struct Repo {
    default_branch: String,
    name: String,
    owner_login: String,
}
fn layout(m: Model) -> Checked<Repo> {
    let repo = m.model("codeViewLayoutRoute", "code_view_layout_route")?.model("repo", "repo")?;
    Ok(Repo { default_branch: repo.str("defaultBranch", "default_branch", "")?, name: repo.str("name", "name", "")?, owner_login: repo.str("ownerLogin", "owner_login", "")? })
}
struct Ref {
    name: String,
    ref_type: String,
    current_oid: String,
}
fn ref_info(m: Model, oid: bool) -> Checked<Ref> {
    let r = m.model("refInfo", "ref_info")?;
    let current_oid = if oid { r.str("currentOid", "current_oid", "")? } else { String::new() };
    Ok(Ref { name: r.str("name", "name", "")?, ref_type: r.str("refType", "ref_type", "")?, current_oid })
}
#[derive(Default)]
struct License {
    spdx_id: Option<String>,
    name: Option<String>,
}
#[derive(Default)]
struct About {
    description: Option<String>,
    website: Option<String>,
    topics: Vec<String>,
    stargazers: Option<i64>,
    watchers: Option<i64>,
    forks: Option<i64>,
    /// `releases`: the release and tag counts.
    releases: Option<(Option<i64>, Option<i64>)>,
    is_fork: bool,
    is_archived: bool,
    is_mirror: bool,
    is_template: bool,
    license: Option<License>,
    parent_url: Option<String>,
}
fn about(m: Model) -> Checked<About> {
    let repo = m.model("repo", "repo")?;
    let license = match repo.object_or_none("license", "license") {
        None => None,
        Some(l) => Some(License { spdx_id: l.text("spdxId", "spdx_id")?, name: l.text("name", "name")? }),
    };
    let releases = match m.object_or_none("sections", "sections").and_then(|s| s.object_or_none("releases", "releases")) {
        None => None,
        Some(r) => Some((r.int("releaseCount", "release_count")?, r.int("tagCount", "tag_count")?)),
    };
    Ok(About {
        description: m.text("description", "description")?,
        website: m.text("website", "website")?,
        topics: m.many("topics", "topics", |t| Ok(t.required("name", "name")?.str().ok_or(Bad::Invalid)?.to_string()))?,
        stargazers: m.int("stargazerCount", "stargazer_count")?,
        watchers: m.int("watcherCount", "watcher_count")?,
        forks: m.int("forksCount", "forks_count")?,
        releases,
        is_fork: repo.bool("isFork", "is_fork")?,
        is_archived: repo.bool("isArchived", "is_archived")?,
        is_mirror: repo.bool("isMirror", "is_mirror")?,
        is_template: repo.bool("isTemplate", "is_template")?,
        license,
        parent_url: repo.object_or_none("parentRepo", "parent_repo").map(|p| p.str("url", "url", "")).transpose()?,
    })
}
struct RepoPage {
    path: String,
    shown: Ref,
    items: Vec<TreeItem>,
    total: Option<i64>,
    commit_count: Option<String>,
    /// `preferred_file_type` and `rich_text` of the overview's files.
    files: Vec<(Option<String>, Option<String>)>,
    about: Option<About>,
    layout: Repo,
}
fn repo_payload(data: &J) -> Checked<RepoPage> {
    let payload = Model::of(Model::of(data)?.required("payload", "payload")?)?;
    let route = payload.get("codeViewRepoRoute", "codeViewTreeRoute").or_else(|| payload.get("code_view_repo_route", "code_view_repo_route"));
    let route = Model::of(route.ok_or(Bad::Invalid)?)?;
    let tree = route.model("tree", "tree")?;
    let overview = Model::of(route.required("overview", "overview")?)?;
    let files = overview.many("overviewFiles", "overview_files", |f| {
        f.str("path", "path", "")?;
        Ok((f.text("preferredFileType", "preferred_file_type")?, f.text("richText", "rich_text")?))
    })?;
    Ok(RepoPage {
        path: route.str("path", "path", "")?,
        shown: ref_info(route, false)?,
        items: items(tree)?,
        total: tree.int("totalCount", "total_count")?,
        commit_count: overview.text("commitCount", "commit_count")?,
        files,
        about: overview.object_or_none("sidebarAboutData", "sidebar_about_data").map(about).transpose()?,
        layout: layout(payload)?,
    })
}
/// The model of the page data, None when the page has none or it does not fit.
fn payload<T>(tree: &Tree, root: Id, model: impl Fn(&J) -> Checked<T>) -> R<Option<T>> {
    let Some(data) = embedded_data(tree, root)?.filter(|d| *d != J::Null) else { return Ok(None) };
    match model(&data) {
        Ok(page) => Ok(Some(page)),
        Err(Bad::Invalid) => Ok(None),
        Err(Bad::Left(why)) => Err(why),
    }
}

// --- github_repo -----------------------------------------------------------------------------

pub struct Reading {
    markdown: String,
    meta: Vec<(&'static str, String)>,
}
impl From<Reading> for V {
    fn from(r: Reading) -> V {
        let meta = r.meta.into_iter().filter(|m| !m.1.is_empty()).map(|(k, v)| (V::from(k), v.into())).collect();
        V::rec("RepositoryReading", vec![("markdown", r.markdown.into()), ("meta", V::Map(meta))])
    }
}
struct Release {
    tag: String,
    url: String,
    date: String,
}
pub fn homepage(url: &str) -> R<Option<(String, String)>> {
    let Some(s) = segments(url)? else { return Ok(None) };
    let found = s.len() == 2 && named(&s);
    Ok(found.then(|| (s[0].clone(), s[1].clone())))
}
fn datetime(tree: &Tree, node: Id) -> String {
    let times = tree.walk(node).filter(|n| tree.name(*n) == "relative-time").map(|n| head(tree.at(n, "datetime"), 10));
    times.into_iter().find(|v| !v.is_empty()).unwrap_or("").to_string()
}
fn release(tree: &Tree, root: Id, owner: &str, name: &str) -> R<Option<Release>> {
    let prefix = lower(&format!("/{owner}/{name}/releases/tag/")).into_owned();
    for n in tree.walk(root) {
        if tree.tag(n) != t::A {
            continue;
        }
        let path = parts(tree.at(n, "href"))?.path;
        if lower(&path).starts_with(&prefix) {
            let date = datetime(tree, n);
            if !date.is_empty() {
                let tag = unquote(from(&path, chars(&prefix)));
                return Ok(Some(Release { tag, url: format!("https://github.com{path}"), date }));
            }
        }
    }
    Ok(None)
}
fn last_commit(tree: &Tree, root: Id) -> String {
    let found = tree.walk(root).find(|n| tree.attr(*n, "data-testid") == Some("latest-commit"));
    found.map_or_else(String::new, |n| datetime(tree, n))
}
fn archived_on(tree: &Tree, root: Id) -> String {
    for n in tree.walk(root) {
        if tree.tag(n) != t::TEXT {
            continue;
        }
        if let Some(m) = ARCHIVED.search(tree.text(n)) {
            return strip(m.at(1)).to_string();
        }
    }
    String::new()
}
fn count(value: Option<i64>, noun: &str) -> String {
    let one = noun.strip_suffix('s').unwrap_or(noun);
    value.map_or_else(String::new, |v| format!("{} {}", thousands(v), if v != 1 { noun } else { one }))
}
fn joined(parts: &[&str]) -> String {
    parts.iter().filter(|p| !p.is_empty()).copied().collect::<Vec<_>>().join(" \u{b7} ")
}
fn set_text(v: &Option<String>) -> Option<&str> {
    v.as_deref().filter(|s| !s.is_empty())
}
fn licence(license: Option<&License>) -> String {
    let Some(l) = license else { return String::new() };
    match (set_text(&l.spdx_id), set_text(&l.name)) {
        (Some(id), Some(name)) if id != "NOASSERTION" => format!("{id} ({name})"),
        (id, name) => name.or(id).unwrap_or("").to_string(),
    }
}
fn release_line(release: Option<&Release>, releases: Option<(Option<i64>, Option<i64>)>, options: Options) -> String {
    let counts = releases.map_or_else(String::new, |r| joined(&[&count(r.0, "releases"), &count(r.1, "tags")]));
    let Some(release) = release else {
        let Some(r) = releases else { return String::new() };
        return if r.0 == Some(0) { joined(&["none", &count(r.1, "tags")]) } else { counts };
    };
    joined(&[&format!("{}, {}", link(&release.tag, &release.url, options), release.date), &counts])
}
fn facts(tree: &Tree, page: &RepoPage, root: Id, repository: &(String, String), options: Options) -> R<Vec<String>> {
    let none = About::default();
    let about = page.about.as_ref().unwrap_or(&none);
    let shown = &page.shown;
    let branch = if page.layout.default_branch.is_empty() { &shown.name } else { &page.layout.default_branch };
    let commits = set_text(&page.commit_count);
    let last = last_commit(tree, root);
    let history = joined(&[
        &commits.map_or_else(String::new, |c| format!("{c} {}", if c == "1" { "commit" } else { "commits" })),
        &if last.is_empty() { String::new() } else { format!("last commit {last}") },
    ]);
    // The commit count and last commit belong to the ref the page shows (`/tree/3.0.0`).
    let elsewhere = !shown.name.is_empty() && shown.name != *branch;
    let release = release(tree, root, &repository.0, &repository.1)?;
    let stars = joined(&[&about.stargazers.map_or_else(String::new, thousands), &count(about.forks, "forks"), &count(about.watchers, "watching")]);
    let kind = REPO_KINDS.iter().find(|k| k.0 == shown.ref_type).map_or("ref", |k| k.1);
    let lines = [
        ("Homepage".to_string(), set_text(&about.website).map_or_else(String::new, |w| link(w, w, options))),
        ("Topics".to_string(), about.topics.join(", ")),
        ("License".to_string(), licence(about.license.as_ref())),
        ("Stars".to_string(), stars),
        ("Default branch".to_string(), if elsewhere { branch.clone() } else { joined(&[branch, &history]) }),
        (format!("Showing {kind} {}", shown.name), if elsewhere { history.clone() } else { String::new() }),
        (if release.is_some() { "Latest release" } else { "Releases" }.to_string(), release_line(release.as_ref(), about.releases, options)),
    ];
    let mut out: Vec<String> = lines.iter().filter(|l| !l.1.is_empty()).map(|(label, value)| format!("- {label}: {value}")).collect();
    if about.is_archived {
        let on = archived_on(tree, root);
        let on = if on.is_empty() { on } else { format!(" on {on}") };
        out.push(format!("- Archived{on}: read-only"));
    }
    let parent = about.parent_url.as_deref().map_or("", |u| u.trim_matches('/'));
    if about.is_fork && !parent.is_empty() {
        out.push(format!("- Fork of {}", link(parent, &format!("https://github.com/{parent}"), options)));
    }
    if about.is_mirror {
        out.push("- Mirror of a repository hosted elsewhere".into());
    }
    if about.is_template {
        out.push("- Template repository".into());
    }
    Ok(out)
}
/// The README's Markdown, "" when the repository has none, None when it is not found.
fn readme(tree: &mut Tree, page: &RepoPage, held: &Content, options: Options) -> R<Option<String>> {
    match page.files.iter().find(|f| f.0.as_deref() == Some("readme")) {
        None => Ok(Some(String::new())),
        Some(f) => readme_markdown(tree, held, f.1.as_deref(), options),
    }
}
/// The repository homepage, or its top level at a ref, as header, README and top-level names.
pub fn repo_reading(tree: &mut Tree, snapshot: &Page, held: &Content, options: Options) -> R<Option<Reading>> {
    let mut repository = match homepage(&snapshot.final_url)? {
        Some(r) => Some(r),
        None => homepage(&snapshot.url)?,
    };
    let at_ref = repository.is_none();
    if repository.is_none() {
        repository = match folder_page(&snapshot.final_url)? {
            Some(r) => Some(r),
            None => folder_page(&snapshot.url)?,
        };
    }
    let Some(mut repository) = repository else { return Ok(None) };
    let Some(page) = payload(tree, snapshot.root, repo_payload)? else { return Ok(None) };
    // A folder below the top level is github_tree.py's.
    if at_ref && !page.path.trim_matches('/').is_empty() {
        return Ok(None);
    }
    let layout = &page.layout;
    if !layout.owner_login.is_empty() && !layout.name.is_empty() {
        repository = (layout.owner_login.clone(), layout.name.clone());
    }
    let Some(readme) = readme(tree, &page, held, options)? else { return Ok(None) };
    let (owner, name) = &repository;
    let none = About::default();
    let about = page.about.as_ref().unwrap_or(&none);
    let description = squash(about.description.as_deref().unwrap_or(""));
    let branch = if layout.default_branch.is_empty() { &page.shown.name } else { &layout.default_branch };
    let shown = if page.shown.name.is_empty() { branch } else { &page.shown.name };
    let mut out = vec![format!("# {owner}/{name}"), description];
    out.push(facts(tree, &page, snapshot.root, &repository, options)?.join("\n"));
    let readme = strip(&readme);
    out.push(if readme.is_empty() { "This repository has no README." } else { readme }.to_string());
    let names = names_line(&page.items, page.total);
    if !names.is_empty() {
        let url = if shown.is_empty() { String::new() } else { format!("https://github.com/{owner}/{name}/tree/{shown}") };
        let of = if shown.is_empty() { String::new() } else { format!(" of {shown}") };
        let browse = if url.is_empty() { String::new() } else { format!("\n\n{}", link("Browse the files", &url, options)) };
        out.push(format!("# Files at the top level{of}\n\n{names}{browse}"));
    }
    let meta = vec![
        ("repository", format!("{owner}/{name}")),
        ("default_branch", branch.clone()),
        ("license", licence(about.license.as_ref())),
        ("stars", about.stargazers.map_or_else(String::new, |n| n.to_string())),
    ];
    out.retain(|p| !p.is_empty());
    Ok(Some(Reading { markdown: out.join("\n\n"), meta }))
}

// --- github_tree -----------------------------------------------------------------------------

struct TreePage {
    path: String,
    shown: Ref,
    items: Vec<TreeItem>,
    total: Option<i64>,
    /// `readme`, with its `rich_text`.
    readme: Option<Option<String>>,
    layout: Repo,
}
fn tree_payload(data: &J) -> Checked<TreePage> {
    let payload = Model::of(Model::of(data)?.required("payload", "payload")?)?;
    let route = Model::of(payload.required("codeViewTreeRoute", "code_view_tree_route")?)?;
    let tree = Model::of(route.required("tree", "tree")?)?;
    let readme = match tree.object_or_none("readme", "readme") {
        None => None,
        Some(r) => {
            r.str("displayName", "display_name", "README")?;
            Some(r.text("richText", "rich_text")?)
        }
    };
    Ok(TreePage {
        path: route.required("path", "path")?.str().ok_or(Bad::Invalid)?.to_string(),
        shown: ref_info(route, true)?,
        items: items(tree)?,
        total: tree.int("totalCount", "total_count")?,
        readme,
        layout: layout(payload)?,
    })
}
fn header(page: &TreePage, repository: &str, path: &str, options: Options) -> String {
    let shown = &page.shown;
    let commit = head(&shown.current_oid, 7);
    let kind = TREE_KINDS.iter().find(|k| k.0 == shown.ref_type).map_or("Ref", |k| k.1);
    let at = if shown.name.is_empty() { String::new() } else { format!("{kind} {}", shown.name) };
    let mut lines = vec![format!("- Folder `{path}` in {}", link(repository, &format!("https://github.com/{repository}"), options))];
    if !at.is_empty() {
        let commit = if commit.is_empty() { String::new() } else { format!(", commit {commit}") };
        lines.push(format!("- {at}{commit}"));
    }
    format!("# {repository}/{path}\n\n{}", lines.join("\n"))
}
/// `urllib.parse.quote(text)`.
fn quote(text: &str) -> String {
    let mut out = String::new();
    for b in text.bytes() {
        if b.is_ascii_alphanumeric() || b"_.-~/".contains(&b) {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}
fn names(page: &TreePage, repository: &str, path: &str) -> String {
    let mut out = vec![format!("# Files in {path}"), names_line(&page.items, page.total)];
    let held = page.items.len() as i64;
    if let Some(total) = page.total.filter(|t| *t > held) {
        out.push(format!("The page lists {} of this folder's {} entries; the other {} are not on it.", thousands(held), thousands(total), thousands(total - held)));
    }
    if !page.items.is_empty() && !page.shown.name.is_empty() {
        let base = format!("https://github.com/{repository}");
        let at = quote(&format!("{}/{path}", page.shown.name));
        out.push(format!("A file opens at {base}/blob/{at}/<name>, a folder at {base}/tree/{at}/<name>."));
    }
    out.join("\n\n")
}
/// A folder page as header, names and README.
pub fn tree_reading(tree: &mut Tree, snapshot: &Page, held: &Content, options: Options) -> R<Option<Reading>> {
    let repository = match folder_page(&snapshot.final_url)? {
        Some(r) => Some(r),
        None => folder_page(&snapshot.url)?,
    };
    let Some(repository) = repository else { return Ok(None) };
    let Some(page) = payload(tree, snapshot.root, tree_payload)? else { return Ok(None) };
    let path = page.path.trim_matches('/').to_string();
    if path.is_empty() {
        return Ok(None);
    }
    let layout = &page.layout;
    let (owner, name) = if layout.owner_login.is_empty() { repository } else { (layout.owner_login.clone(), layout.name.clone()) };
    let readme = match &page.readme {
        None => String::new(),
        Some(rich) => match readme_markdown(tree, held, rich.as_deref(), options)? {
            Some(r) => r,
            None => return Ok(None),
        },
    };
    let full = format!("{owner}/{name}");
    let readme = strip(&readme);
    let out = [header(&page, &full, &path, options), names(&page, &full, &path), if readme.is_empty() { "This folder has no README." } else { readme }.to_string()];
    let meta = vec![("repository", full), ("default_branch", layout.default_branch.clone()), ("folder", path), ("ref", page.shown.name.clone())];
    Ok(Some(Reading { markdown: out.join("\n\n"), meta }))
}
