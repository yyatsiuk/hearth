//! `engine.detect.region_restricted`
use super::split_url;
use crate::data::detect_region_restricted::MAX_UNITS;
use crate::fail::R;
use crate::patterns::detect_region_restricted::SEGMENT;
use crate::py::lower;
use crate::url::unquote;

pub fn region_restriction(requested: &str, end: &str, units: i64) -> R<Option<String>> {
    let (asked, landed) = (split_url(requested)?.path, split_url(end)?.path);
    let (asked, landed) = (asked.trim_end_matches('/'), landed.trim_end_matches('/'));
    if units >= MAX_UNITS || lower(asked) == lower(landed) {
        return Ok(None);
    }
    Ok(unquote(landed).split('/').find(|segment| SEGMENT.whole(segment).is_some()).map(str::to_string))
}
