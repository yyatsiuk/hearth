# Benchmarks

Each section gives the measurement date, method and comparison. Builds are identified by
date and use version 0.1.0. Figures quoted elsewhere refer to the results here unless they
name a different build. The [README](../README.md#benchmarks) compares public answers, tool-list costs, development questions and article extraction.

## Answers to public questions (2026-11-29 and 2026-11-30)

**Question.** Does hearth help a model answer questions it was not built or tuned on, compared
with the tools an agent already has?

**Questions.** 150, sampled with seed 20261129 from three public sets written by others:

| Set | Source | Sampled | Pool |
|---|---|---:|---|
| SimpleQA | OpenAI's 4,326 short factual questions | 60 | 3,326, leaving out the first 1,000 in hashed order and every question used earlier in hearth's development |
| SealQA (Seal-Hard) | `vtllms/sealqa`, 254 questions whose search results conflict or mislead | 45 | the 190 marked never-changing or slow-changing; fast-changing ones are left out because their gold answers go stale |
| FRAMES | `google/frames-benchmark`, 824 multi-step questions over Wikipedia | 45 | all 824 |

A core of 50 (the first 20, 15 and 15 of each set in sampled order) was answered by every
arm; the other 100 by the arms without a credit limit.

**Arms.** One toolset each, nothing else allowed:

| Arm | Tools |
|---|---|
| hearth | every tool of the hearth MCP server (2026-11-29 build), public reads only, no paid fallback, no signed-in browser |
| Claude Code built-in | WebSearch and WebFetch |
| Free toolset | `mcp-server-fetch` and `duckduckgo-mcp-server` |
| Tavily | `tavily-mcp` 0.2.22, search and extract, on a free-plan key: its remaining credits covered the core 50 only |
| No tools | the model alone |

Firecrawl's hosted server was also run without a key; it answered its first 21 questions and
then refused at its daily keyless limit, so it is not a result.

**Method.** The protocol was written down before the first run. Same answering model for
every arm (Claude Sonnet 5.5 in Claude Code's print mode), same system prompt, at most eight
turns, arm order rotated per question. A model without tools graded each answer with the
SimpleQA rubric (CORRECT, INCORRECT or NOT_ATTEMPTED) from the question, the gold answer and
the prediction, without seeing the arm. "Better than" was to be claimed only when a paired
two-sided sign test gave p < 0.05.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="../assets/public-questions-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="../assets/public-questions-light.svg">
    <img src="../assets/public-questions-light.svg" width="540" alt="Answers out of 150, in order: correct, wrong, no answer. hearth 127, 21, 2. Claude Code built-in 127, 21, 2. DuckDuckGo + fetch 111, 8, 31. No tools 93, 27, 30.">
  </picture>
</p>

**Result (run 1, the protocol run):**

| Arm | Questions | Correct | Wrong | No answer | Tool calls a question | Median seconds |
|---|---:|---:|---:|---:|---:|---:|
| hearth | 150 | 127 | 21 | 2 | 1.69 | 10.1 |
| Claude Code built-in | 150 | 127 | 21 | 2 | 2.12 | 10.5 |
| Free toolset | 150 | 111 | 8 | 31 | 5.51 | 10.4 |
| No tools | 150 | 93 | 27 | 30 | 0 | 2.5 |
| Tavily | 50 | 45 | 4 | 1 | 1.38 | 7.5 |

- **hearth and built-in: level.** 7 questions only hearth got right, 7 only built-in (p = 1.0).
- **hearth and Tavily: level.** 45 each on the core 50, the same outcome on every question.
  One run only: the free credits ran out.
- **hearth and the free toolset: hearth ahead.** 21 hearth-only to 5 free-only (p = 0.002).
  All 21 hearth-only wins are the free toolset giving no answer (12 out of turns, 9 "not found").
- Per set (hearth / built-in / free toolset / no tools): SimpleQA 54 / 56 / 46 / 35 of 60,
  SealQA 32 / 31 / 25 / 24 of 45, FRAMES 41 / 40 / 40 / 34 of 45.

**Movement between runs.** Two more runs of three arms on the core 50: hearth 45, 44, 45;
built-in 46, 44, 44; free toolset 40, 40, 37. A difference smaller than an arm's own spread is
not reported as a difference.

**Speed.** On the core 50 hearth's median was 11.0, 8.3 and 8.4 seconds a question in its
three runs, built-in's 12.0, 10.5 and 11.4, Tavily's 7.5 (one run).

**2026-11-30 build.** On the same 150
questions with all tools, hearth scored 131 correct, 18 wrong, 1 no answer. Paired with the
protocol run of the earlier build: 7 to 3 (p = 0.34), so accuracy is unchanged; against
built-in's run 1: 9 to 5 (p = 0.42), level. The README quotes the protocol run.

**Limits.** One machine and one home connection over an evening and a morning. The
answering model and the built-in tools come from the same vendor. The model alone scores 93
of 150, so tools decide about a third of the questions. Exa, Brave, Perplexity and SerpApi
were not run (no key). The eight-turn limit decides most of the free toolset's losses.

**Repeat.** Recount the tables offline with the first command. To rebuild the 150 questions,
choose a directory outside the checkout. The dry run checks the sample and each arm's
prerequisites.

```sh
uv run --frozen python evals/neutral/analyze.py
export HEARTH_EVALS_DIR="$(mktemp -d)"
uv run --script evals/neutral/fetch_questions.py
uv run --frozen python evals/neutral/neutral_eval.py --dry-run --limit-arm tavily=50 --limit-arm firecrawl=50
```

A live run needs an authenticated Claude Code CLI, Docker running SearXNG for hearth search,
and `uvx` for the free toolset. The optional Tavily arm also needs `npx` and a key supplied
by file path. A live run tests your installed build. The published runs used builds outside this tree.
Run the core first, then resume with the four unrestricted arms. To run just those four,
use the second command with a fresh output.

```sh
uv run --frozen python evals/neutral/neutral_eval.py --core --tavily-key-file /path/to/key --out "$HEARTH_EVALS_DIR/neutral/run1.csv"
uv run --frozen python evals/neutral/neutral_eval.py --arms hearth builtin oss none --out "$HEARTH_EVALS_DIR/neutral/run1.csv"
```

Claude Code reported $25.40 in answering-model usage for the original run including the
keyless trial, plus $6.31 and $6.09 for the two core repeats. Grading and search-provider
credits are additional. The kit gives the build, repeat and comparison commands.
[Benchmark kit](../evals/neutral/README.md)

Rebuild this section's chart and the README's tool-list chart from the
[source rows](../evals/neutral/readme-charts.toml) with `python evals/neutral/readme_chart.py`.

## Cost of the tool list (2026-11-30)

**Question.** How many input tokens does a turn cost with a tool set loaded and no tool called?

**Method.** One turn in Claude Code's print mode (Claude Sonnet 5.5), with only the server
under test in `--mcp-config` and `--strict-mcp-config`, a system prompt asking for the word
OK and no tool call; the count is the input, cache-creation and cache-read tokens of the
turn's result event. The same turn with no server cost 590 tokens.

| Tool list | Tokens a turn | The list's own share |
|---|---:|---:|
| hearth `core` (default, 5 tools) | 2,980 | 2,390 |
| hearth `small` (4) | 2,733 | 2,143 |
| hearth `research` (6) | 3,319 | 2,729 |
| hearth `all` (15) | 6,052 | 5,462 |
| Tavily (`tavily-mcp` 0.2.22) | 3,819 | 3,229 |

The table uses the same 590-token baseline for every tool list. For `core` and `research`,
the total is the list's measured share plus that baseline. The lists were measured before
`unlock` joined `core`, `research` and `all` on 2026-12-10; its definition adds 516
characters of JSON to each and has not been measured in tokens.

**Repeat.** The first command recounts the recorded measurements offline. The second
uses an authenticated Claude Code CLI, the selected hearth executable and one model turn
per list plus one no-server turn. Include Tavily with `--sets core small research all tavily`
and `--tavily-key-file /path/to/key` (`npx` required). Each live run measures its own
baseline. [Historical builds and raw totals](../evals/neutral/README.md#measure-the-cost-of-a-tool-list)

```sh
uv run --frozen python evals/neutral/fixed_cost.py --recorded
uv run --frozen python evals/neutral/fixed_cost.py --sets core small research all
```

## Official statistics tasks (2026-11-30)

**Question.** Can an agent get figures straight from statistics offices and central agencies?

**Tasks.** Twelve, each naming the publisher and the series: FAOSTAT coffee exports, World
Bank GDP per capita, Eurostat unemployment, UN World Population Prospects, US BLS
unemployment, US BEA GDP growth, US EIA gasoline prices, WHO and UNICEF measles
vaccination coverage, UN IGME infant mortality, OECD hours worked, IMF World Economic
Outlook inflation, and FAOSTAT wheat production.

**Method.** One Claude Sonnet agent per run worked the twelve tasks in sequence, with only
the hearth command line (installed build of 2026-11-30, public reads, paid fallback off) or
only Claude Code's WebSearch and WebFetch, and wrote a ledger of every call. Each task was
scored from the ledgers with one rule: answered (from the named publisher, one source or
confirmed by a second), partial, or failed.

| | Answered | Partial | Failed | Calls |
|---|---:|---:|---:|---:|
| hearth | 10 | 1 | 1 | 40 |
| Claude Code built-in | 8 | 3 | 1 | 33 |

hearth's partial answer is the IMF task: the IMF data reply names no edition. Its failure is
FAOSTAT coffee exports: the agent did not find the publisher's readable bulk file. A third
run, whose prompt added one line saying publishers often offer data files, answered 11; it is
not like for like and is not quoted.

**Repeat.** The task text and ledgers are not in this repository.

## Reader eval suite (2026-11-19)

`evals/cases/` holds 138 public pages today: 117 a reader should read and 21 it should refuse
(walls, errors, bot checks). The scored run of 2026-11-19 covered the 136 cases that existed
then (115 and 21); two product cases were added later that day. A page passes when every
required passage and structure check is met and none of the listed boilerplate is present.

| Captures | Readable pages with every check passed | Refusals classified correctly |
|---|---|---|
| Stored, captured 2026-11-14 to 2026-11-19 | 113 of 115 | 17 of 21 |
| Live, 2026-11-19 | 109 of 115 | 20 of 21 |

Two stored captures are bad (a timeout and a rate-limited page). Live, two sites rate-limited
the machine, two refused or erred (both reported as such), one page returned a fifth of its
required passages and one thread lost its structure checks. The missed refusals are
bot-protected pages that their sites served in full; the cases still expect a refusal.

```bash
uv run hearth eval capture         # read every case live and store it in ~/.hearth/evals
uv run hearth eval run --offline   # score the stored captures
uv run hearth eval check           # compare with the accepted record, evals/accepted.json
```

Captures are third-party pages and stay out of the repository, so counts can differ where
pages changed. The accepted record holds 128 of the 138 cases.

## Article extraction (2026-11-19)

On Scrapinghub's [article extraction benchmark](https://github.com/scrapinghub/article-extraction-benchmark)
(181 archived news articles, scored by the publisher's own script), hearth scored 90.2% F1,
82.8% precision and 99.1% recall. Trafilatura 2.0.0 scored 95.8% F1 (93.8% precision) and
Readability.js 0.6.0 94.7% (91.4%), from the publisher's saved outputs. hearth has the highest
recall of the three and the lowest precision: the benchmark counts only the article body,
hearth keeps comments, captions, headlines and bylines on purpose, and it still lets some
boilerplate through. Part of this corpus was used to develop the extraction rules.

The Google Chrome 158 run on 2026-11-19 measured 90.18% F1, 82.75% precision and 99.07% recall.

**Repeat.** The commands are in the "Reproduce" section of
[independent-articles.md](../evals/reader-comparison/independent-articles.md). The
predictions contain third-party text and stay out of the repository.

## Known-item search (2026-11-19)

For the 48 queries in `evals/search/cases.yaml`, 12 of them long-tail (error strings,
single-author blogs, small project sites), the right site was in the first five results for
all 48 (the first ten for four non-English queries), at a median of 1.7 s a search. Results
depend on which engines answer from your network.

```bash
uv run python evals/tools/search_eval.py --backend hearth
```

## Past-week search page reads (2026-12-05)

Three public searches requested six results each. They ran one at a
time in one fresh daemon home, at least 33 seconds between starts, with paid fallback
and browser recovery disabled. Each search started ten page tasks within 4 ms of the
read stage. All thirty took the browser route. Times below run from the first batch
submission through cancellation cleanup and exclude the search engines.

| Query topic | Pages attempted | Reached site work | Successful reads | Confirmed / dropped by date | Shown as unread | Read stage |
|---|---:|---:|---:|---:|---:|---:|
| Kernel release | 10 | 5 | 0 | 0 / 0 | 6 | 12.11 s |
| Database release | 10 | 8 | 2 | 1 / 1 | 5 | 10.35 s |
| Space mission | 10 | 8 | 0 | 0 / 0 | 6 | 10.67 s |

The kernel search reproduced the six unread results. The clock started after ranking.
Chrome took 2.67 s to launch once. Three pages finished navigation in 3.71–4.32 s
from submission and expired during settling or capture. Three expired in browser
setup, two in the reader queue before site work, and two during navigation or its
deadline handling. The longest measured wait at host admission was 0.03 s.

The space search started with Chrome running. Eight pages reached site work, seven
ran out of time during settling or capture, and two spent the allowance in the reader
queue. The ten-second budget includes tab setup, navigation and rendering. In this
sample, expiry at those stages explains the two all-unread replies. All six shown
pages had been attempted in both cases. These measurements do not establish how many
more dated pages a longer allowance or fewer simultaneous tabs would return.

## Research tasks (2026-11-20)

On 64 questions requiring 89 facts from specified public sources, `evidence`, deep search and
supplied-URL reads together supplied every required fact on 24 questions before a round of
changes and 31 after. Deep search alone went from 11 to 23; its median reply grew from 5,081
to 13,631 characters. 33 of the 64 stayed short of at least one fact: `evidence` often
misses the second primary source, many pages carry no publication date, and a large PDF can
need an explicit page window. Tasks, method,
per-source results and the commands: [evals/research/README.md](../evals/research/README.md).

## Results that cannot be fully repeated from the repository

These are kept for the record. Read them with their conditions.

- **Install and first read on one Apple silicon Mac (December 2026).** The Python 3.13
  reader install downloaded about 101 MiB including Python. Files across the tool,
  Python and uv's cache totalled 654 MB. A cold install from local source took about
  4 seconds, excluding the Git clone. The recorded first page took 3.2 seconds with
  the daemon and Chrome starting, and the next uncached page took 1.2 seconds. The
  separate SearXNG image was about 100 MB to download and 272 MB on disk.

- **Four web readers on hearth's own suite (2026-11-17).** On the 106 readable pages all four
  attempted, hearth passed every check on 102, Firecrawl on 72, wigolo on 59 and PageSift on
  48; Firecrawl had the highest passage recall (98.6% against hearth's 97.2%). Median read
  time: hearth 3.0 s, Firecrawl 0.9 s, wigolo 1.1 s, PageSift 0.24 s, recorded under
  different conditions; hearth's reads in that run rendered every page in Chrome, and reading
  over plain HTTP, for hosts where it gives the same text, became the default on 2026-11-18. The pages are hearth's development suite, and the other readers'
  versions, settings and cache state were not pinned. The counts can be recounted from the
  CSV (`uv run python evals/tools/recount_comparison.py evals/reader-comparison/2026-11-17.csv`);
  re-scoring needs the original outputs, which are not in the repository.
  [Conditions](../evals/reader-comparison/README.md)
- **hearth and Claude Code's built-in tools on hearth's graded panels (2026-12-02).** 137
  against 127 of 148: level on the 90 everyday questions (84 and 83), ahead on the 58 hard
  ones (53 and 44; all nine differences favoured hearth, from five original tasks). hearth
  made 240 tool calls against 368 and took 12.0 s a question against 17.5; the built-in
  tools used fewer input tokens (11,588 against 12,895 a question). The panels are hearth's
  home ground and stay out of the repository; the answering model, the grader and the
  built-in tools come from one vendor. [Write-up](evals/builtin-2026-12-02.md)
- **hearth and Tavily on hearth's graded panels (2026-11-23).** 142 against 125 of 153. The
  panels were written during hearth's development and graded by a model; the lead did not
  appear on the public questions above. [Write-up](evals/rivals-2026-11-23.md)
- **Browser recovery (2026-11-20).** The retry in a second browser recovered 23 pages on 11
  hosts, all behind one kind of check, and pages that stayed blocked failed more slowly: the
  90th percentile rose from 18–19 s to 35–39 s. The reader has since been changed to give up
  earlier on a repeated 403 check. [Study](evals/browser-recovery-2026-11-20.md)
- **Priced travel offers (2026-11-20 and 2026-11-23).** On 8 flight and 12 hotel searches the
  travel lookup returned five priced offers every time, and all 100 rows shown matched their
  source cards. A second site agreed on all five offers for 3 of the 8 flight searches and
  none of the hotel searches. In the 2026-11-23 panel all 109 displayed prices matched their
  source cards across 39 lookups; eight unfinished historical flight pages yielded no
  confirmed fare. [2026-11-20](evals/availability-2026-11-20.md) ·
  [2026-11-23](evals/availability-2026-11-23.md) · [Round 3](evals/availability-round3.md)
- **Linux (2026-11-20).** Debian arm64 and emulated amd64 installed from a wheel and from Git
  and passed reader-only setup. Debian arm64 matched all 118 expected passages in a 15-case
  comparison with a Mac; its browser suite still had 33 failures on the measured build,
  including the recovery Chrome's process lookup when Linux truncated the process listing.
  [Results](evals/linux-2026-11-20.md)
