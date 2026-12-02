# Example panel

Ten stable questions in the format `evals/tools/real_tasks.py` reads. They show what a panel
row needs; they are not a benchmark. Each asks for one widely known, impersonal fact (a
constant's value, a standard's number, a statute's section, a release's date, a public body's
founding date) in a different subject area, from a publisher in one of seven countries.

```sh
.venv/bin/python evals/tools/real_tasks.py --panel evals/example-panel --dry-run
.venv/bin/python evals/tools/real_tasks.py --panel evals/example-panel --noise --dry-run
```

`--dry-run` checks the rows, the expiry dates and the noise list and stops before any answer.
For a live run, set `TARGET` to a synced checkout and `RUN_DIR` to a new output directory.

```sh
.venv/bin/python evals/tools/real_tasks.py --panel evals/example-panel \
  --checkout "$TARGET" --out "$RUN_DIR"
```

A live run needs a signed-in Claude Code CLI. If you share a lock with other live
searches, you can add `--lock-runner` with the path to your Python wrapper.
[Live run requirements](../real-tasks/README.md#run-and-compare)

## Files

- `questions.jsonl`: one JSON object per line with `id`, `domain` (one of the harness's
  domains), `task`, `kind` (`stable` here), `question`, `gold`, `url`, `passage`,
  `accepted_sources`, `verified` and `expires` (ISO days, expiry inclusive). A `moving` row
  replaces `gold` and `passage` with a `property` the grader checks.
- `noise-5.txt`: the fixed repeat subset for `--noise`. A panel has at most one
  `noise-<N>.txt`, and it must list N distinct active IDs.

## Sources

Each gold answer was read at its primary source with hearth (public browser, paid fallback
off) on 2026-11-30, and the passage in the row was copied from that read.

| ID | Subject | Country | Address read |
|---|---|---|---|
| physics-speed-of-light | Physics | France (BIPM) | https://www.bipm.org/en/measurement-units/si-defining-constants |
| chemistry-avogadro | Chemistry | France (BIPM) | https://www.bipm.org/en/measurement-units/si-defining-constants |
| developer-http-semantics-rfc | Networking standards | United States (RFC Editor) | https://www.rfc-editor.org/rfc/rfc9110 |
| developer-python-313-final | Programming languages | United States (Python Software Foundation) | https://peps.python.org/pep-0719/ |
| legal-uk-direct-discrimination | Equality law | United Kingdom | https://www.legislation.gov.uk/ukpga/2010/15/section/13 |
| legal-canada-charter-expression | Constitutional law | Canada | https://laws-lois.justice.gc.ca/eng/const/page-12.html |
| finance-bundesbank-founding | Central banking | Germany | https://www.bundesbank.de/en/tasks/topics/deutsche-bundesbank-to-celebrate-its-60th-anniversary-667268 |
| research-jaxa-established | Space agencies | Japan | https://global.jaxa.jp/about/history/ |
| research-country-codes-standard | Country codes | Switzerland (ISO) | https://www.iso.org/iso-3166-country-codes.html |
| research-met-office-founding | Meteorology | United Kingdom | https://www.metoffice.gov.uk/about-us/who-we-are/our-history |
