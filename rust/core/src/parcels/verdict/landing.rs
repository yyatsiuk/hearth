//! `engine.detect.landing`
use crate::fail::R;
use crate::joint::detect_verdict::Block;
use crate::patterns::detect_landing::{DOI, VIEW};
use crate::py::lower;
use crate::url::{unquote, urlsplit};

pub fn requested_doi(url: &str) -> R<Option<String>> {
    let Some(parts) = urlsplit(url)? else { return Ok(None) };
    let path = unquote(&parts.path);
    Ok(DOI.search(&path).map(|m| lower(&VIEW.put(m.at(1).trim_end_matches(['/', '.']), "")).into_owned()))
}
pub fn lost_document(requested: &str, end: &str, text: &str, markers: &str) -> R<Option<Block>> {
    let Some(doi) = requested_doi(requested)? else { return Ok(None) };
    let Some(parts) = urlsplit(end)? else { return Ok(None) };
    if parts.path.split('/').filter(|s| !s.is_empty()).count() > 1 {
        return Ok(None);
    }
    let landed = unquote(end);
    let decoded = if markers.contains('%') { unquote(markers) } else { String::new() };
    if [landed.as_str(), text, markers, decoded.as_str()].iter().any(|part| lower(part).contains(&doi)) {
        return Ok(None);
    }
    Ok(Some(Block {
        kind: "home_redirect".into(),
        evidence: format!("The requested document (DOI {doi}) redirected to the site's front page ({end}), which does not mention it."),
        suggestion: format!("Check the link, or try https://doi.org/{doi}."),
    }))
}
