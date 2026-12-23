//! `engine.extract.content_images`
use super::{Fail, Id, R, Tree, parse_float, py};
use crate::data::content_images::{MAX_REFERENCES, REFERENCE_CHARS};
use crate::names::t;
use crate::patterns::content_images::{DECORATION, SUBJECT};
use crate::url::{unquote, urlsplit};
use std::collections::HashSet;

/// Pictures by address, in the order they were first kept: address, description, named.
#[derive(Default)]
struct Photos {
    held: Vec<(String, String, bool)>,
    seen: HashSet<String>,
}

/// The code of the note and its `image_references` detail.
pub fn content_images(tree: &Tree, root: Id, diagrams: &[&str], words: i64) -> R<Option<(String, String)>> {
    let mut photos = Photos::default();
    let mut stack = vec![(root, false)];
    while let Some((n, linked)) = stack.pop() {
        if matches!(tree.tag(n), t::ASIDE | t::FOOTER | t::HEADER | t::NAV | t::BUTTON)
            || matches!(tree.attr(n, "role"), Some("navigation" | "banner" | "contentinfo" | "complementary" | "button"))
        {
            continue;
        }
        if tree.tag(n) == t::IMG {
            consider(tree, n, linked, diagrams, &mut photos)?;
        } else {
            let below = linked || tree.tag(n) == t::A;
            stack.extend(tree.kids(n).iter().rev().map(|c| (*c, below)));
        }
    }
    let gallery = photos.held.len() >= 2 && words <= 24 * photos.held.len() as i64;
    let figures: Vec<(&str, &str)> = photos.held.iter().filter(|p| p.2 || gallery).map(|p| (p.0.as_str(), p.1.as_str())).collect();
    if figures.is_empty() {
        return Ok(None);
    }
    let mut lines: Vec<String> = vec![];
    let mut used = 0;
    for (src, alt) in &figures {
        if lines.len() >= MAX_REFERENCES as usize {
            break;
        }
        let description = if py::chars(alt) > 80 {
            format!("{}…", py::head(alt, 79))
        } else if alt.is_empty() {
            "(no alt text)".into()
        } else {
            alt.to_string()
        };
        let line = format!("{src} — {description}");
        let size = py::chars(&line) + 1;
        if used + size <= REFERENCE_CHARS as usize {
            lines.push(line);
            used += size;
        }
    }
    let omitted = figures.len() - lines.len();
    if omitted > 0 {
        lines.push(format!("{omitted} more image references omitted."));
    }
    Ok(Some((format!("content_images:{}", figures.len()), lines.join("\n"))))
}
fn consider(tree: &Tree, n: Id, linked: bool, diagrams: &[&str], photos: &mut Photos) -> R<()> {
    let src = tree.at(n, "src");
    if !(src.starts_with("https://") || src.starts_with("http://")) || diagrams.contains(&src) {
        return Ok(());
    }
    let size = |name| parse_float(tree.attr(n, name).unwrap_or("0"));
    let (Some(width), Some(height)) = (size("rendered-width"), size("rendered-height")) else { return Ok(()) };
    if !(width >= 96.0 && height >= 32.0) {
        return Ok(());
    }
    let alt = py::squash(tree.at(n, "alt"));
    let split = urlsplit(src)?.ok_or(Fail::Python("a picture address that urlsplit refuses"))?;
    let path = py::fold(&unquote(&split.path));
    let label = py::fold(&alt);
    if DECORATION.is(&label) || DECORATION.is(path.rsplit('/').next().unwrap_or("")) {
        return Ok(());
    }
    // `path.rsplit("/", 2)`: the last part, and the one before it when there is one.
    let mut parts = path.rsplitn(3, '/');
    let (last, before) = (parts.next().unwrap_or(""), parts.next());
    let named = SUBJECT.is(last)
        || before.is_some_and(|p| SUBJECT.whole(p).is_some())
        || (SUBJECT.is(&label) && (py::split(&label).count() <= 6 || SUBJECT.starts(&label).is_some()));
    if (named || (!linked && width >= 200.0 && height >= 100.0)) && !photos.seen.contains(src) {
        photos.seen.insert(src.to_string());
        photos.held.push((src.to_string(), alt, named));
    }
    Ok(())
}
