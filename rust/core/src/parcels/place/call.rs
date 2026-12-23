//! The bench's way in: a recorded case in, the answer out. Also the recorded values as the types of this parcel.
use super::closures::special_statements;
use super::facts::{PlaceReading, place_reading};
use super::fields::{self, Data};
use super::hours::{Resolve, regular_hours, special_hours, text_opening};
use super::micro::place_item;
use super::*;
use crate::fail::R;
use crate::joint::json::J;
use crate::page::Page;
use crate::py;
use crate::tree::Tree;
use crate::value::V;

pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let text = |key: &str| a.get(key).str();
    let lines = || a.get("lines").list().iter().map(Line::from).collect::<Vec<_>>();
    let page = || Page::from(a.get("snapshot"));
    let item = || json(a.get("item"));
    let data = || recorded_data(a.get("data"));
    Some(match name {
        "place_text.page_lines" => page_lines(t, &page()).map(V::from),
        "place_text.written_hours" => Ok(written_hours(&lines()).into()),
        "place_text.link_phone" => Ok(link_phone(t, &page()).into()),
        "place_text.stated_status" => Ok(stated_status(&lines()).into()),
        "place_text.per_site_ratings" => Ok(per_site_ratings(&lines()).into()),
        "place_closures.special_statements" => Ok(special_statements(&lines()).into()),
        "place_own_words.statements" => Ok(statements(text("text")).into()),
        "place_own_words.widget_places" => widget_places(text("text")).map(V::from),
        "place_own_words.place_runs" => place_runs(text("text")).map(V::from),
        "place_own_words.place_label" => place_label(text("value")).map(V::from),
        "place_own.own_place_page" => own_place_page(text("url")).map(V::from),
        "place_own.withhold_own_place" => {
            let saved = a.get("saved").bool();
            withhold_own_place(t, a.get("root").node(), text("url"), saved).map(V::from)
        }
        "place_own.withhold_text" => withhold_text(text("text")).map(V::from),
        "place_facts.place_reading" => place_reading(t, &page()).map(V::from),
        "place_fields.Data.resolve" => Ok(value(&recorded_data(a.get("self")).resolve(Some(&json(a.get("value")))))),
        "place_fields.real_name" => Ok(fields::real_name(&item()).into()),
        "place_fields.kind" => Ok(fields::kind(&item()).into()),
        "place_fields.address" => fields::address(&item(), &data()).map(V::from),
        "place_fields.phone" => Ok(fields::phone(&item(), &data()).into()),
        "place_fields.rating" => Ok(fields::rating(&item(), &data(), a.get("per_site_text").bool()).into()),
        "place_fields.ratings_by_source" => Ok(fields::ratings_by_source(&item(), &data()).into()),
        "place_fields.geo" => Ok(fields::geo(&item(), &data()).into()),
        "place_hours.regular_hours" => regular_hours(&item(), &handed(a.get("resolve")) as &Resolve).map(V::from),
        "place_hours.special_hours" => special_hours(&item(), &handed(a.get("resolve")) as &Resolve).map(V::from),
        "place_hours_text.text_opening" => Ok(text_opening(text("text")).into()),
        "place_micro.place_item" => place_item(t, a.get("scope").node()).map(|j| value(&j)),
        _ => return None,
    })
}

/// A recorded value of structured data.
fn json(v: &V) -> J {
    match v {
        V::Bool(b) => J::Bool(*b),
        V::Int(n) => J::Int(*n),
        V::Long(n) => J::Long(n.clone()),
        V::Float(x) => J::Float(*x),
        V::Str(s) => J::Str(s.clone()),
        V::List(l) => J::List(l.iter().map(json).collect()),
        V::Map(m) => J::Map(m.iter().map(|(k, v)| (k.str().to_string(), json(v))).collect()),
        _ => J::Null,
    }
}
fn value(j: &J) -> V {
    match j {
        J::Null => V::None,
        J::Bool(b) => V::Bool(*b),
        J::Int(n) => V::Int(*n),
        J::Long(n) => V::Long(n.clone()),
        J::Float(x) => V::Float(*x),
        J::Str(s) => V::Str(s.clone()),
        J::List(l) => V::List(l.iter().map(value).collect()),
        J::Map(m) => V::Map(m.iter().map(|(k, v)| (k.as_str().into(), value(v))).collect()),
    }
}
/// `resolve` as it was recorded: what it answered to what, or only its name ("Data.resolve", whose graph the case
/// does not hold). A bare name is answered as a page with no references by `@id` answers: a map is itself.
fn handed(v: &V) -> impl Fn(Option<&J>) -> R<J> {
    let held: Option<Vec<(J, J)>> = match v {
        V::Answers(held) => Some(held.iter().map(|(given, answer)| (json(&given.list()[0]), json(answer))).collect()),
        _ => None,
    };
    move |given| {
        let given = given.cloned().unwrap_or(J::Null);
        Ok(match &held {
            Some(held) => held.iter().find(|h| h.0 == given).expect("Python never asked this of the handed-in function").1.clone(),
            None if given.is_map() => given,
            None => J::Map(vec![]),
        })
    }
}
fn recorded_data(v: &V) -> Data {
    let V::Map(graph) = v.get("graph") else { panic!("not a map") };
    Data {
        places: v.get("places").list().iter().map(|p| (p.list()[0].str().to_string(), json(&p.list()[1]))).collect(),
        graph: graph.iter().map(|(k, v)| (k.str().to_string(), json(v))).collect(),
        editorial: v.get("editorial").bool(),
    }
}

impl From<&V> for Line {
    fn from(v: &V) -> Line {
        Line { text: v.get("text").str().into(), heading: v.get("heading").bool(), section: v.get("section").str().into() }
    }
}
impl From<Line> for V {
    fn from(l: Line) -> V {
        V::rec("Line", vec![("text", l.text.into()), ("heading", l.heading.into()), ("section", l.section.into())])
    }
}
impl From<Span> for V {
    fn from(s: Span) -> V {
        let kind = V::rec("Kind", vec![("name", py::upper(&s.kind).into())]);
        V::rec("Span", vec![("start", s.start.into()), ("end", s.end.into()), ("kind", kind)])
    }
}
impl From<PlaceReading> for V {
    fn from(r: PlaceReading) -> V {
        V::rec("PlaceReading", vec![("prefix", r.prefix.into()), ("source", r.source.into())])
    }
}
