# Hard tasks

A second panel in the same format as the real-task panel ([its README](../real-tasks/README.md)),
made of questions whose earlier answers failed or only partly succeeded. Each row adds a
`cause` (why the question was selected), an `origin` and an `evidence` list. The questions are
not in this repository; by default the harness reads them from
`$HEARTH_EVALS_DIR/panels/hard-tasks` (or `--panel DIR`).

| Cause | What made the task hard |
|---|---|
| Script-drawn table | The values exist only after a script draws the table, or in the raw file behind it |
| Blocked site | The reader met a block on the publisher's page |
| Place-dependent | The answer depends on a place and must be read for that place |
| Needs two sources | One fact, its date and two cited records from named publishers |
| Buried in a long document | The value sits deep in a long PDF or page |
| No reader for the data service | The publisher serves the data through an API or download, not a page |
| Stale page ranked first | Search ranks an outdated page above the current record |

The cause describes why the question was selected. A new miss can have a different cause.

## Check an answer

Open the question's `url` and use the `locator` in each `evidence` entry. Each entry
identifies a row, section or field and records the passage or selected data fields. A second
source is named by the entry's `source` key in the panel's `sources.json`, which gives the URL,
method, UTC read time and SHA-256 of the retained capture.

The two-source rows use the source-bound `moving` path even when the underlying events are
historical. They store `verified_answer`, `property` and `required_publishers`; both named
publishers must be represented for the case to reach the grader.

## Run

Supply a hard-task panel (`PANEL`) with the fields above. For a live run, also supply
a synced checkout (`TARGET`), a new output directory (`OUT`), a signed-in Claude Code CLI
with access to the pinned model, and a Python script (`LOCK_RUNNER`) that accepts
`-- COMMAND ARG...`, runs the command under a shared live-search lock and returns its
exit status. The wrapper and the measured hard-task panel are not in the repository.

```sh
.venv/bin/python evals/tools/real_tasks.py --hard --panel "$PANEL" --dry-run
.venv/bin/python evals/tools/real_tasks.py --hard --panel "$PANEL" \
  --checkout "$TARGET" --out "$OUT" --lock-runner "$LOCK_RUNNER"
```

Add `--noise` for the panel's fixed `noise-<N>.txt` subset; run it twice in separate fresh
directories. `--show` and `--compare` take a path or a file name inside the panel directory.
An answer without a hearth tool call is ineligible.

To reproduce a baseline and its two repeats, including token means, the combined cost of
answering and grading, and both directions of the repeat comparison:

```sh
.venv/bin/python evals/tools/hard_tasks_report.py baseline.json repeat-a.json repeat-b.json
```

Names without a directory are read from the panel directory (`--panel DIR` for another). The
report checks revision, models, grading protocol, panel digest, ordered IDs, causes and
individual definition hashes before comparing runs.
