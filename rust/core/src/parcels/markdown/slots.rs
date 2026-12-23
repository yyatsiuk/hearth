//! `value_slots`: a label printed with no value.

/// `engine.extract.value_slots`
pub mod value_slots {
    use crate::joint::output_sections::fence_after_line;
    use crate::patterns::value_slots::{
        CODE, DATE, LINK, MARKER, UNFILLED, UNFILLED_FIELDS_1, UNFILLED_FIELDS_2, UNFILLED_VALUE_1, UNFILLED_VALUE_2, UNFILLED_VALUE_3,
        UNFILLED_VALUE_4, UNFILLED_VALUE_5, UNFILLED_VALUE_6,
    };
    use crate::py;

    fn unfilled_fields(lines: &[&str]) -> bool {
        let n = lines.len();
        if n >= 2 && UNFILLED_FIELDS_1.whole(lines[n - 1]).is_some() && UNFILLED_FIELDS_2.whole(py::strip_of(lines[n - 2], ":* ")).is_some() {
            return true;
        }
        let [first, start, second, end] = lines else { return false };
        let names = [first, second].map(|x| py::fold(x).trim_matches([':', '*', ' ']).to_string());
        if !(names[0] == "from" && names[1] == "to" || names[0] == "to" && names[1] == "from") {
            return false;
        }
        let values = [*start, *end];
        values.contains(&"Invalid date") && values.iter().all(|v| *v == "Invalid date" || DATE.whole(v).is_some())
    }

    pub fn unfilled_value(markdown: &str) -> bool {
        if !MARKER.is(markdown) {
            return false;
        }
        let mut fence: Option<String> = None;
        let mut columns: Vec<&str> = vec![];
        let mut fields: Vec<&str> = vec![];
        for line in py::lines(markdown) {
            let next = fence_after_line(fence.as_deref(), line);
            let previous = std::mem::replace(&mut fence, next);
            if previous.is_some() || fence.is_some() {
                fields.clear();
                continue;
            }
            let value = py::strip(line);
            if !value.is_empty() {
                if fields.len() == 4 {
                    fields.remove(0);
                }
                fields.push(value);
                if unfilled_fields(&fields) {
                    return true;
                }
            }
            let row = line.starts_with('|');
            if !row {
                columns.clear();
            }
            if row && columns.is_empty() {
                columns = UNFILLED_VALUE_1.split(py::strip_of(line, "|")).into_iter().flatten().collect();
            }
            if !MARKER.is(line) {
                continue;
            }
            // Link targets and code examples can contain placeholders without displaying a value.
            let bare = CODE.put(line, " ");
            let shown = LINK.sub(&bare, |m, out| out.push_str(m.at(1))).replace('*', "");
            if py::strip(&shown) == "undefined" || UNFILLED.is(&shown) {
                return true;
            }
            if row {
                let cells: Vec<&str> = UNFILLED_VALUE_2.split(py::strip_of(&shown, "|")).into_iter().flatten().collect();
                for (header, cell) in columns.iter().zip(&cells) {
                    if UNFILLED_VALUE_3.whole(py::strip(cell)).is_some()
                        && (UNFILLED_VALUE_4.is(header) || UNFILLED_VALUE_5.is(cells[0]) || UNFILLED_VALUE_6.is(cells[0]))
                    {
                        return true;
                    }
                }
            }
        }
        false
    }
}
