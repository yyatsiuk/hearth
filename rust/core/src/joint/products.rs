//! Values of structured product data, and money.

/// `engine.extract.product.data`, the part other parcels use
pub mod product_data {
    use crate::joint::json::J;
    use crate::names::t;
    use crate::py::{split, strip};
    use crate::tree::{Id, Tree};

    /// The dicts of a value or list.
    pub fn objects(value: &J) -> Vec<&J> {
        value.each().iter().filter(|v| v.is_map()).collect()
    }
    /// `scalar` is `J::scalar`.
    pub fn elements(tree: &Tree, root: Id) -> Vec<Id> {
        let (mut stack, mut out) = (vec![root], vec![]);
        while let Some(n) = stack.pop() {
            if framed(tree, n) || matches!(tree.tag(n), t::IFRAME | t::TEMPLATE | t::NOSCRIPT) {
                continue;
            }
            out.push(n);
            stack.extend(tree.kids(n).iter().rev());
        }
        out
    }
    fn framed(tree: &Tree, n: Id) -> bool {
        tree.frame_url(n).is_some_and(|u| !u.is_empty())
    }
    pub fn property(tree: &Tree, n: Id) -> String {
        let stated = ["content", "href", "datetime", "value", "src"].iter().find_map(|k| tree.attr(n, k));
        stated.map_or_else(|| strip(&tree.text_content(n)).to_string(), str::to_string)
    }
    /// The item of an `itemscope` element: a nested one supplies one value and keeps its own properties.
    pub fn micro_item(tree: &Tree, root: Id) -> J {
        let mut values: Vec<(String, Vec<J>)> = vec![];
        let mut stack: Vec<Id> = tree.kids(root).iter().rev().copied().collect();
        while let Some(n) = stack.pop() {
            if framed(tree, n) || matches!(tree.tag(n), t::IFRAME | t::TEMPLATE | t::SCRIPT | t::NOSCRIPT) {
                continue;
            }
            let (props, nested) = (tree.at(n, "itemprop"), tree.has(n, "itemscope"));
            if split(props).next().is_some() {
                let value = if nested { micro_item(tree, n) } else { J::Str(property(tree, n)) };
                for prop in split(props) {
                    match values.iter_mut().find(|v| v.0 == prop) {
                        Some(held) => held.1.push(value.clone()),
                        None => values.push((prop.into(), vec![value.clone()])),
                    }
                }
            }
            if !nested {
                stack.extend(tree.kids(n).iter().rev());
            }
        }
        let types = J::List(split(tree.at(root, "itemtype")).map(|w| J::Str(w.into())).collect());
        let mut out = vec![("@type".to_string(), types)];
        for (k, mut v) in values {
            let value = if v.len() == 1 { v.remove(0) } else { J::List(v) };
            match out.iter_mut().find(|f| f.0 == k) {
                Some(f) => f.1 = value,
                None => out.push((k, value)),
            }
        }
        J::Map(out)
    }
}

/// `engine.extract.product.price`, the part other parcels use
pub mod product_price {
    use crate::patterns::product_price::{DECLARED_MONEY_1, MONEY};
    use crate::py::{chars, digit_value, strip};
    use crate::value::V;
    use std::cmp::Ordering;

    /// `Decimal(text)` for digits with an optional fraction.
    #[derive(Clone, Debug)]
    pub struct Decimal {
        whole: String,
        part: String,
    }
    impl Decimal {
        pub fn new(text: &str) -> Decimal {
            let ascii: String = text.chars().map(|c| digit_value(c).map_or(c, |d| char::from(b'0' + d as u8))).collect();
            let (whole, part) = ascii.split_once('.').unwrap_or((&ascii, ""));
            Decimal { whole: whole.trim_start_matches('0').into(), part: part.into() }
        }
        fn key(&self) -> (usize, &str, &str) {
            (self.whole.len(), &self.whole, self.part.trim_end_matches('0'))
        }
    }
    impl PartialEq for Decimal {
        fn eq(&self, other: &Decimal) -> bool {
            self.key() == other.key()
        }
    }
    impl Eq for Decimal {}
    impl Ord for Decimal {
        fn cmp(&self, other: &Decimal) -> Ordering {
            self.key().cmp(&other.key())
        }
    }
    impl PartialOrd for Decimal {
        fn partial_cmp(&self, other: &Decimal) -> Option<Ordering> {
            Some(self.cmp(other))
        }
    }
    /// `str(decimal)`.
    impl std::fmt::Display for Decimal {
        fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            let zeros = self.part.len() - self.part.trim_start_matches('0').len();
            if self.whole.is_empty() && zeros >= 6 {
                // Python writes 0.0000001 as 1E-7, and 0.0000000 as 0E-7.
                let digits = &self.part[zeros..];
                let (first, more) = digits.split_at(usize::from(!digits.is_empty()));
                let power = if digits.is_empty() { self.part.len() } else { zeros + 1 };
                if digits.is_empty() && power <= 6 {
                    return write!(f, "0.{}", self.part);
                }
                let dot = if more.is_empty() { "" } else { "." };
                return write!(f, "{}{dot}{more}E-{power}", if first.is_empty() { "0" } else { first });
            }
            let whole = if self.whole.is_empty() { "0" } else { &self.whole };
            if self.part.is_empty() { write!(f, "{whole}") } else { write!(f, "{whole}.{}", self.part) }
        }
    }
    impl From<Decimal> for V {
        fn from(d: Decimal) -> V {
            V::rec("Decimal", vec![("text", d.to_string().into())])
        }
    }
    #[derive(Clone, Debug, PartialEq)]
    pub struct Price {
        pub text: String,
        pub number: Decimal,
        pub currency: String,
    }
    impl From<Price> for V {
        fn from(p: Price) -> V {
            V::rec("Price", vec![("text", p.text.into()), ("number", p.number.into()), ("currency", p.currency.into())])
        }
    }
    impl From<&V> for Price {
        fn from(v: &V) -> Price {
            Price { text: v.get("text").str().into(), number: Decimal::new(v.get("number").get("text").str()), currency: v.get("currency").str().into() }
        }
    }
    pub fn money(text: &str) -> Option<Price> {
        if chars(text) > 80 {
            return None;
        }
        let m = MONEY.whole(strip(text))?;
        let (currency, number) = if m.at(1).is_empty() { (m.at(4), m.at(3)) } else { (m.at(1), m.at(2)) };
        Some(Price { text: strip(text).into(), number: Decimal::new(&number.replace(',', "")), currency: currency.into() })
    }
    pub fn declared_money(text: &str) -> Option<Price> {
        if chars(text) <= 40 && DECLARED_MONEY_1.whole(text).is_some() {
            return Some(Price { text: text.into(), number: Decimal::new(&text.replace(',', "")), currency: String::new() });
        }
        money(text)
    }
    pub fn different(left: &Price, right: &Price) -> bool {
        let code = |p: &Price| match p.currency.as_str() {
            "\u{20ac}" => "EUR".to_string(),
            "\u{a3}" => "GBP".to_string(),
            other => other.to_string(),
        };
        let (one, two) = (code(left), code(right));
        left.number != right.number || (chars(&one) == 3 && chars(&two) == 3 && one != two)
    }
}

/// `engine.extract.product.reading.literal`
pub mod product_reading {
    use crate::patterns::product_reading::LITERAL_1;
    use crate::py::{chars, head, rstrip, squash, unescape};

    /// A value as one line of plain Markdown, cut at `limit` characters (400 unless the caller says otherwise).
    pub fn literal(value: &str, limit: usize) -> String {
        let mut value = squash(&unescape(value));
        if chars(&value) > limit {
            value = format!("{}\u{2026}", rstrip(head(&value, limit)));
        }
        LITERAL_1.sub(&value, |m, out| {
            out.push('\\');
            out.push_str(m.all());
        }).into_owned()
    }
}

/// `engine.extract.product.text_price`, the part other parcels use
pub mod product_text_price {
    use crate::data::product_text_price::OWN_TEXT;
    use crate::names::t;
    use crate::patterns::product_text_price::MONEY;
    use crate::py::{chars, digit, lines, squash, strip};
    use crate::tree::{Id, Tree};
    use crate::value::V;

    #[derive(Clone, Debug, PartialEq)]
    pub struct Amount {
        /// As printed on the page, with its unit or qualifier.
        pub shown: String,
        /// The digits, for telling two amounts apart.
        pub key: String,
    }
    impl From<Amount> for V {
        fn from(a: Amount) -> V {
            V::rec("Amount", vec![("shown", a.shown.into()), ("key", a.key.into())])
        }
    }
    /// Every non-zero amount of money in a piece of text.
    pub fn amounts(text: &str) -> Vec<Amount> {
        let line = squash(text);
        let number = |m: &crate::re::Match| m.name("a").filter(|a| !a.is_empty()).or(m.name("b")).unwrap_or("").to_string();
        let found: Vec<_> = MONEY.each(&line).into_iter().filter(|m| number(m).contains(|c| matches!(c, '1'..='9'))).collect();
        let whole = found.len() == 1 && chars(&line) as i64 <= OWN_TEXT;
        let shown = |m: &crate::re::Match| if whole { line.clone() } else { strip(m.all()).to_string() };
        found.iter().map(|m| Amount { shown: shown(m), key: number(m).chars().filter(|c| crate::py::decimal(*c)).collect() }).collect()
    }
    pub fn shows_price(text: &str) -> bool {
        text.contains(digit) && lines(text).into_iter().any(|l| !amounts(l).is_empty())
    }
    /// The heading the product data matched, else the page's only shown h1.
    pub fn main_heading(tree: &Tree, root: Id, named: &[Id]) -> Option<Id> {
        if let Some(n) = named.first() {
            return Some(*n);
        }
        let mut shown = tree.walk(root).filter(|n| tree.tag(*n) == t::H1 && tree.boxed(*n));
        shown.next().filter(|_| shown.next().is_none())
    }
}
