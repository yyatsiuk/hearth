# Graded real tasks

These 90 single-answer questions come from 51 of the 108 tasks in the nine November 23, 2026 dogfood ledgers. Each domain contributes ten questions. A fresh Claude Code process answers each question using only the selected arm's tools. The default arm uses the target checkout's Hearth MCP server. A separate Claude Sonnet 5.5 process, with no tools, grades against the fixed answer or property. The answerer receives only the question and, for moving observations, the UTC time.

| Domain | Stable | Moving |
|---|---:|---:|
| Academic literature | 9 | 1 |
| Developer research | 6 | 4 |
| Finance | 7 | 3 |
| Legal and public data | 6 | 4 |
| Local services | 6 | 4 |
| Market research | 7 | 3 |
| Everyday research | 7 | 3 |
| Shopping | 9 | 1 |
| Travel | 8 | 2 |
| **Total** | **65** | **25** |

## Run and compare

Use a target checkout with its own synced environment, a signed-in Claude Code CLI that supports the pinned model, and the shared live-search lock wrapper. Set `TARGET`, `RUN_DIR` and `LOCK_RUNNER` to the target checkout, a **new** directory in scratch, and the existing `with_search_lock.py`. Run from the checkout containing this panel.

```sh
.venv/bin/python evals/tools/real_tasks.py \
  --checkout "$TARGET" --out "$RUN_DIR" --lock-runner "$LOCK_RUNNER" \
  --compare evals/real-tasks/baseline.json
```

The command acquires the same lock as other live searches, verifies where the target interpreter imports Hearth, and creates an isolated home and MCP configuration. It checks the product tree and revision before and after answering. The shared search engine and live publishers can change between runs. The measured run used the checkout's default tool set, a maximum of eight turns, public browsing, disabled paid fallback and the comparison harness's four-second pause between questions. The target's machine policy stays in force.

`run.json` records the revision, panel digest, models, individual answers, grades, reasons, tools, tokens, time and cost. `answers.jsonl` and `traces/<id>.json` preserve the observations before grading. The table counts actual Hearth tool invocations. Input tokens include cache writes and reads. Seconds cover the answering agent, including its tool calls. The run's elapsed time also includes pacing, shutdown and grading. Rows with missing or changed question IDs or definitions are identified in the diff. A failed model invocation interrupts the run.

To print or compare saved rows offline, use `--show path/to/run.json` and optionally `--compare path/to/earlier/run.json`. To repeat the noise measurement, add `--noise` to the live command twice, with fresh output directories. Compare the second run with the first. The 30 IDs are frozen in [noise-30.txt](noise-30.txt). Each domain supplies two stable questions and at least one moving question. Compare changes in both directions as well as the change in the total.

### Compare web tools

Pass `--arms hearth hearth-research` to compare `--tools all` and `--tools research`
on one checkout. Both arms use the same Hearth tool names and grading rules, each with
its own scratch home. Only `all` lists `offers` for live travel and US car lookups
(`research` did until 2026-11-30). Saved runs
predating the rename record `availability` as it was called at the time. The first arm
rotates per question. Add `--hard` for the hard panel.

Pass `--arms hearth tavily ddg` to the same command. Each question is answered in a fresh process per arm before the runner advances. The first arm rotates, and all arms see the same UTC timestamp for a moving question. Each uses the same answer prompt, model, eight-turn limit, evidence eligibility and blind protocol 3 votes. Read the arm's `run.json`, `answers.jsonl` and `traces/` under its own subdirectory. Hearth-only runs keep the original output layout.

Tavily uses search and extract from the locally cached `tavily-mcp@0.2.22`. Supply the path to an existing credential with `--tavily-key-file`. The MCP configuration passes the path to a local relay. It forwards the installed server’s descriptions and replies, and rejects local file references and non-web extraction addresses before calling the provider. The key is used in memory by that server and by the billing request. The runner reads the billing endpoint at panel boundaries and records numeric credit counters and the plan name in `billing.json`. Credit differences assume the meter has settled and the key was exclusive to this run. A meter error is recorded separately from answers. Claude's USD estimate covers answering and grading. Provider credits and billed overages are separate.

The third arm uses DuckDuckGo search from `duckduckgo-mcp-server==0.7.0` and the reference fetch tool from `mcp-server-fetch==2026.11.18`, via the local uvx cache. Search returns full URLs for citation. Both package runners operate offline when starting a server. Public queries and reads use the network. The rival evidence parsers give the grader the cited result's own title and body or the individual fetched page.

Use a fresh output directory for each invocation. After an interruption, add `--resume-from "$OLD_RUN"` to recover groups with an answer and trace for every arm. The fresh directory keeps copies of those observations, then starts at the first incomplete group with a fresh Hearth home. The manifest checks the revision, panel, protocol, model and arm order.

For the offline recount, name the four output directories `real`, `hard` (add `--hard`), `real-repeat` (add `--noise`) and `hard-repeat` (add both flags). The matching rows in the full run are the first observations of the fixed repeat subset. Recount all four runs with `.venv/bin/python evals/tools/real_tasks_compare.py "$RUN_PARENT"`. The tables include answer-only domain and cause metrics, separate grading costs, paired disagreements and same-arm flips. Exact paired p-values treat discordant questions as independent. Several questions share a publisher or original task.

## What earns credit

Protocol 3 grades each eligible answer twice, in independent sessions. Each session grades up to six questions. The second pass reverses the question order. When the votes split on correctness, a fresh grader sees only that question, its answer, gold and eligible evidence. The stored rows retain every vote. Eligibility failures receive a fixed verdict before grading.

* **Stable** questions are scored on a single primary-verified fact. The grader allows equivalent wording and units and rejects a contradiction. A bare fact does not require a URL in the answer. Each accepted question has a primary address and a passage checked on the recorded date. A bracketed ellipsis between passage fragments marks an omission.
* **Moving** questions require one observation from an accepted publisher, its own date or period, and a supporting URL. The grader receives the recorded source sections matching an accepted URL cited by the agent. For a World Bank indicator's first JSON page, an alternative page size admits only the shared first observation and publisher metadata. Country, indicator and filters must match. It checks the entity, unit, date and scope against the case's property. Where a publisher shows a relative age, the question asks for that wording and its corresponding date. A retrieval timestamp alone earns no credit. The accepted hosts identify publishers. The grader still checks the specific paper, issuer, project, series or route.
* An explicit abstention, a turn-limit exit with no answer or an answer without a call to the selected arm cannot score correct. For moving cases, a citation with no matching source section is a miss. This measures the agent-visible evidence. A bare link to a publisher elsewhere in the reply is insufficient.

## Add, reverify or expire a question

Add one UTF-8 JSON object per line to [questions.jsonl](questions.jsonl). Choose a permanent ID. Record `domain` and the original numbered `task` in that domain's prompt. Split compound requests into separate observations. Give the reader enough detail to distinguish a specific model, reporting period, table column, geography or fare class.

For a stable question, open the original primary source with Hearth in an isolated home, using `scrape URL --browser public --no-fallback --json`. Check the actual subject and period, row and column, final URL and any “read instead” metadata. Copy a short passage that supports the answer. Record `url`, `passage`, `gold`, `accepted_sources`, `verified` and `expires`. Set `kind` to `stable`. Drop a candidate when its primary record cannot establish the fact. For a moving question, use `kind: moving` and replace the fixed answer with a precise `property`. Verify that the named primary source publishes the observation and its own timestamp or reporting period. Keep a representative `url` and the accepted publisher hosts. Re-read under the authoring limit of four primary reads per site per hour.

Both dates use ISO calendar days in UTC. The expiry day is inclusive. To retire a case, set `expires` to its last valid day. To renew one, re-open the primary record and update the verification and expiry dates. A changed definition or verification record appears as unpaired in the diff. An expired question drops out of a full run. The fixed noise run stops if one of its IDs expires.

The panel gives equal weight to questions. Multiple facts may come from one task or publisher. Results apply to the selected questions and source-bound properties. They do not estimate success on all 108 original multipart tasks.

## Baseline on November 23, 2026

The named checkout at `8f4d5b8` scored **88/90** under protocol 3, with 64/65 stable and 24/25 moving questions correct. The agents made 133 Hearth calls. One full run used 1,968,928 input and 41,038 output tokens across answering and grading, for a CLI-estimated $2.39. The measured answering, pacing and final grading stages took 25.12 minutes in total. The original single-grader run took 23.70 minutes. The same saved answers went through final grading after a calibration error on a BEA release. [Full baseline](baseline.json) · [Trace-checked misses](misses.jsonl)

Two answers illustrate limits of source-bound grading. The grader credited an August booking.com traffic estimate even though the verified publisher page had an October estimate. It also credited the correct Docker image size and push date when the tool returned the architecture but omitted the OS for that image. Both rows retain the split votes. The GasBuddy answer received two positive votes even though the agent explicitly assumed the fuel grade. These judgments remain in the published score so subsequent runs use the same grading rule.

The fixed 30-question subset scored **30/30 and 29/30** on two fresh runs of the same build. One grade changed. For the Transformer's English-to-French BLEU score, A returned the requested Table 2 value of 41.8 and B returned the prose value of 41.0. The runs made 50 and 39 Hearth calls respectively. The pair measures variability on this subset. [Repeat A](noise-a.json) · [Repeat B](noise-b.json)
