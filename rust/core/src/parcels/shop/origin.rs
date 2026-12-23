//! `hearth.origin`: `normalize_origin`, which keeps only the scheme and the authority.
//!
//! `httpx` writes the address anew on the way, which changes nothing that is kept for a name of ASCII letters; a name
//! that needs IDNA or an IPv6 address is left to Python.
use crate::data::origin::UNSAFE_PORTS;
use crate::fail::{Fail, R};
use crate::patterns::origin::LABEL;
use crate::py::{chars, lower};
use crate::url::urlsplit;

/// `str(int(part)) == part` and at most 255: a part of an IPv4 address as `ipaddress` takes it.
fn octet(part: &str) -> bool {
    part.parse::<u8>().is_ok_and(|n| n.to_string() == part)
}

/// `origin.normalize_origin`: None where Python raises ValueError.
pub fn normalize_origin(value: &str) -> R<Option<String>> {
    let url = if value.contains("://") { value.to_string() } else { format!("https://{value}") };
    connected(&url)
}

/// `normalize_connected_url(url)` without its path, query and fragment.
fn connected(value: &str) -> R<Option<String>> {
    if !(1..=8192).contains(&chars(value)) || value.chars().any(|c| (c as u32) < 32 || c as u32 == 127 || c == '\\') {
        return Ok(None);
    }
    let Some(original) = urlsplit(value)? else { return Ok(None) };
    let Some(host) = original.hostname() else { return Ok(None) };
    if !matches!(&*lower(&original.scheme), "http" | "https") || host.ends_with("..") || original.netloc.contains('@') {
        return Ok(None);
    }
    if !host.is_ascii() {
        return Err(Fail::Python("a host that needs IDNA or IP rules"));
    }
    let Ok(port) = original.port() else { return Ok(None) };
    // Percent-encoded by `httpx` when longer than it takes.
    if !value.is_ascii() && chars(value) > 5000 {
        return Err(Fail::Python("an address too long once encoded"));
    }
    // Anything else is refused later: by the label rule, or for the "%" that `httpx` writes.
    if !host.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'.' || b == b'-') {
        return Ok(None);
    }
    let name = host.strip_suffix('.').unwrap_or(&host);
    let labels: Vec<&str> = name.split('.').collect();
    let last = labels.last().copied().unwrap_or("");
    let numbers = labels.len() == 4 && labels.iter().all(|l| crate::py::every(l, |c| c.is_ascii_digit()));
    let address = numbers && labels.iter().all(|l| octet(l));
    if numbers && name == host && !address {
        return Ok(None);
    }
    if !address {
        if name.len() > 253 || !labels.iter().all(|l| LABEL.starts(l).is_some()) {
            return Ok(None);
        }
        if crate::py::every(last, |c| c.is_ascii_digit()) || last.starts_with("0x") {
            return Ok(None);
        }
        if labels.iter().any(|l| l.starts_with("xn--")) {
            return Err(Fail::Python("a host that needs IDNA or IP rules"));
        }
    }
    let scheme = lower(&original.scheme).into_owned();
    let standard = if scheme == "http" { 80 } else { 443 };
    let port = port.filter(|p| *p != standard);
    if port.is_some_and(|p| (p < 1024 && p != 80 && p != 443) || UNSAFE_PORTS.contains(&i64::from(p))) {
        return Ok(None);
    }
    let authority = port.map_or_else(|| name.to_string(), |p| format!("{name}:{p}"));
    Ok(Some(format!("{scheme}://{authority}")))
}
