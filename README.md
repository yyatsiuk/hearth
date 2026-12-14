<p align="center">
  <img src="assets/hearth-icon.svg" width="96" height="96" alt="">
</p>

<h1 align="center">hearth</h1>

<p align="center">A local web reader and search tool for coding and research agents.</p>

<p align="center">
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-blue"></a>
  <img alt="Python 3.12 and 3.13" src="https://img.shields.io/badge/python-3.12%20%7C%203.13-3776AB">
  <img alt="Platform: macOS" src="https://img.shields.io/badge/platform-macOS-555555">
  <img alt="MCP server over stdio" src="https://img.shields.io/badge/MCP-stdio-E65100">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-yellow">
</p>

<p align="center">
  <a href="#what-your-agent-gets">What your agent gets</a>&ensp;<a href="#benchmark">Benchmark</a>&ensp;<a href="#quick-start">Quick&nbsp;start</a>&ensp;<a href="#tools">Tools</a>&ensp;<a href="#how-it-works">How&nbsp;it&nbsp;works</a>&ensp;<a href="docs/README.md">Docs</a>
</p>

Give hearth a URL and your agent gets the page as Markdown. Give it a question and it searches the web, reads the results and returns the passages that answer it, with links to the sources. It runs on your Mac as one MCP server for every agent, with no API key.

## What your agent gets

- **The page itself, not a summary.** Claude Code's WebFetch hands the model a smaller model's answer about the first 100,000 characters of a page ([docs](https://code.claude.com/docs/en/tools-reference#webfetch-tool-behavior)). hearth returns the source: headings, tables, code and exact quotes.
- **Pages that need a browser.** Pages built by JavaScript are read in Chrome.
- **Files, not only web pages.** PDFs (scans by OCR on macOS), Word, PowerPoint, Excel and CSV, arXiv papers with math, and the captions of long videos.
- **Long pages in full.** Read on with an offset, or pass a `query` and get only the passages, rows or fields that match.
- **What changed since your model was trained.** Release notes of any PyPI, npm or GitHub project since a date.
- **Pages behind a check, with you.** When a site shows a check a person can pass, hearth opens it in Chrome and notifies you. Once you pass it, later reads of that site work.
- **One server for every agent.** Claude Code, Codex, Cursor, Claude Desktop or your own agent share one local daemon, one cache and one pace per site. Fetched text comes back fenced as untrusted.

## Benchmark

<!-- b3-readme:start -->
### Hard reading tasks (2026-12-14)

We asked Claude Code 360 questions whose answers sit where web tools often miss them: in files, deep in long pages, on pages that need JavaScript and on pages that refuse automated readers.

**Chrome** below is an opt-in setting that lets hearth read a page in a Chrome profile on the same machine; here a signed-out profile. Shop and refusing pages were read through a Chrome on the same machine. Those groups favour browser setups by construction: their answers were captured in a real browser, and a refusing page was kept only if one could read it.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/benchmark3-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/benchmark3-light.svg">
    <img src="assets/benchmark3-light.svg" width="560" alt="Correct answers out of 360: Claude Code alone 224, Claude Code + hearth and Chrome 281, Claude Code + hearth, as installed† 271, hearth only, as installed† 293, hearth only, with Chrome 297, Playwright MCP† 303, Wigolo† 187, Crawl4AI (self-hosted)† 186, Tavily† 252, PageSift† 189.">
  </picture>
</p>

- **Adding hearth, with Chrome, to Claude Code raised correct answers from 224 to 281 of 360.** Only the setup with hearth was right on 69 questions, only Claude Code alone on 12 (p < 0.001, exact sign test). This is the comparison the protocol named before the draw. With hearth, and Chrome, as its only web tools, Claude Code answered 297.
- **hearth as installed, without Chrome, also helped: 224 to 271 of 360** with Claude Code's own tools kept (only the setup with hearth right on 60, only Claude Code alone on 13, p < 0.001). This setup is marked †: it was added after the first results were seen.
- **Where hearth made the difference (4 of 12 question groups):** what was said after minute 30 of a long video, from 10 to 29 of 30; product pages on 19 online shops, from 14 to 26 of 60; pages that need JavaScript to show the fact, from 15 to 22 of 30; pages that refuse automated readers, from 11 to 18 of 30.
- **Claude Code alone mostly came back empty-handed.** On the 69 questions only the hearth setup got right, Claude Code alone gave no answer on 62 and a wrong answer on 7.
- **No difference measured in the other 8 groups**; Claude Code alone was nominally ahead in 2: a package's recent releases, 28 against 29; pages nobody can read (gone, or behind a login or paywall), 15 against 17.
- **Claude Code's own permission check refused 50 shell commands and 2 fetches in 52 runs of Claude Code alone.** Leaving out those 52 questions, the questions only one setup got right still split 45 to 11 for Claude Code + hearth and Chrome (p < 0.001) and 57 to 14 for hearth only, with Chrome (p < 0.001).
- **A second pass, run the same night, held.** On 120 questions (the first 10 of each group), hearth only answered 105 and Claude Code alone 82; the same questions in the first pass gave 103 and 80.
- **With its own tools kept, Claude Code called hearth in only 134 of 360 runs.** On questions both it and Claude Code alone got right, its median run cost $0.047 against $0.049 and took 21 s against 22 s. hearth only, with Chrome, cost $0.017 against $0.049 and took 14 s against 22 s, but part of that saving comes from its shorter tool list (Read plus hearth), so the like-for-like figures are the first ones.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/benchmark3-groups-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/benchmark3-groups-light.svg">
    <img src="assets/benchmark3-groups-light.svg" width="560" alt="Correct share per question group, Claude Code alone and Claude Code + hearth and Chrome.">
  </picture>
</p>

**With Claude Code's own tools.**

| Setup | Web tools | Correct of 360 | 95% interval | Only this right / only Claude Code alone right | Where both right: median cost, time, tokens (this / Claude Code alone) |
|---|---|---:|---|---|---|
| Claude Code alone | its built-in WebFetch, WebSearch and shell | 224 | 57% to 67% | — | — |
| Claude Code + hearth and Chrome | built-in tools kept; hearth added with the Chrome connection on | 281 | 73% to 82% | 69 / 12 (p < 0.001) | $0.047 / $0.049, 21 s / 22 s, 158k / 182k |
| Claude Code + hearth, as installed† | built-in tools kept; hearth added with default settings | 271 | 71% to 79% | 60 / 13 (p < 0.001) | $0.048 / $0.049, 23 s / 22 s, 173k / 181k |

**One reader each.** The same Claude Code with its built-in web tools and shell off, and one reader as its only way to the web.

| Setup | Web tools | Correct of 360 | 95% interval | Only this right / only hearth with Chrome right | Where both right: median cost, time, tokens (this / hearth with Chrome) |
|---|---|---:|---|---|---|
| hearth only, as installed† | hearth with its default settings (Chrome not connected) | 293 | 77% to 85% | 13 / 17 (p = 0.58) | $0.017 / $0.017, 16 s / 13 s, 15k / 15k |
| hearth only, with Chrome | hearth, which may also read through Chrome | 297 | 78% to 86% | — | — |
| Playwright MCP† | its own browser on file and page questions; the same signed-out Chrome profile on shop, refusing and unreadable pages | 303 | 80% to 88% | 30 / 24 (p = 0.5) | $0.032 / $0.017, 16 s / 14 s, 49k / 15k |
| Wigolo† | its quick-start setup at its shipped defaults (stealth set to auto) | 187 | 47% to 57% | 7 / 117 (p < 0.001) | $0.119 / $0.016, 34 s / 12 s, 138k / 15k |
| Crawl4AI (self-hosted)† | its server image with its shipped config | 186 | 47% to 57% | 17 / 128 (p < 0.001) | $0.076 / $0.016, 13 s / 13 s, 47k / 15k |
| Tavily† | its official MCP server (search and extract), free plan; Tavily's own servers fetch the pages | 252 | 65% to 75% | 26 / 71 (p < 0.001) | $0.025 / $0.017, 12 s / 13 s, 22k / 15k |
| PageSift† | its CLI quick start: reads over HTTP only (no browser installed), honours robots.txt | 189 | 47% to 58% | 9 / 117 (p < 0.001) | $0.039 / $0.016, 9 s / 13 s, 78k / 14k |

- **hearth only, as installed†: 293 of 360, hearth only with Chrome 297** (no difference measured: only hearth right on 17, only hearth only, as installed† on 13, p = 0.58). On shop pages and pages that refuse automated readers: 51 against 58 of 90.
- **Playwright MCP†: 303 of 360, hearth only with Chrome 297** (no difference measured: only hearth right on 24, only Playwright MCP† on 30, p = 0.5). On shop pages and pages that refuse automated readers: 69 against 58 of 90.
- **Wigolo†: 187 of 360, hearth only with Chrome 297** (hearth only was ahead: only hearth right on 117, only Wigolo† on 7, p < 0.001). On shop pages and pages that refuse automated readers: 25 against 58 of 90.
- **Crawl4AI (self-hosted)†: 186 of 360, hearth only with Chrome 297** (hearth only was ahead: only hearth right on 128, only Crawl4AI (self-hosted)† on 17, p < 0.001). On shop pages and pages that refuse automated readers: 52 against 58 of 90. In 2 of its 360 runs the agent switched on Crawl4AI's per-call stealth option; without those runs it answered 186 of 358.
- **Tavily†: 252 of 360, hearth only with Chrome 297** (hearth only was ahead: only hearth right on 71, only Tavily† on 26, p < 0.001). On shop pages and pages that refuse automated readers: 48 against 58 of 90.
- **PageSift†: 189 of 360, hearth only with Chrome 297** (hearth only was ahead: only hearth right on 117, only PageSift† on 9, p < 0.001). On shop pages and pages that refuse automated readers: 23 against 58 of 90.

hearth itself reads pages with the Playwright library. Firecrawl: not measured; its free credits (559) do not cover 360 questions.

† Added, or extended to all 360 questions, after the first results were seen; see the [amendments](docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14).

Tokens count every input, cached input and output token of a run, including the page digests Claude Code's WebFetch makes with a smaller model. Every setup ran Claude Sonnet 5.5 with 300 seconds and 25 turns a question; Claude Code alone kept its default tools and automatic permission mode, as shipped.

Grok and Codex: not yet run on all 360 questions; results to come.

An earlier benchmark on 190 questions, 100 of them random pages from Python package documentation and Hacker News links, gave Claude Code with hearth 181, with a pre-approved network shell 170 and with WebSearch and WebFetch only 158.

We chose the question groups, so these questions are not a sample of the web. [Method, every question group, paired tests, predictions and caveats](docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14)
<!-- b3-readme:end -->

## Quick start

Requires macOS, Google Chrome, Git and [uv](https://docs.astral.sh/uv/). Docker with Compose is optional and runs local web search.

```bash
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
hearth setup                        # connect your agents; start local search if Docker runs
hearth scrape https://example.org   # try a read
```

`hearth setup` writes the entries you approve for Claude Code, Codex, Cursor and Claude Desktop. Any other MCP client runs hearth over stdio; set `command` to the output of `command -v hearth`:

```json
{
  "mcpServers": {
    "hearth": { "command": "/Users/you/.local/bin/hearth", "args": ["mcp"] }
  }
}
```

[Install, Linux and updates](docs/USAGE.md#install-and-update) · [Configuration](docs/CONFIGURATION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

## Tools

| Tool | What it does |
|---|---|
| `scrape` | Reads a URL or file as Markdown. `query` returns only the matching passages, table rows or fields. |
| `batch_scrape` | Reads several URLs in one call. |
| `search` | Searches the web through local SearXNG and reports which engines answered. |
| `evidence` | Searches, reads the first results and returns the passages that answer a question, with sources and dates. |
| `changes` | Lists a PyPI, npm or GitHub project's releases since a date, with their notes. |
| `unlock` | Opens a page behind a check in Chrome so you can pass it, then returns the page. |

`hearth mcp --tools all` adds ten more: page outlines, parallel searches, site maps and crawls, a local docs library, and priced offers for flights, hotels, cars, homes, products and jobs. [Every tool with examples](docs/USAGE.md#tools)

```text
$ hearth changes pypi:fastapi --since 2026-10-01
Changes: fastapi (PyPI) · current 0.165.0, released 2026-11-18
Releases since 2026-10-01: 51 · with GitHub release notes: 51 · notes shown here: 14
--- release notes (untrusted; token=873cd91c…) ---
## 0.165.0 · 2026-11-18
### Features
* ✨ Add configurable form parsing limits. …
```

## How it works

<p align="center">
  <img src="assets/architecture.svg" width="880" alt="The CLI and agent sessions share one local daemon over a Unix socket. It manages site access, pacing, readers, Chrome, the SQLite cache and SearXNG.">
</p>

The CLI and every agent session share one local daemon. It sends each URL to the reader that fits (a site's API, the file reader, plain HTTP or Chrome), keeps one cache and paces requests to each site. A login wall, bot check or rate limit comes back as a status line, not as an empty page. hearth never clicks, types, solves a CAPTCHA, logs in on its own or rotates IP addresses.

[Design](docs/DESIGN.md) · [Security](SECURITY.md) · [For site operators](docs/SITE_OPERATORS.md)

## Documentation

[User guide](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) · [Benchmarks](docs/BENCHMARKS.md) · [All documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Licensed under [Apache-2.0](LICENSE); keep the licence and [NOTICE](NOTICE) when redistributing. SearXNG (AGPL-3.0) runs as a separate service over HTTP, and certifi (MPL-2.0) is used unmodified.
