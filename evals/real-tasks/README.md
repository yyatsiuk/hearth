# Graded real tasks

A panel of single-answer questions taken from real research tasks. A fresh Claude Code
process answers each question using only the selected arm's tools. The default arm uses the
target checkout's hearth MCP server. A separate Claude process, with no tools, grades against
the fixed answer or property. The answerer receives only the question and, for moving
observations, the UTC time.

## Where the panel lives

The questions are not in this repository: a panel written from someone's own tasks describes
that person. `evals/tools/real_tasks.py` reads a panel from a directory:

- `--panel DIR`, or by default `$HEARTH_EVALS_DIR/panels/real-tasks` (`--hard`:
  `.../panels/hard-tasks`). `HEARTH_EVALS_DIR` defaults to `$HEARTH_HOME/evals`.
- The directory holds `questions.jsonl`, at most one `noise-<N>.txt` for `--noise`, and the
  saved runs you compare against.
- [`evals/example-panel`](../example-panel/README.md) shows the format with ten questions.

With no panel at the default directory the harness says where one goes and stops.

## Run and compare

From a synced clone, validate the included example panel without querying any service:

```sh
.venv/bin/python evals/tools/real_tasks.py --panel evals/example-panel --dry-run
```

For a live run, supply a synced target checkout (`TARGET`), your panel directory
(`PANEL`), a new output directory (`RUN_DIR`), and a signed-in Claude Code CLI with
access to the pinned model. You must also supply a Python script (`LOCK_RUNNER`) that
takes `-- COMMAND ARG...`, acquires a lock shared with your other live searches,
runs the command while holding the lock and returns its exit status. The repository
does not include this wrapper.

```sh
.venv/bin/python evals/tools/real_tasks.py --panel "$PANEL" \
  --checkout "$TARGET" --out "$RUN_DIR" --lock-runner "$LOCK_RUNNER"
```

If you have a saved comparison run, add `--compare baseline.json`. Both `--show` and
`--compare` accept a path or a file name inside the panel directory.

The live command acquires the same lock as other live searches, verifies where the target
interpreter imports hearth, and creates an isolated home and MCP configuration. It checks the
product tree and revision before and after answering. The shared search engine and live
publishers can change between runs. A run uses the checkout's default tool set, a maximum of
eight turns, public browsing, disabled paid fallback and a four-second pause between
questions. The target's machine policy stays in force.

`run.json` records the revision, panel digest, models, individual answers, grades, reasons,
tools, tokens, time and cost. `answers.jsonl` and `traces/<id>.json` preserve the
observations before grading. Input tokens include cache writes and reads. Seconds cover the
answering agent, including its tool calls. Rows with missing or changed question IDs or
definitions are identified in the diff. A failed model invocation interrupts the run.

To repeat the noise measurement, add `--noise` to the live command twice, with fresh output
directories, and compare the second run with the first. Compare changes in both directions as
well as the change in the total.

### Compare web tools

Pass `--arms hearth hearth-research` to compare `--tools all` and `--tools research` on one
checkout; only `all` lists `offers`. Pass `--arms hearth tavily ddg` to add rival tools. Each
question is answered in a fresh process per arm before the runner advances. The first arm
rotates, and all arms see the same UTC timestamp for a moving question. Each uses the same answer prompt, model, eight-turn
limit, evidence eligibility and blind protocol 3 votes. Read each arm's `run.json`,
`answers.jsonl` and `traces/` under its own subdirectory.

Tavily uses search and extract from the locally cached `tavily-mcp@0.2.22`. Supply the path to
an existing credential with `--tavily-key-file`. The MCP configuration passes the path to a
local relay, which rejects local file references and non-web extraction addresses before
calling the provider. The runner reads the billing endpoint at panel boundaries and records
numeric credit counters in `billing.json`. The third arm uses DuckDuckGo search from
`duckduckgo-mcp-server==0.7.0` and the reference fetch tool from `mcp-server-fetch==2026.11.18`.

Use a fresh output directory for each invocation. After an interruption, add
`--resume-from "$OLD_RUN"` to recover groups with an answer and trace for every arm. The
manifest checks the revision, panel, protocol, model and arm order.

For the offline recount, name the four output directories `real`, `hard` (add `--hard`),
`real-repeat` (add `--noise`) and `hard-repeat` (add both flags), and run
`.venv/bin/python evals/tools/real_tasks_compare.py "$RUN_PARENT"` (`--real-panel` and
`--hard-panel` name other panel directories). The tables include answer-only domain and cause
metrics, separate grading costs, paired disagreements and same-arm flips. Exact paired
p-values treat discordant questions as independent.

## What earns credit

Protocol 3 grades each eligible answer twice, in independent sessions. Each session grades up
to six questions. The second pass reverses the question order. When the votes split on
correctness, a fresh grader sees only that question, its answer, gold and eligible evidence.
The stored rows retain every vote. Eligibility failures receive a fixed verdict before
grading.

* **Stable** questions are scored on a single primary-verified fact. The grader allows
  equivalent wording and units and rejects a contradiction. Each question has a primary
  address and a passage checked on the recorded date.
* **Moving** questions require one observation from an accepted publisher, its own date or
  period, and a supporting URL. The grader receives the recorded source sections matching an
  accepted URL cited by the agent, and checks the entity, unit, date and scope against the
  case's property. A retrieval timestamp alone earns no credit.
* An explicit abstention, a turn-limit exit with no answer or an answer without a call to the
  selected arm cannot score correct. For moving cases, a citation with no matching source
  section is a miss.

## Add, reverify or expire a question

Add one UTF-8 JSON object per line to the panel's `questions.jsonl`. Choose a permanent ID.
Record `domain` and the original task number. Split compound requests into separate
observations. Give enough detail to distinguish a specific model, reporting period, table
column, geography or fare class.

For a stable question, open the primary source with hearth in an isolated home, using
`scrape URL --browser public --no-fallback --json`. Check the subject and period, row and
column, final URL and any "read instead" metadata. Copy a short passage that supports the
answer. Record `url`, `passage`, `gold`, `accepted_sources`, `verified` and `expires`, and set
`kind` to `stable`. For a moving question, use `kind: moving` and replace the fixed answer
with a precise `property`.

Both dates use ISO calendar days in UTC; the expiry day is inclusive. An expired question
drops out of a full run; the noise run stops if one of its IDs expires. A changed definition
appears as unpaired in the diff.
