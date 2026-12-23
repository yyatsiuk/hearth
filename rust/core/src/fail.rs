//! Why a function gives no answer. Pass it up with `?`; nothing in a parcel catches it.
#[derive(Debug, Clone, PartialEq)]
pub enum Fail {
    /// The page has something this port leaves to today's Python. Counted by its text, so the text names the reason only.
    Python(&'static str),
    /// A function of another parcel that is not ported yet: "tex.tex".
    Waiting(&'static str),
}
pub type R<T> = Result<T, Fail>;

/// The body of a function that is not ported yet.
pub fn waiting<T>(name: &'static str) -> R<T> {
    Err(Fail::Waiting(name))
}
