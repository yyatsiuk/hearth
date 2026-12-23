//! `json.loads(text, strict=False)`, and what the readers of structured data ask of the result.
use crate::fail::{Fail, R};
use crate::py::{float_text, squash};
use crate::value::V;

#[derive(Clone, Debug, PartialEq)]
pub enum J {
    Null,
    Bool(bool),
    Int(i64),
    /// An integer beyond 64 bits, as Python prints it.
    Long(String),
    Float(f64),
    Str(String),
    List(Vec<J>),
    /// Keys in the order of their first appearance, the last value of each.
    Map(Vec<(String, J)>),
}
/// Deeper texts are left to Python, whose limit depends on its stack.
const DEEPEST: usize = 500;

impl J {
    /// `value.get(name)` of a dict; None for anything else.
    pub fn get(&self, name: &str) -> Option<&J> {
        if let J::Map(held) = self { held.iter().find(|f| f.0 == name).map(|f| &f.1) } else { None }
    }
    pub fn str(&self) -> Option<&str> {
        if let J::Str(s) = self { Some(s) } else { None }
    }
    pub fn list(&self) -> Option<&[J]> {
        if let J::List(l) = self { Some(l) } else { None }
    }
    pub fn is_map(&self) -> bool {
        matches!(self, J::Map(_))
    }
    /// `value if isinstance(value, list) else [value]`.
    pub fn each(&self) -> &[J] {
        if let J::List(l) = self { l } else { std::slice::from_ref(self) }
    }
    /// `bool(value)`.
    pub fn truth(&self) -> bool {
        match self {
            J::Null => false,
            J::Bool(b) => *b,
            J::Int(n) => *n != 0,
            J::Long(_) => true,
            J::Float(x) => *x != 0.0,
            J::Str(s) => !s.is_empty(),
            J::List(l) => !l.is_empty(),
            J::Map(m) => !m.is_empty(),
        }
    }
    /// `structured product data`'s `scalar`: a text or number as one line, else "".
    pub fn scalar(&self) -> String {
        match self {
            J::Str(s) => squash(s),
            J::Int(n) => n.to_string(),
            J::Long(n) => n.clone(),
            J::Float(x) if x.is_nan() => "nan".into(),
            J::Float(x) => float_text(*x),
            _ => String::new(),
        }
    }
}
/// None where Python raises ValueError.
pub fn loads(text: &str) -> R<Option<J>> {
    let mut p = Parser { s: text, at: 0 };
    p.blank();
    match p.value(0) {
        Ok(made) => {
            p.blank();
            Ok((p.at == text.len()).then_some(made))
        }
        Err(None) => Ok(None),
        Err(Some(why)) => Err(why),
    }
}
struct Parser<'a> {
    s: &'a str,
    at: usize,
}
/// `None`: not JSON.
type Got<T> = Result<T, Option<Fail>>;

impl<'a> Parser<'a> {
    fn rest(&self) -> &'a str {
        &self.s[self.at..]
    }
    fn next(&self) -> u8 {
        self.s.as_bytes().get(self.at).copied().unwrap_or(0)
    }
    fn blank(&mut self) {
        self.at = self.s.len() - self.rest().trim_start_matches([' ', '\t', '\n', '\r']).len();
    }
    fn word(&mut self, word: &str, made: J) -> Got<J> {
        if !self.rest().starts_with(word) {
            return Err(None);
        }
        self.at += word.len();
        Ok(made)
    }
    fn value(&mut self, depth: usize) -> Got<J> {
        if depth > DEEPEST {
            return Err(Some(Fail::Python("JSON nested very deeply")));
        }
        match self.next() {
            b'"' => Ok(J::Str(self.string()?)),
            b'{' => self.map(depth),
            b'[' => self.list(depth),
            b'n' => self.word("null", J::Null),
            b't' => self.word("true", J::Bool(true)),
            b'f' => self.word("false", J::Bool(false)),
            b'N' => self.word("NaN", J::Float(f64::NAN)),
            b'I' => self.word("Infinity", J::Float(f64::INFINITY)),
            b'-' if self.rest().starts_with("-Infinity") => self.word("-Infinity", J::Float(f64::NEG_INFINITY)),
            _ => self.number(),
        }
    }
    fn digits(&mut self) -> usize {
        let n = self.rest().bytes().take_while(u8::is_ascii_digit).count();
        self.at += n;
        n
    }
    fn number(&mut self) -> Got<J> {
        let start = self.at;
        self.at += usize::from(self.next() == b'-');
        if self.next() == b'0' {
            self.at += 1;
        } else if self.digits() == 0 {
            return Err(None);
        }
        let whole = self.at;
        for part in [true, false] {
            let before = self.at;
            if part && self.next() == b'.' {
                self.at += 1;
            } else if !part && matches!(self.next(), b'e' | b'E') {
                self.at += 1;
                self.at += usize::from(matches!(self.next(), b'+' | b'-'));
            } else {
                continue;
            }
            if self.digits() == 0 {
                self.at = before;
            }
        }
        let text = &self.s[start..self.at];
        if self.at > whole {
            return Ok(J::Float(text.parse().map_err(|_| None)?));
        }
        if text.len() > 4300 {
            return Err(None); // Python refuses to convert so many digits
        }
        Ok(text.parse().map_or_else(|_| J::Long(text.into()), J::Int))
    }
    fn list(&mut self, depth: usize) -> Got<J> {
        self.at += 1;
        let mut out = vec![];
        self.blank();
        if self.next() == b']' {
            self.at += 1;
            return Ok(J::List(out));
        }
        loop {
            self.blank();
            out.push(self.value(depth + 1)?);
            self.blank();
            self.at += 1;
            match self.s.as_bytes().get(self.at - 1) {
                Some(b',') => {}
                Some(b']') => return Ok(J::List(out)),
                _ => return Err(None),
            }
        }
    }
    fn map(&mut self, depth: usize) -> Got<J> {
        self.at += 1;
        let mut out: Vec<(String, J)> = vec![];
        let mut places = std::collections::HashMap::new();
        self.blank();
        if self.next() == b'}' {
            self.at += 1;
            return Ok(J::Map(out));
        }
        loop {
            self.blank();
            if self.next() != b'"' {
                return Err(None);
            }
            let name = self.string()?;
            self.blank();
            if self.next() != b':' {
                return Err(None);
            }
            self.at += 1;
            self.blank();
            let value = self.value(depth + 1)?;
            match places.get(&name) {
                Some(i) => {
                    let old: &mut (String, J) = &mut out[*i];
                    old.1 = value;
                }
                None => {
                    places.insert(name.clone(), out.len());
                    out.push((name, value));
                }
            }
            self.blank();
            self.at += 1;
            match self.s.as_bytes().get(self.at - 1) {
                Some(b',') => {}
                Some(b'}') => return Ok(J::Map(out)),
                _ => return Err(None),
            }
        }
    }
    fn hex(&mut self) -> Got<u32> {
        let four = self.rest().get(..4).filter(|h| h.bytes().all(|b| b.is_ascii_hexdigit())).ok_or(None)?;
        self.at += 4;
        u32::from_str_radix(four, 16).map_err(|_| None)
    }
    fn string(&mut self) -> Got<String> {
        self.at += 1;
        let mut out = String::new();
        loop {
            let run = self.rest().find(['"', '\\']).ok_or(None)?;
            out.push_str(&self.rest()[..run]);
            self.at += run + 1;
            if self.s.as_bytes()[self.at - 1] == b'"' {
                return Ok(out);
            }
            let mark = self.next();
            self.at += 1;
            out.push(match mark {
                b'"' | b'\\' | b'/' => mark as char,
                b'b' => '\x08',
                b'f' => '\x0c',
                b'n' => '\n',
                b'r' => '\r',
                b't' => '\t',
                b'u' => {
                    let first = self.hex()?;
                    let mut code = first;
                    if (0xd800..0xdc00).contains(&first) && self.rest().starts_with("\\u") {
                        let back = self.at;
                        self.at += 2;
                        match self.hex() {
                            Ok(second @ 0xdc00..0xe000) => code = 0x10000 + ((first - 0xd800) << 10) + (second - 0xdc00),
                            _ => self.at = back,
                        }
                    }
                    char::from_u32(code).ok_or(Some(Fail::Python("half of a surrogate pair in JSON")))?
                }
                _ => return Err(None),
            });
        }
    }
}
impl From<&V> for J {
    fn from(v: &V) -> J {
        match v {
            V::None => J::Null,
            V::Bool(b) => J::Bool(*b),
            V::Int(n) => J::Int(*n),
            V::Long(n) => J::Long(n.clone()),
            V::Float(x) => J::Float(*x),
            V::Str(s) => J::Str(s.clone()),
            V::List(l) | V::Set(l) => J::List(l.iter().map(Into::into).collect()),
            V::Map(m) => J::Map(m.iter().map(|(k, v)| (k.str().to_string(), v.into())).collect()),
            other => panic!("not JSON: {other:?}"),
        }
    }
}
impl From<J> for V {
    fn from(j: J) -> V {
        match j {
            J::Null => V::None,
            J::Bool(b) => V::Bool(b),
            J::Int(n) => V::Int(n),
            J::Long(n) => V::Long(n),
            J::Float(x) => V::Float(x),
            J::Str(s) => V::Str(s),
            J::List(l) => V::List(l.into_iter().map(Into::into).collect()),
            J::Map(m) => V::Map(m.into_iter().map(|(k, v)| (V::Str(k), v.into())).collect()),
        }
    }
}
