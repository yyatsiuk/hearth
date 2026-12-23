//! Parcel `markdown`: content nodes to Markdown. One file for each group of Python modules.
pub(super) mod emitter;
mod entries;
mod images;
mod slots;
mod tables;

pub use emitter::{Emitter, fence, tidy, without_templates};
pub use entries::{definition_headings, list_entries, list_numbers, reference_names, table_entries};
pub use images::{image_alts, twin_links};
pub use slots::value_slots;
pub use tables::{columns, markdown_tables};

use crate::fail::{Fail, R};
use crate::page::Options;
use crate::tree::{Id, Tree};
use crate::url::Cleaner;
use crate::value::V;
use std::collections::{HashMap, HashSet};

fn set(held: HashSet<Id>) -> V {
    V::Set(held.into_iter().map(V::from).collect())
}

fn ids(v: &V) -> HashSet<Id> {
    match v {
        V::Set(held) => held.iter().filter_map(V::opt_node).collect(),
        other => panic!("not a set: {other:?}"),
    }
}

fn nodes(v: &V) -> Vec<Id> {
    v.list().iter().map(V::node).collect()
}

/// A recorded `_Emitter`; its cleaner is `clean_url` with a memory of its own.
fn emitter(v: &V) -> Emitter {
    let V::Map(held) = v.get("definitions") else { panic!("not a map") };
    let definitions: HashMap<Id, (i64, Vec<Id>)> =
        held.iter().filter_map(|(k, v)| Some((k.opt_node()?, (v.list()[0].int(), nodes(&v.list()[1]))))).collect();
    Emitter {
        base: v.get("base").str().to_string(),
        options: Options::from(v.get("options")),
        diagrams: v.get("diagrams").pairs().into_iter().map(|(k, v)| (k.to_string(), v.to_string())).collect(),
        clean: Cleaner::default(),
        definitions,
        linked: ids(v.get("linked")),
        linked_figures: ids(v.get("linked_figures")),
        repeated: ids(v.get("repeated")),
        named: ids(v.get("named")),
        long: ids(v.get("long")),
    }
}

/// The grid of a recorded `project`. A recording keeps no identity: equal records that touch are taken for one cell.
fn project(v: &V) -> columns::Projection {
    let records: Vec<Vec<Option<(String, usize, usize, bool)>>> = v
        .list()
        .iter()
        .map(|row| {
            row.list()
                .iter()
                .map(|c| {
                    (!c.is_none()).then(|| {
                        (c.get("text").str().to_string(), c.get("top").int() as usize, c.get("bottom").int() as usize, c.get("heading").bool())
                    })
                })
                .collect()
        })
        .collect();
    if let Some(made) = identified(v) {
        return made;
    }
    let mut cells = vec![];
    let mut grid: Vec<Vec<Option<usize>>> = records.iter().map(|r| vec![None; r.len()]).collect();
    for y in 0..records.len() {
        for x in 0..records[y].len() {
            let Some(record) = &records[y][x] else { continue };
            if grid[y][x].is_some() {
                continue;
            }
            cells.push(columns::Cell { text: record.0.clone(), top: record.1, bottom: record.2, heading: record.3 });
            let id = cells.len() - 1;
            let mut pending = vec![(y, x)];
            while let Some((y, x)) = pending.pop() {
                if grid.get(y).and_then(|r| r.get(x)) != Some(&None) || records[y][x].as_ref() != Some(record) {
                    continue;
                }
                grid[y][x] = Some(id);
                pending.extend([(y + 1, x), (y, x + 1)]);
                pending.extend(y.checked_sub(1).map(|y| (y, x)));
                pending.extend(x.checked_sub(1).map(|x| (y, x)));
            }
        }
    }
    columns::project(cells, &grid)
}

/// `project` on a recording that does number its cells (`id`), which today's recorder does not.
fn identified(v: &V) -> Option<columns::Projection> {
    let (mut cells, mut places): (Vec<columns::Cell>, HashMap<i64, usize>) = (vec![], HashMap::new());
    let mut grid = vec![];
    for row in v.list() {
        let mut held = vec![];
        for c in row.list() {
            let V::Rec(_, fields) = c else {
                held.push(None);
                continue;
            };
            let id = fields.iter().find(|f| f.0 == "id")?.1.int();
            held.push(Some(*places.entry(id).or_insert_with(|| {
                let (top, bottom) = (c.get("top").int() as usize, c.get("bottom").int() as usize);
                cells.push(columns::Cell { text: c.get("text").str().to_string(), top, bottom, heading: c.get("heading").bool() });
                cells.len() - 1
            })));
        }
        grid.push(held);
    }
    Some(columns::project(cells, &grid))
}

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let n = |k: &str| a.get(k).node();
    let s = |k: &str| a.get(k).str();
    let b = |k: &str| a.get(k).bool();
    fn ok<T: Into<V>>(v: T) -> Option<R<V>> {
        Some(Ok(v.into()))
    }
    match name {
        "definition_headings.definition_headings" => Some(definition_headings::definition_headings(t, n("root")).map(|held| {
            V::Map(held.into_iter().map(|(k, (level, terms))| (V::Node(k), V::List(vec![level.into(), terms.into()]))).collect())
        })),
        "image_alts.image_links" => {
            let (linked, figures) = image_alts::image_links(t, n("root"));
            ok(V::List(vec![set(linked), set(figures)]))
        }
        "image_alts.long_descriptions" => ok(set(image_alts::long_descriptions(t, n("root")))),
        "image_alts.named_pictures" => ok(set(image_alts::named_pictures(t, n("root")))),
        "image_alts.numbered_photos" => Some(image_alts::numbered_photos(t, n("root")).map(set)),
        "image_alts.repeated_descriptions" => Some(image_alts::repeated_descriptions(t, n("root")).map(set)),
        "twin_links.twin_links" => {
            // A recording names the reply's own cleaner instead of its answers: that one is `clean_url`.
            let answers = a.get("clean");
            let mut clean = |href: &str, base: &str| match answers {
                V::Answers(_) => Ok(answers.answer(&[href.into(), base.into()]).opt_str().map(str::to_string)),
                _ => crate::url::clean_url(href, base),
            };
            Some(twin_links::twin_links(t, n("root"), s("base"), &mut clean).map(set))
        }
        "list_entries.is_blank" => ok(list_entries::is_blank(t, n("node"))),
        "list_entries.list_entries" => ok(list_entries::list_entries(t, n("node"))),
        "list_entries.spread" => {
            let V::Set(items) = a.get("items") else { panic!("items") };
            let items: Vec<u16> = items.iter().map(|x| t.tag_of(x.str())).collect();
            ok(list_entries::spread(t, n("node"), &items))
        }
        "list_numbers.is_markdown_numbering" => {
            let numbers: Vec<i64> = a.get("numbers").list().iter().map(V::int).collect();
            ok(list_numbers::is_markdown_numbering(&numbers, s("kind")))
        }
        "list_numbers.label" => ok(list_numbers::label(a.get("number").int(), s("kind"))),
        "list_numbers.ordinals" => ok(list_numbers::ordinals(t, n("node"), &nodes(a.get("items")))),
        "markdown.Emitter._code" => Some(emitter(a.get("self")).code(t, n("node")).map(V::from)),
        "markdown.Emitter._heading_text" => Some(emitter(a.get("self")).heading_text(t, n("node"), b("definition")).map(V::from)),
        "markdown.Emitter._image" => Some(emitter(a.get("self")).image(t, n("node")).map(V::from)),
        "markdown.Emitter._link" => Some(emitter(a.get("self")).link(t, n("node"), s("text"), b("heading")).map(V::from)),
        "markdown.Emitter._list" => Some(emitter(a.get("self")).list(t, n("node")).map(V::from)),
        "markdown.Emitter._picture" => Some(emitter(a.get("self")).picture(t, n("node"), a.get("url").opt_str()).map(V::from)),
        "markdown.Emitter._special" => Some(emitter(a.get("self")).special(t, n("node")).map(V::from)),
        "markdown.Emitter._table" => Some(emitter(a.get("self")).table(t, n("node")).map(V::from)),
        "markdown.Emitter._transparent" => Some(emitter(a.get("self")).transparent(t, n("node")).map(V::from)),
        "markdown.Emitter.children" => Some(emitter(a.get("self")).children(t, n("node"), b("heading")).map(V::from)),
        "markdown.Emitter.render" => Some(emitter(a.get("self")).render(t, n("node"), b("heading")).map(V::from)),
        "markdown.tidy" => ok(tidy(s("text"))),
        "markdown.without_templates" => ok(without_templates(s("text"))),
        "markdown_tables.table" => {
            let answers = a.get("render");
            if !matches!(answers, V::Answers(_)) {
                // The emitter's own method: the recording holds neither its answers nor the emitter.
                return Some(Err(Fail::Python("bench: the renderer handed in was not recorded")));
            }
            let mut render = |_: &mut Tree, n: Id| Ok(answers.answer(&[V::Node(n)]).str().to_string());
            Some(markdown_tables::table(t, n("node"), &mut render).map(V::from))
        }
        "table_columns.project" => {
            let made = project(a.get("grid"));
            ok(V::rec("Projection", vec![("once", made.once.into()), ("headings", made.headings.into()), ("body", made.body.into())]))
        }
        "table_entries.settled_table" => ok(table_entries::settled_table(t, n("node"))),
        "text_reference_names.declared_name" => ok(reference_names::declared_name(s("text"), b("code"))),
        "value_slots.unfilled_value" => ok(value_slots::unfilled_value(s("markdown"))),
        _ => None,
    }
}
