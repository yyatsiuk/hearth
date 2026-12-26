//! Parcel `visible`: what is shown: hidden parts, controls, drawn tables.
//!
//! One module for each Python module, its functions in Python's order and under Python's names.
use crate::fail::R;
use crate::tree::{Id, Tree};
use crate::value::V;
use std::collections::HashMap;

pub mod button_dates;
pub mod content_buttons;
pub mod distiller;
pub mod drawn_math;
pub mod drawn_tables;
pub mod odometer;
pub mod place_open_times;
pub mod place_schedule_rows;
pub mod result_cards;
pub mod widget_chrome;

/// The bench's way in: `None` for a function that is not here yet.
pub fn call(t: &mut Tree, name: &str, a: &V) -> Option<R<V>> {
    let n = |k: &str| a.get(k).node();
    let s = |k: &str| a.get(k).str();
    let b = |k: &str| a.get(k).bool();
    Some(match name {
        "button_dates.is_picker" => Ok(button_dates::is_picker(t, n("node")).into()),
        "button_dates.dated_button" => Ok(button_dates::dated_button(t, n("node"), b("blocked")).into()),
        "content_buttons.content_button" => Ok(content_buttons::content_button(t, n("node"), b("blocked")).into()),
        "distiller.visible_tree" => {
            let held = a.get("ctx");
            let panels = match held.get("panels") {
                V::None => None,
                p => Some(crate::joint::collapsed_panels::Panels::from(p)),
            };
            let ctx = distiller::Context::from_value(held, panels.as_ref());
            distiller::visible_tree(t, n("node"), ctx).map(|(node, removed)| (node, removed).into())
        }
        "drawn_tables.filtered_checkbox_row" => Ok(drawn_tables::filtered_checkbox_row(t, n("node")).into()),
        "drawn_tables.cell_button" => Ok(drawn_tables::cell_button(t, n("node")).into()),
        "drawn_tables.normalize_grid" => Ok(drawn_tables::normalize_grid(t, n("grid")).into()),
        "drawn_tables.empty_table" => empty_table(t, n("table")).map(V::from),
        "drawn_tables.normalize_div_table" => Ok(drawn_tables::normalize_div_table(t, n("node")).into()),
        "drawn_tables.citation_summary" => Ok(drawn_tables::citation_summary(t, n("root")).into()),
        "odometer.reel_value" => Ok(odometer::reel_value(t, n("node")).into()),
        "place_open_times.open_time_groups" => {
            let groups = place_open_times::open_time_groups(t, n("node"), b("in_link"));
            Ok(V::Map(groups.into_iter().map(|(k, v)| (k.into(), v.into())).collect()))
        }
        "place_open_times.time_items" => {
            let times: Vec<String> = a.get("times").strs().into_iter().map(String::from).collect();
            Ok(place_open_times::time_items(t, &times, n("source")).into())
        }
        "place_open_times.as_lists" => {
            let children = a.get("children").nodes();
            Ok(place_open_times::as_lists(t, n("node"), children).into())
        }
        "place_schedule_rows.weekday_rows" => Ok(place_schedule_rows::weekday_rows(t, n("node")).into()),
        "result_cards.display_value" => result_cards::display_value(t, n("node"), s("schedule"), b("in_link")).map(V::from),
        "result_cards.schedule_label" => Ok(result_cards::schedule_label(t, n("node"), b("in_link")).into()),
        "result_cards.bind_result_cards" => result_cards::bind_result_cards(t, n("root"), s("base"), b("images")).map(V::from),
        "widget_chrome.orphan_control_label" => Ok(widget_chrome::orphan_control_label(t, n("parent")).into()),
        "widget_chrome.trailing_policy_row" => {
            let V::Map(held) = a.get("ends") else { panic!("ends") };
            // A position in document order travels in an `Id`, as the stub's signature asks.
            let ends = held.iter().filter_map(|(k, v)| Some((k.opt_node()?, Id(v.int() as u32)))).collect();
            trailing_policy_row(t, &a.get("nodes").nodes(), &ends, s("base")).map(V::from)
        }
        _ => return None,
    })
}

/// `drawn_tables.empty_table`
pub fn empty_table(t: &Tree, table: Id) -> R<bool> {
    Ok(drawn_tables::empty_table(t, table))
}
/// `widget_chrome.trailing_policy_row`. `ends` maps a node to the position where its subtree ends, held in an `Id`.
pub fn trailing_policy_row(t: &Tree, nodes: &[Id], ends: &HashMap<Id, Id>, base: &str) -> R<Option<Id>> {
    widget_chrome::trailing_policy_row(t, nodes, ends, base)
}
