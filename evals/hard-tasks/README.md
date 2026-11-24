# Hard tasks from the November 23 dogfood runs

A person can check each of these 63 answers against a publisher's record. The panel covers 23 of the 57 original tasks omitted from PR 124. It also includes related questions such as a different EC2 SKU, a neighboring county's childcare price, and a different day on Product Hunt. Forty-one questions ask for a fact from an omitted task and 22 are analogues. Several questions share a task or source. The earlier ledgers include partial successes as well as failures.

| What previously made the task hard | Questions |
|---|---:|
| Script-drawn table | 13 |
| Blocked site | 7 |
| Place-dependent | 9 |
| Needs two sources | 7 |
| Buried in a long document | 9 |
| No reader for the data service | 10 |
| Stale page ranked first | 8 |

The cause describes why the question was selected. For example, the earlier reader met a block on Costco and Product Hunt, while the public verification run read both. The script-drawn group includes both the TechEmpower results app and the raw price or leaderboard files backing web tables. The stale group includes the Kubernetes page whose own list was stale and the Census page with old header metadata. A new miss can have a different cause. The results report identifies what the answering agent actually encountered.

## Check an answer

Open the question's `url` and use the `locator` in its `evidence` list. Each entry identifies a row, section or field and records the passage or selected data fields. For a second source use the entry's `source` key in [sources.json](sources.json). The source register gives the URL, method, UTC read time and SHA-256 of the retained capture. For Hearth reads the hash covers the JSON response envelope, including its fetch time. For downloaded data it covers the file bytes. For the two independent Chrome reads it covers the rendered body text.

- **Benchmarks.** TechEmpower Round 23, physical hardware, Fortunes displays separate rows for `fastapi` and `fastapi-uvicorn`. The public Hearth read returned a page saying the app had no data. A clean headless Chrome page showed the rows after a 25-second wait. The SWE-bench questions name the submission, date and all-scaffolds Verified table.
- **Local observations.** In the Labor Department workbook filter by county FIPS and study year before reading the age and care-setting column. The questions use the workbook's weekly median. The original request for a monthly average is a different statistic. For CVS use the November 26 row in the requested department. Its page qualifies the posted Thanksgiving hours as subject to change.
- **Blocked sources.** Costco's public product header gave the pack price and size. For the book, a coauthor supplied a format-specific ISBN and a bibliographic month. The prompts specify that source. The book's paperback and ebook have different ISBNs.
- **Dates.** The November Common Crawl announcement and first entry in its index agreed when checked. The earlier dogfood session saw October. Other rows distinguish dates such as the declaration, ex-dividend and payment dates for the same quarterly dividend.
- **Corroboration.** Each of the seven two-source questions asks for one fact, the event date or reporting period, and two cited records. The answerer sees only that request and the current time. The PR 124 source-bound grader receives the frozen property, a dated verified answer, and matching evidence blocks. Both named publishers must be represented for the case to reach the grader. FederalRegister.gov and GovInfo publish the same underlying document. Microsoft IR and The Motley Fool transcribe the same call. Agreement here means agreement of the two published records.

[Questions and evidence](questions.jsonl) · [Candidate dispositions](candidates.md) · [Measured results](results.md)

## Run

Use this checkout's synced environment, the existing shared live-search lock, and a fresh scratch output directory for each invocation. Set `TARGET` to the checkout being measured, `LOCK_RUNNER` to the supplied lock wrapper, and `OUT` to a new path. Public browsing, the machine policy, the agent and grading model, the eight-turn limit, the pause between questions and the two blind grading passes match PR 124. An answer without a Hearth tool call is ineligible. Stable facts use the same fact grader, even when the answer came from a different public source.

```sh
.venv/bin/python evals/tools/real_tasks.py --hard \
  --checkout "$TARGET" --out "$OUT" --lock-runner "$LOCK_RUNNER"
```

Add `--noise` for the fixed [20-question subset](noise-20.txt). Run it twice in separate fresh directories. A new home isolates each run's daemon, cache and browser. Run `--show path/to/run.json` offline to print a saved summary. Add `--compare path/to/previous/run.json` for per-question changes. The script reports definition changes as unpaired. Use the accepted cost field from the CLI as a usage estimate.

Each JSONL row uses the PR 124 schema with an additional `cause`, `origin` and evidence list. The two-source rows use PR 124's source-bound `moving` path even though the underlying events are historical. They store `verified_answer`, `property` and `required_publishers`. For a new case, verify the requested observation independently before adding it. Bound a snapshot-only observation by a date in the question and an expiry. A new or reverified definition changes its comparison hash. A full run skips expired rows. Five short-lived snapshots expire November 29–30, 2026, leaving 58 questions eligible on December 1. The measured repeat list first needs renewal on November 30 because it includes the CVS pharmacy holiday row. Replacing a question creates a new repeat series. Earlier results remain available for the unchanged IDs.

To reproduce the published numbers, including the independent input and output token means, the combined cost of answering and grading, and both directions of the repeat comparison, run the following command from the checkout root.

```sh
.venv/bin/python evals/tools/hard_tasks_report.py \
  evals/hard-tasks/baseline.json evals/hard-tasks/repeat-a.json evals/hard-tasks/repeat-b.json
```

This report checks revision, models, grading protocol, panel digest, ordered IDs, causes and individual definition hashes before comparing runs.
