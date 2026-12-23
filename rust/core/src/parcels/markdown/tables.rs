//! `table.columns` and `markdown_tables`: a source table as a GFM table.

/// `engine.table.columns`
pub mod columns {
    use crate::patterns::table_columns::AMOUNT;
    use crate::py;
    use std::collections::{HashMap, HashSet};

    /// `Cell`. Python tells two cells apart by identity; here that is the place in `project`'s list of cells.
    #[derive(Clone, Debug)]
    pub struct Cell {
        pub text: String,
        pub top: usize,
        pub bottom: usize,
        pub heading: bool,
    }
    type Column = Vec<Option<usize>>;

    pub struct Projection {
        pub once: Vec<Vec<String>>,
        pub headings: Vec<Vec<String>>,
        pub body: Vec<Vec<String>>,
    }

    fn occupied(columns: Vec<Column>) -> Vec<Column> {
        let mut kept: Vec<(Column, HashSet<usize>)> = vec![];
        for column in columns {
            let cells: HashSet<usize> = column.iter().flatten().copied().collect();
            if cells.is_empty() {
                continue;
            }
            while kept.last().is_some_and(|k| k.1.is_subset(&cells)) {
                kept.pop();
            }
            if kept.last().is_none_or(|k| !cells.is_subset(&k.1)) {
                kept.push((column, cells));
            }
        }
        kept.into_iter().map(|k| k.0).collect()
    }

    /// Currency symbols (`category == "Sc"`, from Python's table) and the percent signs.
    fn unit(text: &str) -> bool {
        let mut chars = text.chars();
        let (Some(c), None) = (chars.next(), chars.next()) else { return false };
        matches!(c as u32,
            0x24 | 0xa2..=0xa5 | 0x58f | 0x60b | 0x7fe..=0x7ff | 0x9f2..=0x9f3 | 0x9fb | 0xaf1 | 0xbf9 | 0xe3f | 0x17db
            | 0x20a0..=0x20c0 | 0xa838 | 0xfdfc | 0xfe69 | 0xff04 | 0xffe0..=0xffe1 | 0xffe5..=0xffe6 | 0x11fdd..=0x11fe0
            | 0x1e2ff | 0x1ecb0) || "%\u{66a}\u{ff05}".contains(c)
    }

    /// The pairs of the dict, in the order Python holds them.
    fn pairs(cells: &[Cell], units: &Column, amounts: &Column) -> Vec<(usize, usize)> {
        let mut out: Vec<(usize, usize)> = vec![];
        for (&u, &a) in units.iter().zip(amounts) {
            let Some(u) = u else { continue };
            if Some(u) == a {
                continue;
            }
            let held = &cells[u];
            let ok = !held.heading
                && unit(&held.text)
                && a.is_some_and(|a| {
                    let amount = &cells[a];
                    !amount.heading && (held.top, held.bottom) == (amount.top, amount.bottom) && AMOUNT.whole(py::strip_of(&amount.text, "*")).is_some()
                });
            let Some(a) = a.filter(|_| ok) else { return vec![] };
            match out.iter_mut().find(|p| p.0 == u) {
                Some(p) => p.1 = a,
                None => out.push((u, a)),
            }
        }
        out
    }

    fn join_units(cells: &mut Vec<Cell>, columns: Vec<Column>) -> Vec<Column> {
        let mut replacements: HashMap<usize, usize> = HashMap::new();
        for (x, column) in columns.iter().enumerate() {
            if !column.iter().flatten().any(|&c| unit(&cells[c].text)) {
                continue;
            }
            let mut neighbors = vec![];
            for i in [x.checked_sub(1), Some(x + 1)].into_iter().flatten() {
                if i >= columns.len() {
                    continue;
                }
                let found = pairs(cells, column, &columns[i]);
                if !found.is_empty() && !found.iter().any(|p| replacements.contains_key(&p.1)) {
                    neighbors.push((i, found));
                }
            }
            if neighbors.len() != 1 {
                continue;
            }
            let (index, found) = &neighbors[0];
            if found.iter().any(|p| replacements.contains_key(&p.0) || replacements.contains_key(&p.1)) {
                continue;
            }
            for &(u, a) in found {
                let (held, amount) = (&cells[u], &cells[a]);
                let text = if x < *index { held.text.clone() + &amount.text } else { amount.text.clone() + &held.text };
                let joined = Cell { text, top: held.top, bottom: held.bottom, heading: false };
                cells.push(joined);
                replacements.insert(u, cells.len() - 1);
                replacements.insert(a, cells.len() - 1);
            }
        }
        if replacements.is_empty() {
            return columns;
        }
        occupied(columns.into_iter().map(|c| c.into_iter().map(|c| c.map(|c| *replacements.get(&c).unwrap_or(&c))).collect()).collect())
    }

    fn figure(text: &str) -> bool {
        let core: String = text.chars().filter(|&c| !(unit(c.encode_utf8(&mut [0; 4])) || c == '*' || c == ' ')).collect();
        !core.is_empty() && AMOUNT.whole(&core).is_some()
    }

    /// `grid` holds places in `cells`.
    pub fn project(mut cells: Vec<Cell>, grid: &[Vec<Option<usize>>]) -> Projection {
        let width = grid.first().map_or(0, Vec::len);
        let turned: Vec<Column> = (0..width).map(|x| grid.iter().map(|row| row.get(x).copied().flatten()).collect()).collect();
        let held = occupied(turned);
        let columns = join_units(&mut cells, held);
        let mut out = Projection { once: vec![], headings: vec![], body: vec![] };
        let height = columns.first().map_or(0, Vec::len);
        for y in 0..height {
            let row: Vec<Option<usize>> = columns.iter().map(|c| c[y]).collect();
            let n = row.len();
            let (mut first, mut every, mut repeated) = (vec![String::new(); n], vec![String::new(); n], vec![String::new(); n]);
            let mut start = 0;
            for run in row.chunk_by(|a, b| a == b) {
                let stop = start + run.len();
                if let Some(c) = run[0] {
                    let cell = &cells[c];
                    let partial = stop > start + 1 && stop - start < n;
                    let scope = if partial { format!(" (columns {}-{stop})", start + 1) } else { String::new() };
                    every[start..stop].fill(cell.text.clone());
                    if cell.top == y {
                        first[start] = cell.text.clone() + &scope;
                    }
                    if cell.top == y || !figure(&cell.text) {
                        repeated[start] = cell.text.clone() + &scope;
                    }
                }
                start = stop;
            }
            out.once.push(first);
            out.headings.push(every);
            out.body.push(repeated);
        }
        out
    }
}

/// `engine.extract.markdown_tables`
pub mod markdown_tables {
    use super::columns::{Cell, project};
    use crate::data::markdown_tables::{MAX_EXPANDED_CHARS, MAX_GRID_CELLS, MAX_HEADER_ROWS, RULES};
    use crate::fail::{Fail, R};
    use crate::names::t;
    use crate::parcels::tex::Render;
    use crate::patterns::markdown_tables::{CELL_TEXT_1, COUNT_REPEATED_DESCRIPTIONS_1, YEAR};
    use crate::py;
    use crate::tree::{Id, Tree};
    use std::collections::{HashMap, HashSet};

    fn is_cell(tree: &Tree, n: Id) -> bool {
        matches!(tree.tag(n), t::TH | t::TD)
    }
    fn cells_of(tree: &Tree, row: Id) -> Vec<Id> {
        tree.kids(row).iter().copied().filter(|&c| is_cell(tree, c)).collect()
    }

    fn rows(tree: &Tree, n: Id) -> Vec<Id> {
        if tree.tag(n) == t::TR {
            return vec![n];
        }
        let mut out = vec![];
        for &c in tree.kids(n) {
            if tree.tag(c) != t::TABLE {
                out.extend(rows(tree, c));
            }
        }
        out
    }

    type Emitted = Vec<Vec<(String, String, String)>>;

    fn section_cells(tree: &mut Tree, section: Id, render: &mut Render) -> R<Emitted> {
        let mut out = vec![];
        for row in rows(tree, section) {
            let mut held = vec![];
            for c in cells_of(tree, row) {
                let text = py::strip(&render(tree, c)?).to_string();
                let span = |name: &str| tree.attr(c, name).unwrap_or("1").to_string();
                held.push((text, span("colspan"), span("rowspan")));
            }
            out.push(held);
        }
        Ok(out)
    }

    fn header_section(tree: &Tree, table: Id) -> Option<Id> {
        let child = |n: Id, tags: &[u16]| tree.kids(n).iter().copied().find(|&c| tags.contains(&tree.tag(c)));
        if let Some(header) = child(table, &[t::THEAD]) {
            return Some(header);
        }
        let mut first = child(table, &[t::TR, t::TBODY]);
        if let Some(body) = first.filter(|&f| tree.tag(f) == t::TBODY) {
            first = child(body, &[t::TR]);
        }
        let first = first?;
        let cells = cells_of(tree, first);
        let heading = |&c: &Id| tree.tag(c) == t::TH && !matches!(tree.attr(c, "scope"), Some("row" | "rowgroup"));
        (!cells.is_empty() && cells.iter().all(heading)).then_some(first)
    }

    fn has_table_below(tree: &Tree, n: Id) -> bool {
        tree.walk(n).skip(1).any(|c| tree.tag(c) == t::TABLE)
    }

    fn row_groups(tree: &mut Tree, node: Id, render: &mut Render) -> R<Vec<Vec<Id>>> {
        let mut groups = vec![];
        let mut implicit = vec![];
        for child in tree.kids(node).to_vec() {
            let tag = tree.tag(child);
            if matches!(tag, t::THEAD | t::TBODY | t::TFOOT) {
                groups.push(std::mem::take(&mut implicit));
                if tag == t::TFOOT
                    && let Some(header) = header_section(tree, node)
                    && !has_table_below(tree, header)
                    && !has_table_below(tree, child)
                    && section_cells(tree, child, render)? == section_cells(tree, header, render)?
                {
                    continue;
                }
                groups.push(rows(tree, child));
            } else if tag != t::TABLE {
                implicit.extend(rows(tree, child));
            }
        }
        groups.push(implicit);
        Ok(groups)
    }

    /// `int(value)`: None where Python raises ValueError.
    fn int(value: &str) -> R<Option<i64>> {
        let text = py::strip(value);
        let (sign, digits) = match text.as_bytes().first() {
            Some(b'-') => (-1, &text[1..]),
            Some(b'+') => (1, &text[1..]),
            _ => (1, text),
        };
        let parts: Vec<&str> = digits.split('_').collect();
        if parts.iter().any(|p| p.is_empty() || !p.chars().all(py::decimal)) {
            return Ok(None);
        }
        match py::int(&parts.concat()) {
            Some(n) => Ok(Some(sign * n)),
            None => Err(Fail::Python("a table span longer than 64 bits")),
        }
    }

    fn span(value: &str, maximum: i64, zero: i64) -> R<i64> {
        Ok(match int(value)? {
            Some(0) => zero,
            Some(n) => n.min(maximum).max(1),
            None => 1,
        })
    }

    fn layout(tree: &Tree, node: Id, rows: &[Id]) -> bool {
        if matches!(tree.attr(node, "role"), Some("presentation" | "none")) {
            return true;
        }
        if tree.walk(node).skip(1).any(|n| matches!(tree.tag(n), t::TH | t::CAPTION)) {
            return false;
        }
        has_table_below(tree, node) || rows.iter().all(|&row| tree.kids(row).iter().filter(|&&c| tree.tag(c) == t::TD).count() <= 1)
    }

    fn text_rows(tree: &mut Tree, rows: &[Id], render: &mut Render) -> R<String> {
        let mut out = vec![];
        for &row in rows {
            let mut held = vec![];
            for c in cells_of(tree, row) {
                held.push(py::strip(&render(tree, c)?).to_string());
            }
            out.push(held.join(" "));
        }
        Ok(out.join("\n\n"))
    }

    fn cell_text(tree: &mut Tree, cell: Id, render: &mut Render) -> R<String> {
        let made = render(tree, cell)?;
        let escaped = CELL_TEXT_1.sub(py::strip(&made), |_, out| out.push_str("\\|"));
        Ok(escaped.replace('\n', "<br>"))
    }

    fn source_table(tree: &mut Tree, rows: &[Id], render: &mut Render) -> R<String> {
        let width = cells_of(tree, rows[0]).len() as i64;
        if width == 0 {
            return Ok(String::new());
        }
        let mut lines = vec![];
        for &row in rows {
            let cells = cells_of(tree, row);
            let note = cells.len() == 1 && span(tree.attr(cells[0], "colspan").unwrap_or("1"), 1000, 1)? >= width;
            let spanned = |name: &str| cells.iter().any(|&c| tree.attr(c, name).unwrap_or("1") != "1");
            if spanned("rowspan") || (!note && (cells.len() as i64 != width || spanned("colspan"))) {
                return Ok(String::new());
            }
            let mut held = vec![];
            for c in cells {
                held.push(cell_text(tree, c, render)?);
            }
            lines.push(format!("| {} |", held.join(" | ")));
        }
        lines.insert(1, format!("| {} |", vec!["---"; width as usize].join(" | ")));
        Ok(lines.join("\n"))
    }

    type Grid = (Vec<Cell>, Vec<Vec<Option<usize>>>);

    fn grid(tree: &mut Tree, rows: &[Id], remaining: &[i64], render: &mut Render) -> R<Option<Grid>> {
        let mut cells = vec![];
        let mut held: HashMap<(usize, usize), Option<usize>> = HashMap::new();
        let (mut width, mut expanded) = (0usize, 0i64);
        for (y, &row) in rows.iter().enumerate() {
            let mut x = 0usize;
            for c in cells_of(tree, row) {
                while held.contains_key(&(y, x)) {
                    x += 1;
                }
                let value = cell_text(tree, c, render)?;
                let cols = span(tree.attr(c, "colspan").unwrap_or("1"), 1000, 1)?;
                let row_span = span(tree.attr(c, "rowspan").unwrap_or("1"), remaining[y], remaining[y])?;
                width = width.max(x + cols as usize);
                expanded = expanded.saturating_add((py::chars(&value) as i64).saturating_mul(cols * row_span));
                if (width * rows.len()) as i64 > MAX_GRID_CELLS || expanded > MAX_EXPANDED_CHARS {
                    return Ok(None);
                }
                let heading = tree.tag(c) == t::TH || matches!(tree.attr(c, "role"), Some("rowheader" | "columnheader"));
                let entry = (!value.is_empty()).then(|| {
                    cells.push(Cell { text: value, top: y, bottom: y + row_span as usize, heading });
                    cells.len() - 1
                });
                for dy in 0..row_span as usize {
                    for dx in 0..cols as usize {
                        // Malformed overlapping spans have no unambiguous column.
                        if held.insert((y + dy, x + dx), entry).is_some() {
                            return Ok(None);
                        }
                    }
                }
                x += cols as usize;
            }
        }
        let out = (0..rows.len()).map(|y| (0..width).map(|x| held.get(&(y, x)).copied().flatten()).collect()).collect();
        Ok(Some((cells, out)))
    }

    const MEASURED: [&str; 2] = ["rendered-width", "rendered-height"];

    fn same_attrs(tree: &Tree, a: Id, b: Id) -> bool {
        let held = |n: Id| {
            let mut out: Vec<(&str, &str)> = tree.attrs(n).filter(|x| !MEASURED.contains(&x.0)).collect();
            out.sort_unstable();
            out
        };
        held(a) == held(b)
    }
    fn same_markup(tree: &Tree, a: Id, b: Id) -> bool {
        tree.kind(a) == tree.kind(b)
            && tree.tag(a) == tree.tag(b)
            && tree.text(a) == tree.text(b)
            && same_attrs(tree, a, b)
            && tree.kids(a).len() == tree.kids(b).len()
            && tree.kids(a).iter().zip(tree.kids(b)).all(|(&x, &y)| same_markup(tree, x, y))
    }

    /// What `description(y)` answers when it is not `y`: the label, the value's text, the cell and the row.
    fn description(tree: &Tree, rows: &[Id], cells: &[Cell], grid: &[Vec<Option<usize>>], y: usize) -> Option<(usize, usize, Id, Id)> {
        let (Some(label), Some(value)) = (grid[y][0], grid[y][1]) else { return None };
        let (l, v) = (&cells[label], &cells[value]);
        if l.bottom - l.top < 2 || !l.text.chars().any(py::alpha) || v.heading || (v.top, v.bottom) != (y, y + 1) {
            return None;
        }
        let cell = tree.kids(rows[y]).iter().rev().copied().find(|&c| is_cell(tree, c))?;
        let text = tree.text_content(cell);
        if py::units(&text) < 12 || !COUNT_REPEATED_DESCRIPTIONS_1.is(&text) {
            return None;
        }
        Some((label, value, cell, rows[y]))
    }

    fn count_repeated_descriptions(tree: &Tree, rows: &[Id], cells: &mut Vec<Cell>, grid: &mut [Vec<Option<usize>>]) {
        if grid.is_empty() || grid[0].len() != 2 {
            return;
        }
        let keys: Vec<_> = (0..rows.len()).map(|y| description(tree, rows, cells, grid, y)).collect();
        let mut first = 0;
        while first < rows.len() {
            let mut next = first + 1;
            if let Some(a) = keys[first] {
                while next < rows.len()
                    && keys[next].is_some_and(|b| a.0 == b.0 && cells[a.1].text == cells[b.1].text && same_markup(tree, a.2, b.2) && same_attrs(tree, a.3, b.3))
                {
                    next += 1;
                }
                if next - first > 1 {
                    let mut counted = cells[a.1].clone();
                    counted.text += &format!(" (Repeated in {} source rows.)", next - first);
                    cells.push(counted);
                    grid[first] = vec![Some(a.0), Some(cells.len() - 1)];
                    for row in &mut grid[first + 1..next] {
                        *row = vec![None, None];
                    }
                }
            }
            first = next;
        }
    }

    pub fn table(tree: &mut Tree, node: Id, render: &mut Render) -> R<String> {
        let groups = row_groups(tree, node, render)?;
        let rows: Vec<Id> = groups.concat();
        if rows.is_empty() {
            return Ok(String::new());
        }
        if layout(tree, node, &rows) {
            let mut out = vec![];
            for &row in &rows {
                for c in tree.kids(row).to_vec() {
                    let made = render(tree, c)?;
                    let text = py::strip(&made);
                    if !text.is_empty() {
                        out.push(text.to_string());
                    }
                }
            }
            return Ok(out.join("\n\n"));
        }
        let remaining: Vec<i64> = groups.iter().flat_map(|g| (1..=g.len() as i64).rev()).collect();
        let Some((mut cells, mut held)) = grid(tree, &rows, &remaining, render)? else {
            let made = source_table(tree, &rows, render)?;
            return if made.is_empty() { text_rows(tree, &rows, render) } else { Ok(made) };
        };
        count_repeated_descriptions(tree, &rows, &mut cells, &mut held);
        let view = project(cells, &held);
        if view.once.is_empty() {
            return Ok(String::new());
        }
        let mut depth = header_depth(tree, node, &rows, &view.once);
        let mut top = 0;
        if depth == 1 {
            (top, depth) = stub_header(&view.once);
        }
        let width = view.once[0].len();
        let from = top.min(view.headings.len());
        let head = &view.headings[from..(top + depth).min(view.headings.len())];
        let header: Vec<String> = if head.is_empty() { vec![] } else { (0..width).map(|x| joined(head.iter().map(|r| r[x].as_str()))).collect() };
        let body = view.body.iter().skip(top + depth).filter(|row| row.iter().any(|v| !v.is_empty()));
        let line = |l: &[String]| format!("| {} |", l.join(" | "));
        let mut lines = vec![line(&header), line(&vec!["---".to_string(); width])];
        lines.extend(body.map(|r| line(r)));
        Ok(lines.join("\n"))
    }

    fn ruled(tree: &Tree, row: Id) -> bool {
        let cells = cells_of(tree, row);
        !cells.is_empty() && cells.iter().all(|&c| py::split(tree.at(c, "class")).any(|x| RULES.contains(&x)))
    }

    fn number(value: &str) -> bool {
        value.trim_start_matches(['*', '_', '$', '+', '-', '\\', '(', '.', ' ']).chars().next().is_some_and(py::digit)
    }

    fn header_depth(tree: &Tree, node: Id, rows: &[Id], cells: &[Vec<String>]) -> usize {
        let max = MAX_HEADER_ROWS as usize;
        if matches!(tree.attr(node, "role"), Some("grid" | "treegrid" | "table")) {
            let labeled = rows.iter().take(max).take_while(|&&row| {
                !tree.kids(row).is_empty() && tree.kids(row).iter().all(|&c| tree.attr(c, "role") == Some("columnheader"))
            });
            return labeled.count().max(1);
        }
        if !py::split(tree.at(node, "class")).any(|c| c == "ltx_tabular") {
            return 1;
        }
        let first = (1..rows.len()).find(|&y| ruled(tree, rows[y])).unwrap_or(1);
        if first > max || first > cells.len() {
            return 1;
        }
        let head = &cells[..first];
        let partial = head.iter().any(|row| row.iter().any(String::is_empty)) || head[0].iter().collect::<HashSet<_>>().len() < head[0].len();
        let labels = !head[1..].iter().any(|row| row.iter().any(|v| number(v)));
        if partial && labels { first } else { 1 }
    }

    fn stub_header(cells: &[Vec<String>]) -> (usize, usize) {
        let top = cells.iter().position(|row| row.iter().any(|v| !v.is_empty())).unwrap_or(0);
        let mut depth = 0;
        for row in cells.iter().skip(top).take(MAX_HEADER_ROWS as usize) {
            // A year is a period label; any other number makes the row data.
            if row.first().is_some_and(|v| !v.is_empty()) || row.iter().any(|v| number(v) && YEAR.whole(v).is_none()) {
                break;
            }
            depth += 1;
        }
        let below = cells.get(top + depth);
        if depth > 0 && below.is_some_and(|b| b.first().is_some_and(|v| !v.is_empty())) { (top, depth) } else { (top, 1) }
    }

    fn joined<'a>(values: impl Iterator<Item = &'a str>) -> String {
        let mut seen: Vec<&str> = vec![];
        for v in values {
            if !v.is_empty() && !seen.contains(&v) {
                seen.push(v);
            }
        }
        seen.join(" / ")
    }
}
