Superseded on 2026-12-10 by [PROTOCOL-3.md](PROTOCOL-3.md). Benchmark 2 is not run as its own benchmark. What carries over is the very-hard dial for each of B1–B7, the hard draw and qualification code, gold checked by two readers with a blind third reader when they disagree, results reported with and without unverified gold, Grok as the second vendor, and the exclusion of benchmark 1's pages from the draw. The hard tier, the built-in web-tool arm and the plan to reuse benchmark 1's frozen runtime do not carry over.

# Capability benchmark 2 protocol: hard pages

**Question.** On pages chosen to be hard to read, does Claude Code answer more questions correctly with hearth than with its built-in web tools? That is the one primary comparison. The tier, row, wrong-answer, shell, repeat and Codex comparisons show where the result holds. Benchmark 1 ([PROTOCOL.md](PROTOCOL.md)) measured random pages and ten tasks per hard row. This benchmark measures only the hard rows, at two levels, with 60 tasks in each row. The protocol is a plan. Benchmark 1's results were known when it was written. Its pilot has not run.

Where this file says nothing about a step, benchmark 1's protocol applies as amended up to 2026-12-10. That covers Grok as the second vendor and the blind third reader for gold.

## Freeze and draw

1. Commit this protocol, the hard draw (`sample.py --design hard`, `qualify_extreme.py`, [DRAW.md](DRAW.md)), the prompt, the grading rules and the benchmark 2 analysis. Record the commit and a SHA-256 digest of the protocol files.
2. Use benchmark 1's frozen runtime unchanged. That means the same `pin.json`, the same hearth source tree, both CLI versions, the models, Codex effort, the shell image and the SearXNG settings. Results from both benchmarks then describe one product version. Verify every pin before each pass. If a pin can no longer be kept, make a new pin before the draw and disclose it.
3. Pilot one task from each of the 14 strata, drawn with the literal seed `pilot-hard`, with the same `--exclude-tasks`. Use the pilot to check the harness on very hard pages and to measure time and usage. Run `calibrate_hard.py` on the pilot draw folder; it prints counts only. A dial may change only before the freeze and only from those counts. Record each change and the counts behind it. Exclude the pilot from every score.
4. On private main, commit the final protocol. Name a Bitcoin block height at least 24 blocks past the tip at commit time. The seed is the last 16 hexadecimal digits of that block's hash as block explorers display it. Record the private push time, the block hash and the block time.
5. Draw with `--design hard`, passing benchmark 1's `tasks.jsonl` to `--exclude-tasks`, so no page benchmark 1 used is drawn again. Benchmark 1's rules for dated snapshots, the candidate log, HTTP 429 pauses and counts of denied hosts apply unchanged.
6. Build and check gold as described below. Freeze and hash the 420-task file in draw order before any scored run.
7. Run the complete frozen schedule. Keep every task, including pages that disappear during the run. Grade, settle disagreements and publish the full result **whatever it shows**.

## Tasks

Seven rows, B1–B7. Each row has two strata of 30 tasks: hard (ordinals 01–30) and very hard (31–60, with `"tier": "very hard"`). That makes 420 tasks. [DRAW.md](DRAW.md) gives every frame and dial.

- **Hard** follows benchmark 1's rule for each row and its families, with two exceptions. B4 reads Wikipedia's longest articles. B7 reads HN stories from the last 730 days. Benchmark 1's B4 frames held only about 43 qualifying pages, and benchmark 1 used 10 of them.
- **Very hard** adds one dial per row:

| Row | Very hard dial |
|---|---|
| B1 | No rendered text in the plain HTML |
| B2 | A PDF of 100+ pages, with the fact on page 51 or later |
| B3 | A CSV row past the first 5,000, or a later visible XLSX sheet |
| B4 | 500,000+ visible characters, with the fact in the last third |
| B5 | A code block starting at character 10,000+ on a page of 20,000+ (lowered from 30,000 and 60,000 at the benchmark 3 pilot, 2026-12-10) |
| B6 | 30 releases newer than the window |
| B7 | A one-to-four-hour video, with the minute starting past 30:00 |

The dials were set from `calibrate_hard.py` counts on benchmark 1's private cache, before any benchmark 2 page was seen. B2 and B5 were lowered and B4 moved to Wikipedia because the first settings could not fill 30 tasks.

Questions, rejections, walls and page-type tags follow benchmark 1. Report the numbers of tasks drawn, qualified, rejected and kept for each stratum.

## Gold

Gold is built as in benchmark 1. A script picks the block. A writer from one vendor, Claude or Grok chosen by the seeded draw, writes the question with all tools disabled. A checker from the other vendor verifies it. Claude Sonnet answers twice with no tools as the memory screen. The overlap test runs against hearth's development panels and evals. Neither task building nor gold uses hearth.

Gold is rechecked within 24 hours before the first scored run and within 24 hours after the last. The readers are Claude and Grok. Benchmark 1's 2026-12-10 amendment applies from the start. Where the two readers disagree on a saved capture, the pinned no-tool Claude Opus reads the same capture blind to the arms, and gold settles when two of the three agree. A task that a check leaves unverified keeps the gold the other check confirmed, or its drawn gold when neither confirmed one. Every result is reported on all tasks and again without those tasks (`analyze --gold-changes`). Both checks run with the second reader held (`refresh check --hold-readers grok`, then `refresh finish`), so every capture is saved and the third reader can read the before check too. In benchmark 1 the before check saved no captures.

## Arms and budget

| Arm | Tasks | Passes |
|---|---|---|
| cc_hearth | all 420 | first pass, plus one repeat on 140 |
| cc_builtin | all 420 | same |
| cc_shell | all 420 | first pass |
| cx_hearth, cx_builtin | first 5 tasks of each stratum in frozen order (70) | first pass, if Codex allows |

The arms, tools, prompt, clean homes, isolation checks and budgets are benchmark 1's: 300 wall seconds, 25 Claude turns and 25 Codex model requests. Very hard pages get the same budget, so a budget hit is part of what is measured. Record cap hits for each arm and stratum.

The repeat runs the Claude pair on a later day, on the first 10 tasks of each stratum in frozen order. That is 140 tasks.

The Codex pair runs only after benchmark 1's held Codex arms finish, and only within the Codex subscription's weekly limit. It never delays a Claude arm. If it cannot run, the report says it did not run.

The first pass is 1,260 Claude runs, plus 280 repeat runs and up to 140 Codex runs. Arm order, rotation, spacing, pacing and the INVALID rules follow benchmark 1. Pace the passes across nights to stay within the weekly Claude allowance, and report the projection and actual usage.

## Grading

Grading follows benchmark 1. B3 and B6 use script comparison, and B5 hashes the fenced block. Every other answer goes to Claude and Grok, each with no tools, under the SimpleQA rubric. Disagreements go to the shuffled blind queue. While the maintainer is away, tool-free Claude Opus adjudicates; the maintainer can adjudicate on return. Grades exist only for the frozen tasks after reconciliation. Publish the agreement rate, the adjudicated cases and the primary result counted both ways.

## Analysis

Only the first pass enters the paired tests. For the same tasks, count the tasks where only the left arm was correct and those where only the right arm was. Apply the exact two-sided binomial sign test to that split, with p < 0.05. Each task counts once.

**Primary.** cc_hearth against cc_builtin on all 420 tasks.

**Repeat.** The repeat points the other way if its difference over the 140 repeat tasks has the opposite sign to the first pass's difference over those same tasks. If it does, the README says "level" whatever the primary test says. A tie does not count as a reversal.

**Secondary, descriptive.** Each uses the same test and is reported with p and counts:

- the Claude pair on the hard tier (210) and on the very hard tier (210)
- the Claude pair in each row (60) and in each row and tier (30)
- the Claude pair's wrong answers over all 420
- cc_hearth against cc_shell over all 420
- the Codex pair on its 70 tasks, if it ran

Show all arms, both one-sided counts, and a 95% Wilson interval for each arm's correct share. Cost on tasks both arms answered correctly, totals without recovery-route tasks and without adapter-host tasks, failure classes and telemetry gaps all follow benchmark 1. The analysis for benchmark 2 is committed before the draw.

**Power.** The exact-test planning numbers below assume hearth-only and built-in-only discordant rates. A hearth-only rate of 10% against 3% gives about 98% power on 420 tasks and 77% on one tier of 210. At 10% against 5%, power is 73% on 420 tasks and 39% on 210. A row of 60 has about 50% power even at 15% against 3%, and a row-and-tier cell of 30 has 15%. These are planning assumptions.

### Predictions written before the draw

| Row | Hard | Very hard |
|---|---|---|
| B1 JavaScript | hearth ahead by a wide margin | hearth ahead by a wide margin |
| B2 PDF | hearth ahead | hearth ahead by a wide margin |
| B3 Data files | hearth ahead | hearth ahead by a wide margin |
| B4 Long Wikipedia articles | hearth ahead | hearth ahead by a wide margin |
| B5 Exact code | level or hearth ahead | hearth ahead |
| B6 Releases | hearth ahead | hearth ahead by a wide margin |
| B7 Captions | hearth ahead by a wide margin | hearth ahead by a wide margin |
| Shell | close to hearth on B2, B3 and B6; behind on B1 and B7 | further behind on B4 and B7 |

On the primary comparison we predict hearth ahead, and further ahead on the very hard tier than on the hard tier.

### Publication wording

The README's Benchmarks section shows benchmark 1's headline. Next to it is one benchmark 2 panel: the Claude pair's correct counts on the hard tier and on the very hard tier, by row, with the shell counts. A method note gives 420 tasks, the two tiers, the exclusion of benchmark 1's pages, the repeat, and whether the Codex pair ran. The note is the same for wins, losses and ties. The full result goes in `docs/BENCHMARKS.md`. Its wording table is benchmark 1's, with "pages drawn to be hard to read" in place of "random pages". Rows are named by type and tier, with their counts. The report carries no claim about random pages.

## Limits to publish, in order

1. We chose the seven row types and the dials. A hard page here is hard in a way we chose. Readers should not take it as a sample of the web.
2. The dials were set from benchmark 1's cache, before this draw. B4 reads only English Wikipedia.
3. Thirty tasks per row and tier show only large gaps.
4. Run on one machine and one home connection, on the dates recorded.
5. The Claude agents, one grader, the gold writer and the third reader share a vendor. Grok, through the owner's Grok Build CLI, is the second vendor. That CLI still passes the owner's Cursor user rules and Cursor's built-in skills to the model.
6. Gold that a check left unverified is reported both ways.
7. The Codex pair covers 70 tasks or none.
8. Publish the prompt, budgets, predictions, dial changes and observed cost. The private protocol commitment has no public timestamp.
