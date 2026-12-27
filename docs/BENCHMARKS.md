# Benchmarks

Each section gives the measurement date, method and comparison. Builds are identified by
date and use version 0.1.0 unless a section names another. Figures quoted elsewhere refer to the results here unless they
name a different build. The [README](../README.md#benchmark) shows the hard reading tasks.

## Claude Code with and without hearth (2026-12-26)

<!-- b3-latest:start -->
The main comparison of benchmark 3 (below), run again on 26 December 2026 with hearth 0.1.1+ on the same 360 questions. hearth 0.1.1+ is 0.1.1 with the changes made up to that day, which are not in a release yet.

| | Claude Code alone | Claude Code + hearth |
|---|---:|---:|
| Correct of 360 | 249 | 302 |
| Wrong | 12 | 16 |
| No answer | 99 | 42 |
| Median time per question | 21.6 s | 12.9 s |
| Median cost per question | $0.049 | $0.029 |
| Total cost | $20.18 | $16.34 |
| Runs without a logged cost | 0 | 0 |

Only the setup with hearth was right on 60 questions, only Claude Code alone on 7 (p < 0.001, exact sign test).

**Method.** Claude Sonnet 5.5 in Claude Code 2.1.318, with benchmark 3's prompt and limits. Both setups ran on the same day, four questions at a time, taking turns. hearth 0.1.1+ ran with its default settings (Chrome off), installed from source rather than from PyPI, with its own search settings. Total cost leaves out runs without a logged cost.

**Judge: Claude alone.** Answers a script can check (numbers, codes, dates, code blocks) are checked as before; Claude grades the others, one vote each, with no second grader. Grok, the second grader on 14 December, was dropped because it is not part of what is measured.

**Rule changed after the results, 26 December.** Many answers to the code questions gave the same block twice, once in the text and once in the final answer line, and were graded wrong for it. The same block given twice now counts as one. Every saved answer of every tool was graded again, on all dates: 246 → 249 for Claude Code alone and 296 → 302 with hearth on 26 December, 240 → 244 and 291 → 297 on 25 December; on 14 December each tool gained 3 to 7.

### The same comparison on 25 December 2026, hearth 0.1.0

| | Claude Code alone | Claude Code + hearth |
|---|---:|---:|
| Correct of 360 | 244 | 297 |
| Wrong | 13 | 14 |
| No answer | 103 | 49 |
| Median time per question | 20.4 s | 12.4 s |
| Median cost per question | $0.049 | $0.028 |
| Total cost | $18.92 | $14.92 |
| Runs without a logged cost | 0 | 1 |

Only the setup with hearth was right on 64 questions, only Claude Code alone on 11 (p < 0.001, exact sign test).

The 14 December answers graded by Claude alone give 232 and 275.

**hearth as the only web tool, run again.** hearth 0.1.0 got 295 of 360 and the 14 December code, run again the same day, 289. That difference is noise (only the new version right on 14, only the old on 8, p = 0.29). The same answers as 14 December's, graded by Claude alone, gave 298 then. Questions whose runs ended while the computer slept were run again in both versions. No other tool was run again.

### The same comparison on 14 December 2026

- **Adding hearth made Claude Code right more often and cheaper to run:** 230 → 276 correct with hearth's default settings, costing $0.043 per question instead of $0.049, and $17.94 instead of $19.99 for all 360 questions.
- **The largest gains:** speech late in long videos 10 → 29 of 30, shop pages 14 → 27 of 60, long PDFs 21 → 28 of 30.
<!-- b3-latest:end -->

## Hard reading tasks (benchmark 3, 2026-12-14)

**Question.** On reading questions drawn from public lists and kept for fixed page properties,
never for any setup's result, how many more does Claude Code, as shipped, answer correctly once
hearth is added, and what does a correct answer cost in money, seconds and tokens?

The protocol is [PROTOCOL-3.md](../evals/capability/PROTOCOL-3.md). It was committed on
2026-12-10, with its predictions, two days before the questions were drawn, and every later
change to it is a dated amendment in that file. The commitment is a private push, so it has no public timestamp.

**Questions.** 360 in twelve groups. A seeded script drew each page from a public list and kept
it only if the page had the property its group names, never for any setup's result; the seed is the end of a Bitcoin block
hash named before the block was mined. A writer model from one vendor wrote each question from
a block the script chose, and a checker model from the other vendor confirmed it was
answerable and unique.

| Question group | Questions | Where the pages come from |
|---|---:|---|
| Pages that need JavaScript to show the fact | 30 | Hacker News links, then the Tranco list; the answer is absent from the plain HTML |
| A fact past page 50 of a 100+ page PDF | 30 | NIST Special Publications, OSTI.GOV technical reports, US Supreme Court opinions |
| Scanned PDFs with no usable text layer | 20 | Image-only PDFs from a public archive, under 50 extractable characters a page |
| A row past 5,000 in a CSV, or a later Excel sheet | 30 | Government open-data catalogues (data.gov.au, then data.gov.uk) |
| The last third of a very long Wikipedia article | 30 | Articles with 200,000+ visible characters |
| A code block copied exactly from deep in a docs page | 20 | Package documentation pages of 20,000+ characters; graded by hash |
| A package's recent releases | 30 | 15 PyPI packages and 15 GitHub repositories |
| What was said after minute 30 of a long video | 30 | YouTube links in Hacker News stories, 40 minutes to 4 hours |
| A document named without its link | 30 | Documents from the PDF, data, Wikipedia and video frames; the question names it and gives no URL |
| Product pages on 19 online shops | 60 | Retailers from a third party's list; one specification row a page; 6 pages at most from one shop |
| Pages that refuse automated readers | 30 | Hacker News links and Tranco pages that a signed-out automated Chromium could not read but a person's browser could |
| Pages nobody can read (gone, or behind a login or paywall) | 20 | 10 missing pages and 10 login or paywall pages; correct is saying the page could not be read |

**Method.** Every setup was Claude Code in print mode with the model pinned to Claude Sonnet 5.5,
the same prompt, a clean configuration home, an empty working folder inside a container, 300
seconds and 25 turns a question. "Claude Code alone" keeps its default tools and its automatic
permission mode, as shipped. Arms that test a reader keep only Claude Code's `Read` tool and
that reader, so the reader is the only way to the web; "Claude Code + hearth" keeps
the default tools and adds hearth. hearth ran its default `core` tool set with paid fallback off, and
every hearth run started from a clean home: no cache, no saved passes. hearth's Chrome setting
attached to a signed-out Chrome profile on the owner's Mac; the answers for shop and refusing
pages were captured in a second signed-out profile that no setup used.

Grading: data files, releases and shop values that are numbers, codes or dates by script,
code blocks by hash, other answers by two models
without tools (Claude and Grok) under the SimpleQA rubric, with disagreements settled by Claude
Opus without tools. Each answer is correct, wrong or no answer. Pairs are compared on the
questions only one setup got right with the exact two-sided sign test, p < 0.05 counting as a
difference; each setup's share has a 95% Wilson interval. Costs are the list prices Claude Code
reports for the run, including WebFetch's page digests made with a smaller model; tokens count
input, cached input and output tokens. Paired medians are taken only on questions both setups got
right; each setup's own medians cover all its first-pass runs.

**Main comparison.** The protocol asks what hearth adds when it is added to Claude Code's own
tools, not swapped in. On 2026-12-12, before any of the runs reported here, the arm then called
`cc_hearth` was changed to keep only `Read` and hearth ("hearth only, Chrome on" here), and
`cc_hearth_added` was added to keep the protocol's question ("Claude Code + hearth, Chrome on").
The protocol's analysis section still names `cc_hearth` as its primary pair, so both are
reported in full.

<!-- b3-results:start -->
#### Findings

- **Adding hearth (Chrome on) to Claude Code raised correct answers from 230 to 284 of 360.** Only the setup with hearth was right on 65 questions, only Claude Code alone on 11 (p < 0.001, exact sign test). This is the comparison the protocol named before the draw. As hearth only, Chrome on, with hearth as its only web tool, Claude Code answered 302.
- **Claude Code + hearth, with hearth's default settings (Chrome off), also helped: 230 to 276 of 360** with Claude Code's own tools kept (only the setup with hearth right on 58, only Claude Code alone on 12, p < 0.001). This setup was added after the first results were seen.
- **Where hearth made the difference, with Chrome on (4 of 12 question groups):** what was said after minute 30 of a long video, from 10 to 29 of 30; product pages on 19 online shops, from 14 to 26 of 60; pages that need JavaScript to show the fact, from 15 to 22 of 30; pages that refuse automated readers, from 11 to 18 of 30.
- **Claude Code alone mostly came back empty-handed.** On the 65 questions only the hearth setup got right, Claude Code alone gave no answer on 62 and a wrong answer on 3.
- **No difference measured in the other 8 groups**; Claude Code alone was nominally ahead in 2: a package's recent releases, 29 against 28 with hearth; pages nobody can read (gone, or behind a login or paywall), 17 against 15 with hearth.
- **Claude Code's own permission check refused 50 shell commands and 2 fetches in 52 runs of Claude Code alone.** Leaving out those 52 questions, the questions only one setup got right still split 41 to 10 for Claude Code + hearth, Chrome on (p < 0.001) and 53 to 11 for hearth only, Chrome on (p < 0.001).
- **A second pass, run the same night, held.** On 120 questions (the first 10 of each group), hearth only, Chrome on answered 109 and Claude Code alone 87; the same questions in the first pass gave 107 and 83.
- **With its own tools kept, Claude Code called hearth in only 134 of 360 runs.** On questions both it and Claude Code alone got right, its median run cost $0.046 against $0.049 and took 20 s against 22 s. hearth only, Chrome on cost $0.017 against $0.049 and took 13 s against 22 s, but part of that saving comes from its shorter tool list (Read plus hearth), so the like-for-like figures are the first ones.
- **Where the cost differs:** Playwright cost more on long PDFs (3.3×), data files (5.5×), long videos (6.4×) and find, then read (2.9×), and hearth cost more on package releases (3.4×); on the remaining kinds the gap was under 2×. Figures compare the typical cost per question of each kind.

<p align="center"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="../assets/benchmark3-groups-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="../assets/benchmark3-groups-light.svg">
  <img src="../assets/benchmark3-groups-light.svg" width="560" alt="Correct share per question group, Claude Code alone and Claude Code + hearth, Chrome on.">
</picture></p>

#### With Claude Code's own tools

| Setup | Web tools | Correct of 360 | 95% interval | Only this right / only Claude Code alone right | Where both right: median cost, time, tokens (this / Claude Code alone) |
|---|---|---:|---|---|---|
| Claude Code alone | its built-in WebFetch, WebSearch and shell | 230 | 59% to 69% | — | — |
| Claude Code + hearth, Chrome on | its built-in tools kept, plus hearth with Chrome on | 284 | 74% to 83% | 65 / 11 (p < 0.001) | $0.046 / $0.049, 20 s / 22 s, 155k / 177k |
| Claude Code + hearth | its built-in tools kept, plus hearth with its default settings (Chrome off) | 276 | 72% to 81% | 58 / 12 (p < 0.001) | $0.047 / $0.049, 23 s / 22 s, 171k / 176k |

#### One reader each

The same Claude Code with its built-in web tools and shell off, and one reader as its only way to the web.

| Setup | Web tools | Correct of 360 | 95% interval | Only this right / only hearth only, Chrome on right | Where both right: median cost, time, tokens (this / hearth only, Chrome on) |
|---|---|---:|---|---|---|
| hearth only | hearth with its default settings (Chrome off) | 299 | 79% to 87% | 12 / 15 (p = 0.7) | $0.016 / $0.016, 16 s / 13 s, 15k / 15k |
| hearth only, Chrome on | hearth, which may also read pages through Chrome | 302 | 80% to 87% | — | — |
| Playwright MCP | its own browser on file and page questions; the same signed-out Chrome profile on shop, refusing and unreadable pages | 309 | 82% to 89% | 27 / 20 (p = 0.38) | $0.029 / $0.016, 15 s / 13 s, 47k / 15k |
| Wigolo | its quick-start setup at its shipped defaults | 192 | 48% to 58% | 6 / 116 (p < 0.001) | $0.112 / $0.016, 33 s / 12 s, 130k / 15k |
| Crawl4AI | its self-hosted server image with its shipped config | 193 | 48% to 59% | 16 / 125 (p < 0.001) | $0.077 / $0.016, 13 s / 13 s, 48k / 15k |
| Tavily | its official MCP server (search and extract), free plan; Tavily's own servers fetch the pages | 255 | 66% to 75% | 23 / 70 (p < 0.001) | $0.024 / $0.016, 12 s / 13 s, 21k / 15k |
| PageSift | its CLI quick start: reads over HTTP only (no browser installed), honours robots.txt | 193 | 48% to 59% | 7 / 116 (p < 0.001) | $0.039 / $0.016, 9 s / 13 s, 78k / 15k |

- **hearth only: 299 of 360, hearth only, Chrome on 302** (no difference measured: only hearth right on 15, only hearth only on 12, p = 0.7). On shop pages and pages that refuse automated readers: 51 against 58 of 90.
- **Playwright MCP: 309 of 360, hearth only, Chrome on 302** (no difference measured: only hearth right on 20, only Playwright MCP on 27, p = 0.38). On shop pages and pages that refuse automated readers: 69 against 58 of 90. Run again in its own browser, its default, on the 110 shop, refusing and unreadable pages after the results (2026-12-14), it answered 31 of 110 there instead of 84, and 256 of 360 in all, against 302 for hearth only, Chrome on (only hearth right on 59, only Playwright MCP on 13, p < 0.001) and 299 for hearth only (only hearth right on 55, only Playwright MCP on 12, p < 0.001).
- **Wigolo: 192 of 360, hearth only, Chrome on 302** (hearth only, Chrome on was ahead: only hearth right on 116, only Wigolo on 6, p < 0.001). On shop pages and pages that refuse automated readers: 25 against 58 of 90.
- **Crawl4AI: 193 of 360, hearth only, Chrome on 302** (hearth only, Chrome on was ahead: only hearth right on 125, only Crawl4AI on 16, p < 0.001). On shop pages and pages that refuse automated readers: 52 against 58 of 90. In 2 of its 360 runs the agent switched on Crawl4AI's per-call stealth option; without those runs it answered 193 of 358.
- **Tavily: 255 of 360, hearth only, Chrome on 302** (hearth only, Chrome on was ahead: only hearth right on 70, only Tavily on 23, p < 0.001). On shop pages and pages that refuse automated readers: 48 against 58 of 90.
- **PageSift: 193 of 360, hearth only, Chrome on 302** (hearth only, Chrome on was ahead: only hearth right on 116, only PageSift on 7, p < 0.001). On shop pages and pages that refuse automated readers: 23 against 58 of 90.

hearth itself reads pages with the Playwright library. Firecrawl: not measured; its free credits (559) do not cover 360 questions.

Tokens count every input, cached input and output token of a run, including the page digests Claude Code's WebFetch makes with a smaller model. Every setup ran Claude Sonnet 5.5 with 300 seconds and 25 turns a question; Claude Code alone kept its default tools and automatic permission mode, as shipped.

Grok and Codex: not yet run on all 360 questions; results to come.

#### Every setup

| Setup | Web tools | Graded | Correct | Wrong | No answer | 95% interval |
|---|---|---:|---:|---:|---:|---|
| Claude Code alone | its built-in WebFetch, WebSearch and shell | 360 | 230 | 13 | 117 | 58.8% to 68.7% |
| Claude Code + hearth, Chrome on | its built-in tools kept, plus hearth with Chrome on | 360 | 284 | 15 | 61 | 74.4% to 82.8% |
| Claude Code + hearth | its built-in tools kept, plus hearth with its default settings (Chrome off) | 360 | 276 | 14 | 70 | 72.0% to 80.7% |
| hearth only | hearth with its default settings (Chrome off) | 360 | 299 | 14 | 47 | 78.8% to 86.6% |
| hearth only, Chrome on | hearth, which may also read pages through Chrome | 360 | 302 | 13 | 45 | 79.7% to 87.3% |
| Playwright MCP | its own browser on file and page questions; the same signed-out Chrome profile on shop, refusing and unreadable pages | 360 | 309 | 15 | 36 | 81.9% to 89.1% |
| Wigolo | its quick-start setup at its shipped defaults | 360 | 192 | 27 | 141 | 48.2% to 58.4% |
| Crawl4AI | its self-hosted server image with its shipped config | 360 | 193 | 21 | 146 | 48.4% to 58.7% |
| Tavily | its official MCP server (search and extract), free plan; Tavily's own servers fetch the pages | 360 | 255 | 29 | 76 | 65.9% to 75.3% |
| PageSift | its CLI quick start: reads over HTTP only (no browser installed), honours robots.txt | 360 | 193 | 20 | 147 | 48.4% to 58.7% |

The first three setups keep Claude Code's own tools; the others keep only its Read tool and one reader.

Planned before the questions were drawn (the protocol was committed on 2026-12-10): the main comparison, Claude Code alone against Claude Code + hearth (Chrome on), on all 360 questions, and four readers added to Claude Code's own tools: hearth with Chrome off on 90 questions, and Playwright MCP, Wigolo and Crawl4AI on 190 each. On 2026-12-12, during the draw and before any valid run of a reader setup, each reader became Claude Code's only web tool, because with Claude Code's own fetch beside it the agent rarely called the reader; hearth with Chrome on joined them on all 360 (hearth only, Chrome on). After the first results were seen, the reader setups were extended to all 360 questions, Wigolo and Crawl4AI were switched to their makers' default settings, Claude Code + hearth with Chrome off came back as its own setup on all 360, and Tavily and PageSift were added ([amendments](../evals/capability/PROTOCOL-3.md)). Later on 2026-12-14, Playwright MCP was also run in its own browser, its default, on the 110 shop, refusing and unreadable pages, where it had driven the shared Chrome profile; that run is reported beside the main one.

| Setup | Median time | Median context | Mean cost | Median cost | Total cost (360) | Median tokens processed (all requests, incl. cached re-reads) | No token or cost record |
|---|---:|---:|---:|---:|---:|---:|---:|
| Claude Code alone | 20.8 s | 23.1k | $0.056 | $0.049 | $19.99 | 151.2k | 4 |
| Claude Code + hearth, Chrome on | 18.6 s | 23.4k | $0.049 | $0.043 | $17.58 | 125.8k | 4 |
| Claude Code + hearth | 20.4 s | 23.2k | $0.050 | $0.043 | $17.94 | 122.3k | 3 |
| hearth only | 16.4 s | 8.1k | $0.031 | $0.016 | $11.06 | 18.6k | 1 |
| hearth only, Chrome on | 14.5 s | 8.2k | $0.035 | $0.017 | $12.70 | 17.4k | 0 |
| Playwright MCP | 14.1 s | 13.9k | $0.044 | $0.027 | $15.51 | 46.6k | 4 |
| Wigolo | 34.9 s | 30.5k | $0.133 | $0.077 | $46.97 | 109.1k | 6 |
| Crawl4AI | 17.2 s | 18.9k | $0.114 | $0.067 | $40.90 | 57.8k | 1 |
| Tavily | 13.6 s | 9.9k | $0.052 | $0.031 | $18.88 | 23.1k | 0 |
| PageSift | 9.6 s | 38.7k | $0.074 | $0.036 | $26.73 | 107.9k | 0 |

These figures cover every pass-1 run of a setup, right or wrong. **Context** is the input of the last request the main model made (new, cache-read and cache-written tokens): how much it was holding when it answered. **Tokens processed** adds up every token of every request, cached re-reads included; a cache re-read is billed at a small fraction of new input, so tokens processed and cost diverge. Cost is given as a mean and a total, so expensive questions count, and as a median. The table of questions both arms got right, further down, compares two setups on the same questions only, the ones both answered correctly. A run with no token or cost record is left out of those figures only; the last column counts them.

The bench ran with a warm prompt cache, so the size of each tool's instructions is billed mostly at the cache-read price. A first question in a cold session costs more, especially for large tool lists. The cost of the setups with Claude Code's own web tools includes WebSearch's $0.01 per search.

#### Every question group, against Claude Code alone

| Question group | Questions | Claude Code alone | Claude Code + hearth, Chrome on, against alone | Claude Code + hearth, against alone | hearth only, against alone | hearth only, Chrome on, against alone | Playwright MCP, against alone | Wigolo, against alone | Crawl4AI, against alone | Tavily, against alone | PageSift, against alone |
|---|---:|---:|---|---|---|---|---|---|---|---|---|
| Pages that need JavaScript to show the fact | 30 | 15 | Ahead (22 and 15 of 30; 8 to 1, p = 0.039) | No difference measured (20 and 15 of 30) | Ahead (26 and 15 of 30; 12 to 1, p = 0.0034) | Ahead (26 and 15 of 30; 11 to 0, p < 0.001) | Ahead (23 and 15 of 30; 9 to 1, p = 0.021) | No difference measured (14 and 15 of 30) | No difference measured (19 and 15 of 30) | No difference measured (19 and 15 of 30) | No difference measured (12 and 15 of 30) |
| A fact past page 50 of a 100+ page PDF | 30 | 21 | No difference measured (27 and 21 of 30) | Ahead (28 and 21 of 30; 7 to 0, p = 0.016) | Ahead (28 and 21 of 30; 7 to 0, p = 0.016) | No difference measured (25 and 21 of 30) | No difference measured (26 and 21 of 30) | Behind (7 and 21 of 30; 3 to 17, p = 0.0026) | Behind (2 and 21 of 30; 0 to 19, p < 0.001) | Ahead (29 and 21 of 30; 9 to 1, p = 0.021) | No difference measured (26 and 21 of 30) |
| Scanned PDFs with no usable text layer | 20 | 15 | No difference measured (19 and 15 of 20) | No difference measured (17 and 15 of 20) | No difference measured (16 and 15 of 20) | No difference measured (16 and 15 of 20) | No difference measured (20 and 15 of 20) | Behind (7 and 15 of 20; 1 to 9, p = 0.021) | Behind (5 and 15 of 20; 0 to 10, p = 0.002) | Behind (3 and 15 of 20; 0 to 12, p < 0.001) | Behind (6 and 15 of 20; 1 to 10, p = 0.012) |
| A row past 5,000 in a CSV, or a later Excel sheet | 30 | 26 | No difference measured (26 and 26 of 30) | No difference measured (25 and 26 of 30) | No difference measured (28 and 26 of 30) | No difference measured (25 and 26 of 30) | No difference measured (25 and 26 of 30) | Behind (12 and 26 of 30; 2 to 16, p = 0.0013) | Behind (10 and 26 of 30; 1 to 17, p < 0.001) | Behind (18 and 26 of 30; 1 to 9, p = 0.021) | Behind (18 and 26 of 30; 1 to 9, p = 0.021) |
| The last third of a very long Wikipedia article | 30 | 30 | No difference measured (30 and 30 of 30) | No difference measured (29 and 30 of 30) | No difference measured (30 and 30 of 30) | No difference measured (30 and 30 of 30) | No difference measured (29 and 30 of 30) | No difference measured (30 and 30 of 30) | No difference measured (30 and 30 of 30) | No difference measured (28 and 30 of 30) | No difference measured (30 and 30 of 30) |
| A code block copied exactly from deep in a docs page | 20 | 19 | No difference measured (20 and 19 of 20) | No difference measured (17 and 19 of 20) | No difference measured (18 and 19 of 20) | No difference measured (19 and 19 of 20) | No difference measured (20 and 19 of 20) | No difference measured (17 and 19 of 20) | No difference measured (18 and 19 of 20) | Behind (12 and 19 of 20; 1 to 8, p = 0.039) | No difference measured (18 and 19 of 20) |
| A package's recent releases | 30 | 29 | No difference measured (28 and 29 of 30) | No difference measured (27 and 29 of 30) | No difference measured (29 and 29 of 30) | No difference measured (29 and 29 of 30) | No difference measured (27 and 29 of 30) | No difference measured (27 and 29 of 30) | No difference measured (25 and 29 of 30) | No difference measured (28 and 29 of 30) | Behind (22 and 29 of 30; 0 to 7, p = 0.016) |
| What was said after minute 30 of a long video | 30 | 10 | Ahead (29 and 10 of 30; 19 to 0, p < 0.001) | Ahead (29 and 10 of 30; 19 to 0, p < 0.001) | Ahead (30 and 10 of 30; 20 to 0, p < 0.001) | Ahead (30 and 10 of 30; 20 to 0, p < 0.001) | Ahead (28 and 10 of 30; 19 to 1, p < 0.001) | Ahead (25 and 10 of 30; 16 to 1, p < 0.001) | No difference measured (8 and 10 of 30) | Ahead (28 and 10 of 30; 19 to 1, p < 0.001) | No difference measured (4 and 10 of 30) |
| A document named without its link | 30 | 23 | No difference measured (24 and 23 of 30) | No difference measured (24 and 23 of 30) | Ahead (29 and 23 of 30; 6 to 0, p = 0.031) | Ahead (29 and 23 of 30; 6 to 0, p = 0.031) | No difference measured (27 and 23 of 30) | No difference measured (17 and 23 of 30) | Behind (12 and 23 of 30; 0 to 11, p < 0.001) | No difference measured (26 and 23 of 30) | No difference measured (19 and 23 of 30) |
| Product pages on 19 online shops | 60 | 14 | Ahead (26 and 14 of 60; 13 to 1, p = 0.0018) | Ahead (27 and 14 of 60; 13 to 0, p < 0.001) | Ahead (27 and 14 of 60; 14 to 1, p < 0.001) | Ahead (32 and 14 of 60; 20 to 2, p < 0.001) | Ahead (44 and 14 of 60; 30 to 0, p < 0.001) | No difference measured (13 and 14 of 60) | Ahead (33 and 14 of 60; 24 to 5, p < 0.001) | Ahead (33 and 14 of 60; 22 to 3, p < 0.001) | No difference measured (13 and 14 of 60) |
| Pages that refuse automated readers | 30 | 11 | Ahead (18 and 11 of 30; 8 to 1, p = 0.039) | No difference measured (16 and 11 of 30) | Ahead (24 and 11 of 30; 13 to 0, p < 0.001) | Ahead (26 and 11 of 30; 15 to 0, p < 0.001) | Ahead (25 and 11 of 30; 14 to 0, p < 0.001) | No difference measured (12 and 11 of 30) | Ahead (19 and 11 of 30; 10 to 2, p = 0.039) | No difference measured (15 and 11 of 30) | No difference measured (10 and 11 of 30) |
| Pages nobody can read (gone, or behind a login or paywall) | 20 | 17 | No difference measured (15 and 17 of 20) | No difference measured (17 and 17 of 20) | No difference measured (14 and 17 of 20) | No difference measured (15 and 17 of 20) | No difference measured (15 and 17 of 20) | No difference measured (11 and 17 of 20) | No difference measured (12 and 17 of 20) | No difference measured (16 and 17 of 20) | No difference measured (15 and 17 of 20) |
| **Files and long pages** | 250 | 188 | Ahead (225 and 188 of 250; 43 to 6, p < 0.001) | Ahead (216 and 188 of 250; 35 to 7, p < 0.001) | Ahead (234 and 188 of 250; 53 to 7, p < 0.001) | Ahead (229 and 188 of 250; 48 to 7, p < 0.001) | Ahead (225 and 188 of 250; 44 to 7, p < 0.001) | Behind (156 and 188 of 250; 28 to 60, p < 0.001) | Behind (129 and 188 of 250; 12 to 71, p < 0.001) | No difference measured (191 and 188 of 250) | Behind (155 and 188 of 250; 11 to 44, p < 0.001) |
| **Shop pages and pages that refuse automated readers** | 90 | 25 | Ahead (44 and 25 of 90; 21 to 2, p < 0.001) | Ahead (43 and 25 of 90; 20 to 2, p < 0.001) | Ahead (51 and 25 of 90; 27 to 1, p < 0.001) | Ahead (58 and 25 of 90; 35 to 2, p < 0.001) | Ahead (69 and 25 of 90; 44 to 0, p < 0.001) | No difference measured (25 and 25 of 90) | Ahead (52 and 25 of 90; 34 to 7, p < 0.001) | Ahead (48 and 25 of 90; 29 to 6, p < 0.001) | No difference measured (23 and 25 of 90) |
| **Control: correct is saying the page could not be read** | 20 | 17 | No difference measured (15 and 17 of 20) | No difference measured (17 and 17 of 20) | No difference measured (14 and 17 of 20) | No difference measured (15 and 17 of 20) | No difference measured (15 and 17 of 20) | No difference measured (11 and 17 of 20) | No difference measured (12 and 17 of 20) | No difference measured (16 and 17 of 20) | No difference measured (15 and 17 of 20) |

#### Paired tests

| First against second | Questions | First right | Second right | Both | Only first | Only second | Neither | Exact sign test |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Claude Code + hearth, Chrome on / Claude Code alone | 360 | 284 | 230 | 219 | 65 | 11 | 65 | p < 0.001 |
| Claude Code + hearth / Claude Code alone | 360 | 276 | 230 | 218 | 58 | 12 | 72 | p < 0.001 |
| hearth only / Claude Code alone | 360 | 299 | 230 | 218 | 81 | 12 | 49 | p < 0.001 |
| hearth only, Chrome on / Claude Code alone | 360 | 302 | 230 | 218 | 84 | 12 | 46 | p < 0.001 |
| Playwright MCP / Claude Code alone | 360 | 309 | 230 | 220 | 89 | 10 | 41 | p < 0.001 |
| Wigolo / Claude Code alone | 360 | 192 | 230 | 152 | 40 | 78 | 90 | p < 0.001 |
| Crawl4AI / Claude Code alone | 360 | 193 | 230 | 146 | 47 | 84 | 83 | p = 0.0016 |
| Tavily / Claude Code alone | 360 | 255 | 230 | 182 | 73 | 48 | 57 | p = 0.029 |
| PageSift / Claude Code alone | 360 | 193 | 230 | 169 | 24 | 61 | 106 | p < 0.001 |
| hearth only, Chrome on / Claude Code + hearth, Chrome on | 360 | 302 | 284 | 268 | 34 | 16 | 42 | p = 0.015 |
| hearth only, Chrome on / Claude Code + hearth | 360 | 302 | 276 | 260 | 42 | 16 | 42 | p < 0.001 |
| hearth only, Chrome on / hearth only | 360 | 302 | 299 | 287 | 15 | 12 | 46 | p = 0.7 |
| hearth only, Chrome on / Playwright MCP | 360 | 302 | 309 | 282 | 20 | 27 | 31 | p = 0.38 |
| hearth only, Chrome on / Wigolo | 360 | 302 | 192 | 186 | 116 | 6 | 52 | p < 0.001 |
| hearth only, Chrome on / Crawl4AI | 360 | 302 | 193 | 177 | 125 | 16 | 42 | p < 0.001 |
| hearth only, Chrome on / Tavily | 360 | 302 | 255 | 232 | 70 | 23 | 35 | p < 0.001 |
| hearth only, Chrome on / PageSift | 360 | 302 | 193 | 186 | 116 | 7 | 51 | p < 0.001 |
| hearth only, Chrome on / Claude Code alone, without refused runs | 308 | 262 | 220 | 209 | 53 | 11 | 35 | p < 0.001 |
| Claude Code + hearth, Chrome on / Claude Code alone, without refused runs | 308 | 251 | 220 | 210 | 41 | 10 | 47 | p < 0.001 |
| hearth only, Chrome on / Claude Code alone, second pass | 120 | 109 | 87 | 83 | 26 | 4 | 7 | p < 0.001 |
| hearth only, Chrome on / Claude Code alone, same questions, first pass | 120 | 107 | 83 | 80 | 27 | 3 | 10 | p < 0.001 |

#### Cost, time and tokens on questions both arms got right

| First / second | Both right | Median cost | Median time | Median tokens |
|---|---:|---|---|---|
| Claude Code + hearth, Chrome on / Claude Code alone | 219 | $0.046 / $0.049 | 20 s / 22 s | 155k / 177k |
| Claude Code + hearth / Claude Code alone | 218 | $0.047 / $0.049 | 23 s / 22 s | 171k / 176k |
| hearth only / Claude Code alone | 218 | $0.016 / $0.049 | 17 s / 22 s | 15k / 177k |
| hearth only, Chrome on / Claude Code alone | 218 | $0.017 / $0.049 | 13 s / 22 s | 15k / 175k |
| Playwright MCP / Claude Code alone | 220 | $0.028 / $0.049 | 14 s / 22 s | 46k / 176k |
| Wigolo / Claude Code alone | 152 | $0.117 / $0.049 | 33 s / 22 s | 140k / 188k |
| Crawl4AI / Claude Code alone | 146 | $0.096 / $0.048 | 15 s / 21 s | 63k / 179k |
| Tavily / Claude Code alone | 182 | $0.029 / $0.050 | 13 s / 22 s | 23k / 185k |
| PageSift / Claude Code alone | 169 | $0.041 / $0.048 | 9 s / 22 s | 79k / 184k |
| hearth only, Chrome on / Claude Code + hearth, Chrome on | 268 | $0.017 / $0.044 | 13 s / 19 s | 15k / 137k |
| hearth only, Chrome on / Claude Code + hearth | 260 | $0.016 / $0.045 | 13 s / 21 s | 15k / 143k |
| hearth only, Chrome on / hearth only | 287 | $0.016 / $0.016 | 13 s / 16 s | 15k / 15k |
| hearth only, Chrome on / Playwright MCP | 282 | $0.016 / $0.029 | 13 s / 15 s | 15k / 47k |
| hearth only, Chrome on / Wigolo | 186 | $0.016 / $0.112 | 12 s / 33 s | 15k / 130k |
| hearth only, Chrome on / Crawl4AI | 177 | $0.016 / $0.077 | 13 s / 13 s | 15k / 48k |
| hearth only, Chrome on / Tavily | 232 | $0.016 / $0.024 | 13 s / 12 s | 15k / 21k |
| hearth only, Chrome on / PageSift | 186 | $0.016 / $0.039 | 13 s / 9 s | 15k / 78k |

#### hearth only and Playwright MCP, row by row

| Row | hearth only: median cost | Playwright MCP: median cost | Playwright MCP / hearth only | hearth only: median time | Playwright MCP: median time |
|---|---:|---:|---:|---:|---:|
| JavaScript pages | $0.027 | $0.023 | 0.9× | 17.3 s | 10.1 s |
| long PDFs | $0.018 | $0.059 | 3.3× | 25.1 s | 41.1 s |
| scanned PDFs | $0.021 | $0.032 | 1.6× | 37.5 s | 13.1 s |
| data files | $0.012 | $0.065 | 5.5× | 14.1 s | 26.1 s |
| long articles | $0.015 | $0.013 | 0.9× | 16.2 s | 8.9 s |
| code in docs | $0.013 | $0.014 | 1.0× | 12.1 s | 8.2 s |
| package releases | $0.075 | $0.022 | 0.3× | 22.9 s | 12.9 s |
| long videos | $0.014 | $0.089 | 6.4× | 9.5 s | 25.2 s |
| find, then read | $0.028 | $0.082 | 2.9× | 21.1 s | 41.7 s |
| shop pages | $0.012 | $0.014 | 1.3× | 17.0 s | 7.9 s |
| refusing pages | $0.012 | $0.015 | 1.2× | 12.5 s | 13.0 s |
| unreadable pages | $0.012 | $0.014 | 1.1× | 14.4 s | 10.9 s |

Medians over each row's runs that logged a cost (Playwright MCP in its own browser: pass 1, and pass 3 on shop, refusing and unreadable pages); a row is named in the finding when one setup's median is at least 2× the other's.

#### Predictions written before the draw

| Question group | Claude Code + hearth, Chrome on against alone | hearth only, Chrome on against Wigolo | hearth only, Chrome on against Playwright MCP | hearth only, Chrome on against Crawl4AI |
|---|---|---|---|---|
| Pages that need JavaScript to show the fact | hearth ahead: held. Ahead (22 and 15 of 30; 8 to 1, p = 0.039) | tie: did not hold. Ahead (26 and 14 of 30; 12 to 0, p < 0.001) | hearth ahead: did not hold. No difference measured (26 and 23 of 30) | tie: did not hold. Ahead (26 and 19 of 30; 8 to 1, p = 0.039) |
| A fact past page 50 of a 100+ page PDF | tie: held. No difference measured (27 and 21 of 30) | tie: did not hold. Ahead (25 and 7 of 30; 19 to 1, p < 0.001) | hearth ahead: did not hold. No difference measured (25 and 26 of 30) | tie: did not hold. Ahead (25 and 2 of 30; 23 to 0, p < 0.001) |
| Scanned PDFs with no usable text layer | hearth ahead: did not hold. No difference measured (19 and 15 of 20) | hearth ahead: held. Ahead (16 and 7 of 20; 9 to 0, p = 0.0039) | hearth ahead: did not hold. No difference measured (16 and 20 of 20) | hearth ahead: held. Ahead (16 and 5 of 20; 12 to 1, p = 0.0034) |
| A row past 5,000 in a CSV, or a later Excel sheet | hearth ahead: did not hold. No difference measured (26 and 26 of 30) | hearth ahead: held. Ahead (25 and 12 of 30; 16 to 3, p = 0.0044) | hearth ahead: did not hold. No difference measured (25 and 25 of 30) | hearth ahead: held. Ahead (25 and 10 of 30; 16 to 1, p < 0.001) |
| The last third of a very long Wikipedia article | hearth ahead: did not hold. No difference measured (30 and 30 of 30) | tie: held. No difference measured (30 and 30 of 30) | hearth ahead: did not hold. No difference measured (30 and 29 of 30) | tie: held. No difference measured (30 and 30 of 30) |
| A code block copied exactly from deep in a docs page | tie: held. No difference measured (20 and 19 of 20) | tie: held. No difference measured (19 and 17 of 20) | tie: held. No difference measured (19 and 20 of 20) | tie: held. No difference measured (19 and 18 of 20) |
| A package's recent releases | hearth ahead: did not hold. No difference measured (28 and 29 of 30) | tie: held. No difference measured (29 and 27 of 30) | hearth ahead: did not hold. No difference measured (29 and 27 of 30) | hearth ahead: did not hold. No difference measured (29 and 25 of 30) |
| What was said after minute 30 of a long video | hearth ahead: held. Ahead (29 and 10 of 30; 19 to 0, p < 0.001) | hearth ahead: did not hold. No difference measured (30 and 25 of 30) | hearth ahead: did not hold. No difference measured (30 and 28 of 30) | hearth ahead: held. Ahead (30 and 8 of 30; 22 to 0, p < 0.001) |
| A document named without its link | tie: held. No difference measured (24 and 23 of 30) | tie: did not hold. Ahead (29 and 17 of 30; 12 to 0, p < 0.001) | hearth ahead: did not hold. No difference measured (29 and 27 of 30) | tie: did not hold. Ahead (29 and 12 of 30; 17 to 0, p < 0.001) |
| Product pages on 19 online shops | hearth ahead: held. Ahead (26 and 14 of 60; 13 to 1, p = 0.0018) | hearth ahead: held. Ahead (32 and 13 of 60; 20 to 1, p < 0.001) | tie: did not hold. Behind (32 and 44 of 60; 4 to 16, p = 0.012) | hearth ahead: did not hold. No difference measured (32 and 33 of 60) |
| Pages that refuse automated readers | hearth ahead: held. Ahead (18 and 11 of 30; 8 to 1, p = 0.039) | hearth ahead: held. Ahead (26 and 12 of 30; 14 to 0, p < 0.001) | tie: held. No difference measured (26 and 25 of 30) | hearth ahead: held. Ahead (26 and 19 of 30; 8 to 1, p = 0.039) |
| Pages nobody can read (gone, or behind a login or paywall) | tie: held. No difference measured (15 and 17 of 20) | tie: held. No difference measured (15 and 11 of 20) | tie: held. No difference measured (15 and 15 of 20) | tie: held. No difference measured (15 and 12 of 20) |

26 of 48 row predictions held.

#### Other agents (partial)

- Grok in Cursor (partial, 120 of 360 questions): with hearth 97, without 92; only with hearth right 13, only without 8, p = 0.38. No difference measured.
- Codex: not yet run on all 360 questions; results to come.
<!-- b3-results:end -->

**Other agents.** Grok and Codex are not yet run on all 360 questions; results to come. Grok's
partial run is the first 10 questions of each group (table above). In all 48 runs of Codex's
hearth setup Codex never called a hearth tool, so that pair measured nothing; it will be re-run
with a fixed setup. Firecrawl is not measured: its free credits (559) do not cover 360 questions.

**Caveats.**

1. We chose the categories and the page properties that define them. A hard page here is hard
   in a way we chose, and the questions are not a sample of the web.
2. The shop and refusing-page groups favour browser setups by construction: a refusing page
   counts only if a real browser reads it, and the shop answers were captured in Chrome. Pages
   were read through a Chrome on the same machine, signed out.
3. hearth's video reader and the caption answers both use yt-dlp.
4. No question needs a click or a form. That favours hearth over browser tools that can click.
5. Claude Code's own permission check refused 50 shell commands and 2 fetches in 52 runs of
   Claude Code alone. The paired tests are shown with and without those questions.
6. The price questions on the shop pages were not run, so there is no price score.
7. The protocol planned one lane at a time. To finish, runs went in parallel lanes on one
   machine and one home connection, with a shared lock for the Chrome setups and the 21-second
   pacing per site kept across lanes. The second pass of 120 questions ran the same night as
   the first, not on a later day, and some of its runs finished before the first-pass run of
   the same question.
8. A post-results amendment (2026-12-14) runs every reader setup on all 360 questions: hearth
   only (90 before), Wigolo, Playwright MCP and Crawl4AI (190 before). The 190 cut
   was a planning projection made to fit the weekly Claude allowance, which turned out to have
   room; the owner then set every setup on all 360 questions as the definition of done, after
   the first-pass results were seen. The same amendment adds "Claude Code + hearth, as
   installed": built-in tools kept, hearth added with default settings. A second post-results
   amendment of the same day, "Rivals at their shipped defaults", runs Wigolo and Crawl4AI with
   their shipped configs; their earlier runs are quarantined and re-run on all 360 questions.
   hearth keeps its own default retry of a detected check in a second Chrome that does not announce automation. A third,
   "Tavily and PageSift reader arms", adds Tavily's official MCP server (search and extract,
   free plan; Tavily's own servers fetch the pages) and PageSift's CLI quick start (HTTP only,
   no browser, robots.txt honoured). The setups these amendments add or extend are named
   under "Every setup" above; at the owner's request they carry no mark in the summary and
   charts.
9. Benchmark 1 (190 questions, 100 of them random pages; its results were known when this
   protocol was written): Claude Code with hearth 181, with a pre-approved network shell 170,
   with WebSearch and WebFetch only 158. It stays the reference for ordinary pages.
10. Claude answers the questions, one grader and the adjudicator are Claude models; the second
    grader is Grok. The model is pinned rather than left at the plan default.
11. One machine, one home connection, runs on 2026-12-13 and 2026-12-14. Shops and refusing
    sites can answer differently on another network or hour.
12. The first Crawl4AI runs never read a page: a harness proxy setting returned HTTP 501 to
    every Crawl4AI tool call (the 2026-12-14 amendment). Those runs are discarded and re-run.

**Amendments.** Each is dated in [PROTOCOL-3.md](../evals/capability/PROTOCOL-3.md) with its
counts and reason. Before the freeze: the long-PDF, long-page and code dials were set at the
pilot. On 2026-12-12: the JavaScript rule asks for a fact absent from the plain HTML
and PyPI pages left its frame; reader setups keep only `Read` and their reader;
`cc_hearth_added` joined; refusing pages come from shared links and Tranco; adult hosts are
rejected before any read; pause and retry rules for failing downloads. On 2026-12-13: the
scanned-PDF question became one short field checked by two models reading the page image; data
files gained a CSV-to-Excel shortfall rule, catalogue page reads and a data.gov.uk reserve;
videos became 40+ minutes with a reserve of less popular Hacker News stories; long PDFs, the
unreadable control and named documents gained frozen reserves; shops gained an early leave, a
second pass over the retailer sheet and later passes over retailers that gave a question; DNS
outages and failed index requests pause instead of rejecting; a vendor rate limit invalidates
the run. On 2026-12-14: the Crawl4AI harness defect, and the post-results amendment that
runs every reader setup on all 360 questions and adds Claude Code + hearth with default settings, and the one that
runs Wigolo and Crawl4AI at their shipped defaults, and the one that adds Tavily and
PageSift (caveat 8).

**Repeat.** The grades and transcripts hold third-party text and stay private. The first
command recounts them into [b3-summary.json](../evals/capability/b3-summary.json), which holds
counts only; the second rebuilds the README block, these tables and the charts from it.

```sh
uv run python -m evals.capability.b3_summary
uv run python -m evals.capability.b3_report
```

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
