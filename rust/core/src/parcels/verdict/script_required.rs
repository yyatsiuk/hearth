//! `engine.detect.script_required`
use crate::data::detect_script_required::{LEFTOVER_UNITS, MAX_UNITS};
use crate::patterns::detect_script_required::{NOTICE, SENTENCE};
use crate::py::{head, squash, strip, units};

pub fn script_required(text: &str, read: i64) -> Option<String> {
    if read >= MAX_UNITS {
        return None;
    }
    let joined = if text.contains('\n') { text.to_string() } else { squash(text) };
    let sentences: Vec<&str> = SENTENCE.split(&joined).into_iter().flatten().map(|s| strip(s).trim_start_matches(['#', '*', '>', ' '])).collect();
    let (notices, rest): (Vec<&str>, Vec<&str>) = sentences.into_iter().filter(|s| !s.is_empty()).partition(|s| NOTICE.is(s));
    if !notices.is_empty() && units(&rest.join(" ")) as i64 <= LEFTOVER_UNITS {
        return Some(head(&notices.join(" "), 200).to_string());
    }
    None
}
