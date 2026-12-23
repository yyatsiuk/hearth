//! `engine.extract.react_stream`
use crate::fail::{Fail, R};
use crate::joint::json::{J, loads};
use crate::patterns::react_stream::PUSH;
use crate::py::{lower, partition, strip};
use crate::tree::{Id, Tree};

/// What a row holds: parsed JSON, or a length-prefixed string whose leading dollar sign belongs to its content.
#[derive(Debug)]
pub enum Row {
    Json(J),
    Literal(String),
}

/// `json.loads` as it is strict: no control character inside a string. The shared reader is the lenient one.
fn strict_loads(text: &str) -> R<Option<J>> {
    let (mut inside, mut escaped) = (false, false);
    for b in text.bytes() {
        if !inside {
            inside = b == b'"';
        } else if b < 0x20 {
            return Ok(None);
        } else if escaped {
            escaped = false;
        } else if b == b'\\' {
            escaped = true;
        } else if b == b'"' {
            inside = false;
        }
    }
    loads(text)
}

pub fn chunks(tree: &Tree, root: Id, include_frames: bool) -> R<Vec<String>> {
    let mut out = vec![];
    let mut pending = vec![root];
    while let Some(node) = pending.pop() {
        if matches!(tree.name(node), "template" | "noscript") || (!include_frames && tree.frame_url(node).is_some_and(|f| !f.is_empty())) {
            continue;
        }
        if tree.name(node) != "script" {
            pending.extend(tree.kids(node).iter().rev());
            continue;
        }
        let kind = lower(strip(partition(tree.at(node, "type"), ";").0));
        if !matches!(&*kind, "" | "module" | "text/javascript" | "application/javascript") {
            continue;
        }
        if !tree.at(node, "src").is_empty() {
            continue;
        }
        let script = tree.text_content(node);
        let Some(found) = PUSH.whole(&script) else { continue };
        let Some(J::List(mut data)) = strict_loads(found.at(1))? else { continue };
        let one = match data.first() {
            Some(J::Int(n)) => *n == 1,
            Some(J::Float(x)) => *x == 1.0,
            Some(J::Bool(b)) => *b,
            _ => false,
        };
        if data.len() == 2 && one && let Some(J::Str(text)) = data.pop() {
            out.push(text);
        }
    }
    Ok(out)
}

/// `_ROW.match(chunks, position)`: the id's end, a declared length, the match's end.
fn row_start(chunks: &[u8], position: usize) -> Option<(usize, Option<usize>, usize)> {
    let hex = |at: usize| {
        let held = chunks.get(at..).unwrap_or_default();
        held.iter().take(9).take_while(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')).count()
    };
    let n = hex(position);
    if position > chunks.len() || n > 8 || chunks.get(position + n) != Some(&b':') {
        return None;
    }
    let (id_end, after) = (position + n, position + n + 1);
    if chunks.get(after) == Some(&b'T') {
        let m = hex(after + 1);
        if (1..=8).contains(&m) && chunks.get(after + 1 + m) == Some(&b',') {
            let digits = std::str::from_utf8(&chunks[after + 1..after + 1 + m]).ok()?;
            let length = usize::from_str_radix(digits, 16).ok()?;
            return Some((id_end, Some(length), after + m + 2));
        }
    }
    Some((id_end, None, after))
}

/// The rows of the served data, in order.
pub fn records(tree: &Tree, root: Id, limit: Option<usize>, include_frames: bool, include_text: bool) -> R<Vec<(String, Row)>> {
    let mut held: Vec<u8> = vec![];
    for chunk in chunks(tree, root, include_frames)? {
        if limit.is_some_and(|l| held.len() + chunk.len() > l) {
            return Ok(vec![]);
        }
        held.extend_from_slice(chunk.as_bytes());
    }
    let mut out = vec![];
    let mut position = 0;
    while let Some((id_end, length, end)) = row_start(&held, position) {
        // The id is hex digits.
        let ident = String::from_utf8_lossy(&held[position..id_end]).into_owned();
        if let Some(length) = length {
            position = end.saturating_add(length);
            if include_text {
                if position > held.len() || (position < held.len() && row_start(&held, position).is_none()) {
                    break;
                }
                let Ok(literal) = std::str::from_utf8(&held[end..position]) else { break };
                out.push((ident, Row::Literal(literal.to_string())));
            }
            continue;
        }
        if include_text && held.get(end) == Some(&b'T') {
            break;
        }
        let stop = held.get(end..).and_then(|rest| rest.iter().position(|b| *b == b'\n')).map_or(held.len(), |i| end + i);
        let row = held.get(end..stop).unwrap_or_default();
        position = stop + 1;
        // `json.loads` of bytes guesses the encoding from zero bytes, and drops a byte order mark.
        if row.len() >= 2 && (row[0] == 0 || row[1] == 0) {
            return Err(Fail::Python("a row of the served data with zero bytes at its start"));
        }
        let row = row.strip_prefix(b"\xef\xbb\xbf").unwrap_or(row);
        let Ok(row) = std::str::from_utf8(row) else { continue };
        if let Some(value) = strict_loads(row)? {
            out.push((ident, Row::Json(value)));
        }
    }
    Ok(out)
}
