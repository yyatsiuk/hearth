//! The serial form of one recorded page (bench/record.py writes it): strings, nodes, cases.
use crate::tree::{Id, Kind, More, Rect, Tree};
use crate::value::V;

pub struct Case {
    pub name: String,
    pub given: V,
    pub answer: V,
}
struct Reader<'a> {
    data: &'a [u8],
    at: usize,
    strings: Vec<&'a str>,
}
type Bad = String;

impl<'a> Reader<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8], Bad> {
        let part = self.data.get(self.at..self.at + n).ok_or("the recording ends too early")?;
        self.at += n;
        Ok(part)
    }
    fn byte(&mut self) -> Result<u8, Bad> {
        Ok(self.take(1)?[0])
    }
    fn u32(&mut self) -> Result<u32, Bad> {
        Ok(u32::from_le_bytes(self.take(4)?.try_into().unwrap()))
    }
    fn eight(&mut self) -> Result<[u8; 8], Bad> {
        Ok(self.take(8)?.try_into().unwrap())
    }
    fn count(&mut self) -> Result<usize, Bad> {
        Ok(self.u32()? as usize)
    }
    fn string(&mut self) -> Result<&'a str, Bad> {
        let i = self.count()?;
        self.strings.get(i).copied().ok_or_else(|| "no such string".into())
    }
    fn maybe(&mut self) -> Result<Option<String>, Bad> {
        let i = self.u32()?;
        Ok((i != u32::MAX).then(|| self.strings[i as usize].to_string()))
    }
    fn pairs(&mut self) -> Result<Vec<(&'a str, &'a str)>, Bad> {
        (0..self.count()?).map(|_| Ok((self.string()?, self.string()?))).collect()
    }
    fn node(&mut self, tree: &mut Tree) -> Result<(), Bad> {
        let kind = [Kind::Dom, Kind::Plain, Kind::Inline, Kind::Block, Kind::Script][self.byte()? as usize];
        let (tag, text, attrs) = (self.string()?, self.string()?, self.pairs()?);
        let (mut styles, mut rect, mut shadow, mut seen, mut more) = (vec![], None, false, false, More::default());
        if kind == Kind::Dom {
            styles = self.pairs()?;
            if self.byte()? == 1 {
                let mut one = || Ok::<f64, Bad>(f64::from_le_bytes(self.eight()?));
                rect = Some(Rect { x: one()?, y: one()?, w: one()?, h: one()? });
            }
            (shadow, seen) = (self.byte()? == 1, self.byte()? == 1);
            more.frame_url = self.maybe()?;
            more.backend = Some(i64::from_le_bytes(self.eight()?)).filter(|b| *b != -1);
            more.input = self.maybe()?;
        }
        let kids = (0..self.count()?).map(|_| Ok(Id(self.u32()?))).collect::<Result<Vec<_>, Bad>>()?;
        tree.load(kind, tag, text, &attrs, &styles, &kids, rect, shadow, seen, more);
        Ok(())
    }
    fn many(&mut self) -> Result<Vec<V>, Bad> {
        (0..self.count()?).map(|_| self.value()).collect()
    }
    fn two(&mut self) -> Result<Vec<(V, V)>, Bad> {
        (0..self.count()?).map(|_| Ok((self.value()?, self.value()?))).collect()
    }
    fn value(&mut self) -> Result<V, Bad> {
        Ok(match self.byte()? {
            0 => V::None,
            1 => V::Bool(false),
            2 => V::Bool(true),
            3 => V::Int(i64::from_le_bytes(self.eight()?)),
            4 => V::Long(self.string()?.into()),
            5 => V::Float(f64::from_le_bytes(self.eight()?)),
            6 => V::Str(self.string()?.into()),
            7 => {
                let n = self.count()?;
                V::Bytes(self.take(n)?.to_vec())
            }
            8 => V::List(self.many()?),
            9 => V::Set(self.many()?),
            10 => V::Map(self.two()?),
            11 => V::Node(Id(self.u32()?)),
            12 => {
                let (name, n) = (self.string()?.to_string(), self.count()?);
                V::Rec(name, (0..n).map(|_| Ok((self.string()?.to_string(), self.value()?))).collect::<Result<_, Bad>>()?)
            }
            13 => V::Answers(self.two()?),
            14 => V::Raise(self.string()?.into()),
            other => return Err(format!("no value of kind {other}")),
        })
    }
}
/// The page's nodes, in Python's numbering, and its cases.
pub fn page(data: &[u8]) -> Result<(Tree, Vec<Case>), String> {
    let mut r = Reader { data, at: 0, strings: vec![] };
    if r.take(4)? != b"HRB1" {
        return Err("not a recording".into());
    }
    let (strings, nodes, cases) = (r.count()?, r.count()?, r.count()?);
    let sizes = (0..strings).map(|_| r.count()).collect::<Result<Vec<_>, _>>()?;
    for n in sizes {
        // A lone half of a surrogate pair (Chrome only) has no place in Rust's text: such a page is Python's.
        let text = std::str::from_utf8(r.take(n)?).map_err(|_| "text that is not Unicode")?;
        r.strings.push(text);
    }
    let mut tree = Tree::new();
    for _ in 0..nodes {
        r.node(&mut tree)?;
    }
    let mut out = Vec::with_capacity(cases);
    for _ in 0..cases {
        let given = r.value()?;
        let V::Rec(name, _) = &given else { return Err("a case without a name".into()) };
        out.push(Case { name: name.clone(), answer: r.value()?, given });
    }
    Ok((tree, out))
}
