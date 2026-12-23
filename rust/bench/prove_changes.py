"""The mistakes prove.py makes in the port on purpose, for each parcel."""

from __future__ import annotations

R, D, M, A, W = (
    "parcels/repeats.rs",
    "joint/dom.rs",
    "joint/markup.rs",
    "joint/addresses.rs",
    "joint/words.rs",
)
# parcel: (file, what is there, what replaces it)
CHANGES: dict[str, list[tuple[str, str, str]]] = {
    "markdown": [
        ("parcels/markdown/emitter.rs", "if held && !line.is_empty()", "if !line.is_empty()"),
        (
            "parcels/markdown/emitter.rs",
            "py::split(alt).count() >= 3",
            "py::split(alt).count() >= 9",
        ),
        ("parcels/markdown/tables.rs", "if depth > 0 && below", "if depth > 9 && below"),
        (
            "parcels/markdown/entries.rs",
            "COLUMNS.has(tag) && !(tag == t::CAPTION && self.captioned)",
            "COLUMNS.has(tag)",
        ),
        ("parcels/markdown/slots.rs", "fields.len() == 4", "fields.len() == 3"),
        (
            "parcels/markdown/emitter.rs",
            "} else if m.at(1).starts_with(*in_fence) {",
            "} else {",
        ),
    ],
    "article": [
        (
            "parcels/article.rs",
            ".count() >= 2;\n        let modals",
            ".count() >= 9;\n        let modals",
        ),
        (
            "parcels/article.rs",
            "held as f64 >= prose(tree, root, &replies(tree, root)) as f64 * BODY_SHARE",
            "held as f64 >= 0.0",
        ),
        (
            "parcels/article.rs",
            "targets.len() >= 4 {\n            return Ok(true);",
            "targets.len() >= 400 {\n            return Ok(true);",
        ),
        (
            "parcels/article.rs",
            '"signature" | "sig" | "footer" | "colophon" | "copyright" => 600',
            '"signature" | "sig" | "footer" | "colophon" | "copyright" => 0',
        ),
        (
            "parcels/article.rs",
            "tally.paid as i64 >= MIN_LINKS && tally.other == 0",
            "tally.paid as i64 >= 3 && tally.other == 0",
        ),
    ],
    "signs": [
        (
            "parcels/signs/gates.rs",
            "length < 220 && PREVIEW_NOTICE",
            "length < 2 && PREVIEW_NOTICE",
        ),
        ("parcels/signs/gates.rs", '!message.contains("cookie")', '!message.contains("cookies")'),
        ("parcels/signs/gates.rs", "units(&text) > 60", "units(&text) > 6"),
        ("parcels/signs/verification.rs", "chars(l) <= 40 &&", "chars(l) <= 4 &&"),
        ("parcels/signs/verification.rs", "{ 24 } else { 6 }", "{ 2400 } else { 600 }"),
        ("parcels/signs/documents.rs", "<= 30 && !nodes", "<= 3 && !nodes"),
        ("parcels/signs/documents.rs", "chars(&text) > 120", "chars(&text) > 20"),
        ("parcels/signs/documents.rs", "words >= LANDING_WORDS", "words >= LANDING_WORDS / 8"),
        (
            "parcels/signs/output.rs",
            "split(&strip_links(line, false)).filter(|w| w.chars().any(alpha)).count() >= 3",
            "split(&strip_links(line, false)).filter(|w| w.chars().any(alpha)).count() >= 30",
        ),
        ("parcels/signs/output.rs", "level == 5 &&", "level == 4 &&"),
        ("parcels/signs/output.rs", "*held >= 2", "*held >= 3"),
        ("parcels/signs/output.rs", "if body == last {", "if body != last {"),
    ],
    "grids": [
        (
            "parcels/grids/cards.rs",
            "cards.len().min(MAX_CARDS_SHOWN as usize)",
            "cards.len().min(2)",
        ),
        ("parcels/grids/sections.rs", "preview.len() < 4 ||", "preview.len() < 40 ||"),
        ("parcels/grids/sections.rs", "&& title < index", "&& title > index"),
        (
            "parcels/grids/text_price.rs",
            "if read as i64 > BLOCK_CHARS {",
            "if read as i64 > BLOCK_CHARS / 40 {",
        ),
        (
            "parcels/grids/text_price.rs",
            'let before = if FROM.whole(before).is_some() { before } else { "" };',
            'let before = "";',
        ),
    ],
    "shop": [
        (
            "parcels/shop/fulfillment.rs",
            'active = tree.name(n) == "h1";',
            'active = tree.name(n) == "h2";',
        ),
        ("parcels/shop/fulfillment.rs", "WALMART_2.search(&text)", "WALMART_2.starts(&text)"),
        ("parcels/shop/item.rs", "if prices.len() == 1 {", "if prices.len() >= 2 {"),
        (
            "parcels/shop/item.rs",
            "return Ok(sku_match);\n    }\n    let target",
            "return Ok(!sku_match);\n    }\n    let target",
        ),
        (
            "parcels/shop/origin.rs",
            'format!("{scheme}://{authority}")',
            'format!("{scheme}://{authority}/")',
        ),
    ],
    "posting": [
        ("parcels/posting/job.rs", "if shown >= total {", "if shown > total {"),
        ("parcels/posting/text.rs", "chars(line) > 80", "chars(line) > 10"),
        ("parcels/posting/github.rs", 'content_type == "directory"', 'content_type != "directory"'),
        (
            "parcels/posting/html.rs",
            'if tag == "p" && self.flattened.is_empty() {',
            'if tag == "q" && self.flattened.is_empty() {',
        ),
        ("parcels/posting/job.rs", "(whole.len() - i) % 3 == 0", "(whole.len() - i) % 2 == 0"),
    ],
    "place": [
        ("parcels/place/text.rs", "py::chars(&line.text) <= 2000", "py::chars(&line.text) <= 20"),
        ("parcels/place/own_words.rs", "raw.starts_with(|c| BREAKS.contains(c))", "raw.is_empty()"),
        ("parcels/place/own.rs", "if span.start >= start {", "if span.start > start {"),
        (
            "parcels/place/hours.rs",
            "first.0 < second.1 && second.0 < first.1",
            "first.0 <= second.1 && second.0 <= first.1",
        ),
        (
            "parcels/place/fields.rs",
            "(per_site_text && source.is_empty())",
            "(per_site_text && !source.is_empty())",
        ),
        ("parcels/place/fields.rs", "return if hops == 0 {", "return if hops == 1 {"),
    ],
    "verdict": [
        (
            "parcels/verdict/rules.rs",
            "page.asked.http_status == Some(429)",
            "page.asked.http_status == Some(428)",
        ),
        ("parcels/verdict/rules.rs", "if !titled || held.any(readable) {", "if !titled {"),
        ("parcels/verdict/check_page.rs", "units < HOLDING_UNITS &&", "units < 2 &&"),
        ("parcels/verdict/landing.rs", "count() > 1", "count() > 0"),
        ("parcels/verdict/script_required.rs", "<= LEFTOVER_UNITS", "<= LEFTOVER_UNITS + 40"),
    ],
    "datelines": [
        (
            "parcels/datelines/article.rs",
            "py::head(&doc.markdown, EDGE)",
            "py::head(&doc.markdown, 10)",
        ),
        (
            "parcels/datelines/labelled.rs",
            "stated(kind, p, false, None)",
            "stated(kind, p, true, None)",
        ),
        (
            "parcels/datelines/labelled.rs",
            '["Published", "Updated", "Effective", "Period"]',
            '["Updated", "Published", "Effective", "Period"]',
        ),
        ("parcels/datelines/context.rs", "(text.into_owned(), footer)", "(String::new(), footer)"),
        ("parcels/datelines/context.rs", '"release" | "releases"', '"releaze"'),
    ],
    "dates": [
        ("parcels/dates/text_dates.rs", "py::chars(&value) > 100", "py::chars(&value) > 10"),
        (
            "parcels/dates/article_time.rs",
            '(false, true) => "updated",',
            '(false, true) => "published",',
        ),
        ("parcels/dates/page_dates.rs", "if scope == Some(false) {", "if scope == Some(true) {"),
        ("parcels/dates/visible_dates.rs", "if headings.len() == 1 {", "if headings.len() == 2 {"),
        (
            "parcels/dates/temporal.rs",
            'out.push_str(&format!("}},\\"bounded\\":{},',
            'out.push_str(&format!("}},\\"limited\\":{},',
        ),
    ],
    "panels": [
        (
            "parcels/panels/collapsed_panels.rs",
            "return Ok(heading.is_some_and(|h| tree.name(node) > tree.name(h)));",
            "return Ok(heading.is_some());",
        ),
        (
            "parcels/panels/collapsed_panels.rs",
            'if squash(&rest.join(" ")).contains(&label) {',
            'if squash(&rest.join(" ")) == label {',
        ),
        ("parcels/panels/collapsed_panels.rs", '|| tree.has(node, "inert")', ""),
        ("parcels/panels/unread_tabs.rs", '|| tabs.iter().any(|t| tree.has(*t, "hreflang"))', ""),
        ("parcels/panels/served_tabs.rs", "if found.len() != 1 {", "if found.is_empty() {"),
    ],
    "tree": [
        ("parcels/tree.rs", 'lower(v) != "until-found"', 'lower(v) != "until"'),
        ("parcels/tree.rs", "_ => (IMAGE[0], IMAGE[1]),", "_ => (IMAGE[0], IMAGE[1] + 1.0),"),
        ("parcels/tree.rs", 'attributes.retain(|a| a.0 != "checked");', ""),
        ("parcels/tree.rs", '== Some("auto") => identifiers', '== Some("hidden") => identifiers'),
        (
            "parcels/tree.rs",
            "Rect { x: r.x + x, y: r.y + y, ..r }",
            "Rect { x: r.x + y, y: r.y + x, ..r }",
        ),
    ],
    "options": [
        ("parcels/options/product_options.rs", "seen.len() >= 2 ||", "seen.len() >= 3 ||"),
        ("parcels/options/product_price.rs", "size > 80", "size > 1"),
        (
            "parcels/options/product_price.rs",
            "if found.len() == 1 { found.pop() } else { None }",
            "found.pop().filter(|_| false)",
        ),
        ("parcels/options/selection_controls.rs", "CHROME_ROLES.contains(&role(tree, n))", "false"),
        ("parcels/options/selection_selected.rs", "if count == MAX_CHOICES {", "if count == 1 {"),
    ],
    "notes": [
        (
            "parcels/notes/content_images.rs",
            "width >= 96.0 && height >= 32.0",
            "width >= 96.0 && height >= 120.0",
        ),
        (
            "parcels/notes/doc_stats.rs",
            "STATS_1.each(markdown).len()",
            "STATS_1.each(markdown).len() + 1",
        ),
        (
            "parcels/notes/hidden_text.rs",
            "words > 0).then_some((made, words)))\n}\nfn unwrap",
            "words > 1).then_some((made, words + 1)))\n}\nfn unwrap",
        ),
        ("parcels/notes/page_completeness.rs", "py::chars(&text) < 500", "py::chars(&text) < 5"),
        ("parcels/notes/table_coverage.rs", "if counts.count == 1 {", "if counts.count != 1 {"),
    ],
    "chrome": [
        ("parcels/chrome/distiller.rs", "Ok(score >= 3.0)", "Ok(score >= 2.0)"),
        (
            "parcels/chrome/story_lists.rs",
            "linked * 100 >= words * share",
            "linked * 100 >= words * 99",
        ),
        ("parcels/chrome/side_lists.rs", "&& url != base", "&& url == base"),
        ("parcels/chrome/outside_main.rs", "kids.push(selected);", "kids.insert(0, selected);"),
        ("parcels/chrome/appended_pages.rs", "tree.tag(n) == t::H1", "tree.tag(n) == t::H2"),
    ],
    "visible": [
        ("parcels/visible/button_dates.rs", "PICKER_NAME.is(&names)", "false"),
        ("parcels/visible/drawn_tables.rs", "> 100 {", "> 10 {"),
        ("parcels/visible/odometer.rs", "&parts.concat()", '&parts.join(" ")'),
        ("parcels/visible/place_open_times.rs", "sum::<usize>() >= 2 {", "sum::<usize>() >= 1 {"),
        ("parcels/visible/result_cards.rs", "{ 2 } else { 3 };", "{ 2 } else { 4 };"),
    ],
    "content": [
        (
            "parcels/content/inline_text.rs",
            "{ NUMBER_GAP } else { GAP_SHARE }",
            "{ GAP_SHARE } else { NUMBER_GAP }",
        ),
        ("parcels/content/key_value_rows.rs", "(1..=64)", "(1..=12)"),
        ("parcels/content/markdown_headings.rs", "for step in [1, -1] {", "for step in [1] {"),
        ("parcels/content/statute_headings.rs", "(1..=240)", "(1..=3)"),
        ("parcels/content/time_dates.rs", 'format!(" ({day})")', 'format!(" {day}")'),
    ],
    "code": [
        (
            "parcels/code/blocks.rs",
            'set(&mut attrs, "data-code-lang", lang);\n    }\n    let kids',
            'set(&mut attrs, "data-code-langx", lang);\n    }\n    let kids',
        ),
        ("parcels/code/diff.rs", 't::INS => return "add",', 't::INS => return "remove",'),
        (
            "parcels/code/fields.rs",
            'if code_markers || (tree.has(n, "readonly")',
            'if (tree.has(n, "readonly")',
        ),
        ("parcels/code/lines.rs", "if (line || previous_line) && unbroken", "if line && unbroken"),
        (
            "parcels/code/data_dumps.rs",
            "total - *size as i64 > BARE_PAGE",
            "total - *size as i64 > 0",
        ),
    ],
    "tex": [
        (
            "parcels/tex/mathml_tex.rs",
            'if bare { "binom" } else { "frac" }',
            'if bare { "binom" } else { "dfrac" }',
        ),
        ("parcels/tex/markdown_tex.rs", "|| !clearly_tex(inside) {", "{"),
        (
            "parcels/tex/markdown_scripts.rs",
            "numbers.contains(m.at(1))",
            "!numbers.contains(m.at(1))",
        ),
        (
            "parcels/tex/markdown_typography.rs",
            "state.before.push(')');",
            "state.before.push(' ');",
        ),
        ("parcels/tex/markdown_math.rs", "trim_matches(['(', ')'])", "trim_matches(['['])"),
    ],
    "repeats": [
        (R, "tree.stats(n).chars) < MIN_WORDS * 2", "tree.stats(n).chars) < MIN_WORDS * 9"),
        (
            R,
            "(split(&out).count() as i64) < MIN_WORDS",
            "(split(&out).count() as i64) <= MIN_WORDS",
        ),
        (R, "times[o] >= SERIES", "times[o] > SERIES"),
        (R, "seen.series_words += units(", "seen.series_words += 1 + units("),
        (R, "if here.quote && !first.whole {", "if here.quote && first.whole {"),
        (R, "&& first.section != seen.section", "&& first.section == seen.section"),
        (R, 'c.replace(decimal, "")', "c.to_string()"),
        (R, "> 1.0);", "> 700.0);"),
        (R, "split(&alt).count() >= 3", "split(&alt).count() >= 9"),
        (R, 'text.strip_suffix("...").unwrap_or(text)', "text"),
        (R, 'has_class(tree, *k, &["more-caption"]) &&', "false &&"),
        (R, 'if variant == "credit" {', 'if variant == "caption-full" {'),
    ],
    "shared": [
        (M, "linked * 2 < size", "linked * 3 < size"),
        (M, 'tree.attr(*c, "scope") != Some("row")', "true"),
        (M, "chars(&text) >= 10", "chars(&text) >= 30"),
        (M, "names.iter().filter(|n| promises_text(n))", "names.iter()"),
        (W, "run.len() >= open.len()", "run.len() > open.len()"),
        ("joint/products.rs", "if v.len() == 1 { v.remove(0) }", "if v.is_empty() { J::Null }"),
        (
            "joint/products.rs",
            "chars(&line) as i64 <= OWN_TEXT",
            "chars(&line) as i64 <= 2 * OWN_TEXT",
        ),
        ("joint/json.rs", "b't' => '\\t',", "b't' => ' ',"),
    ],
    "core": [
        ("url.rs", 'starts_with(b"utm_")', 'starts_with(b"utm")'),
        (D, 'tree.style(n, "content-visibility") == Some("auto")', "false"),
        (D, "tree.boxed(n) || deferred", "tree.boxed(n)"),
        (D, "shown.len() > 1 ||", "shown.len() > 2 ||"),
        ("tree.rs", "{ s.trailing + c.chars }", "{ c.chars }"),
        ("py.rs", "| '\\u{85}' ", ""),
    ],
}


# The copy is built once for each change: quick to build matters more here than quick to run.
