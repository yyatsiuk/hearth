# The page read in Rust

`core/` is the library, `bench/` proves it against today's Python. `[reading] core` in `config.toml` turns it on (off by default);
`src/hearth/engine/core.py` is the only module that calls it, and reads the page in Python whenever Rust gives no answer.

| core/src | holds | edited by |
|---|---|---|
| `parcels/NAME.rs` | one parcel: the Python modules listed for it in `bench/parcels.py` | its builder, nobody else |
| `joint/` | what several parcels use, one module for each Python module | the owner of the joint pieces |
| `tree.rs`, `names.rs` | page and content nodes in one table that only grows; tag names as numbers | the same |
| `py.rs`, `re.rs`, `url.rs`, `when.rs`, `joint/json.rs` | Python's rules for text, patterns, addresses, dates, JSON | the same |
| `patterns.rs`, `data.rs`, `tables.rs` | every regular expression, word list and letter table, generated from the Python source | nobody: run `gen_patterns.py`, `gen_data.py`, `gen_tables.py` |
| `fail.rs`, `value.rs`, `page.rs` | why a function gives no answer; any recorded value and its comparison; `PageSnapshot`, options | the owner of the joint pieces |
| `load.rs`, `bench.rs`, `ffi.rs` | the recordings, the check, the C interface | the same |

| bench | does |
|---|---|
| `parcels.py`, `source_map.py`, `cut.py` | the cut, read from the source; the table of parcels |
| `gen_patterns.py`, `pattern_writer.py`, `gen_data.py`, `gen_tables.py` | write the generated files of `core/src`; run them after a change of the Python |
| `show.py PARCEL` | the Python source to port; `--calls` for what it calls in other parcels |
| `record.py SET ...`, `record_tests.py`, `case_file.py` | record arguments and answers, from pages and from hearth's own unit tests |
| `check.py PARCEL` | is it right, how fast is it, what is the first difference |
| `prove.py PARCEL`, `prove_changes.py` | can the check fail: changes the port on purpose and expects to be told |
| `made_up.py`, `corners.py`, `rules.py` (its list: `rule_list.py`) | pages with invented words: ordinary shapes, corner cases, rules no recording reaches |
| `patterns_check.py`, `joint_check.py` | patterns and joint rules against Python on made-up text |
| `join_check.py` | the whole read, with the pages no builder sees |

## Rules for a port
1. One Rust function for each Python function, in the same order, under the same name. Reasons for a rule stay in Python.
2. `a is b` is `a == b` on `Id`s, `id(node)` is the `Id`, `replace(node, ...)` is `tree.replace(n, Change { .. })`, `with_children` is `tree.with_kids`.
   Before a loop that adds nodes, copy the children: `tree.kids(n).to_vec()`.
3. Lengths and positions count characters in Python and bytes in Rust: `py::chars`, `py::head`, `py::from`, `py::cut`, `py::index`.
   `len(a) < len(b)` on two texts needs `chars` on both.
4. Text goes through `py`: `py::strip` not `trim`, `py::split` not `split_whitespace`, `py::lines` not `lines`, `py::lower` not `to_lowercase`,
   `py::fold` for `casefold`, `py::float_text` for `str(x)`, `py::thousands` for `f"{n:,}"`. Rust's own methods differ on U+001C to U+001F, U+0085, final sigma, floats.
5. Patterns come from `patterns::MODULE`, lists and limits from `data::MODULE`. Python's `search` is `search` or `is`, `match` is `starts`, `fullmatch` is
   `whole`, `finditer` is `each`, `sub` is `sub` or `put`. An empty group that took part and one that did not are told apart by `get(i)`.
6. `x or y` on texts also skips "": `.filter(|s| !s.is_empty())`.
7. What Python raises is part of the answer only where a caller catches it. Return `Err(Fail::Python("reason"))` for a page this port cannot read;
   never guess. Reasons are counted, so they name a kind of page and hold no page text.
8. No `unwrap` on anything that comes from a page. A fault is caught at the border and costs a second read in Python.
9. Every text put into the tree is copied. Build a text once, then add it.
