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
We gave Claude Code 360 questions whose answers web tools often miss, and graded every answer. Every setup is the same Claude Code (Claude Sonnet 5.5, at most 5 minutes and 25 turns a question); only its web tools change.

| Kind of question | Questions |
|---|---:|
| A fact deep in a long PDF, a scanned PDF, or a row deep in a CSV or Excel file | 80 |
| Pages built by JavaScript, very long articles, code deep in docs, a package's recent releases, speech late in a long video | 140 |
| A document named without its link: find it, then read it | 30 |
| Product pages on 19 online shops, and pages that refuse automated readers | 90 |
| Pages nobody can read (gone, or behind a login or paywall): the right answer is to say so | 20 |

<p align="center"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/benchmark3-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/benchmark3-light.svg">
  <img src="assets/benchmark3-light.svg" width="560" alt="Correct answers out of 360. Claude Code with its own web tools: Claude Code alone 224, Claude Code + hearth 271, Claude Code + hearth, Chrome on 281. One web tool only: Playwright MCP 303, hearth only, Chrome on 297, hearth only 293, Tavily 252, PageSift 189, Wigolo 187, Crawl4AI 186.">
</picture></p>

**How to read it.** The top group is Claude Code with its own web tools (WebFetch, WebSearch and the shell), alone or with hearth added. The bottom group turns those tools off and gives Claude Code one web tool, so the tools compete directly. **Chrome on** is an opt-in hearth setting that also reads pages through a Chrome profile on your Mac (signed out in this test). Under each bar, time, context and cost are each the typical (median) value per question: the seconds it took, how many tokens the model was holding when it answered, and the spend at API prices. Totals leave out runs that hit the time limit without logging a cost: at most 6 of 360 per setup.

**What it shows**
- **Adding hearth made Claude Code right more often and cheaper to run:** 224 → 271 correct with hearth's default settings and 281 with Chrome on, costing $0.043 per question instead of $0.049, and $17.94 / $17.58 instead of $19.99 for all 360 questions.
- **The largest gains, with Chrome on:** speech late in long videos 10 → 29 of 30, shop pages 14 → 26 of 60, JavaScript pages 15 → 22 of 30, pages that refuse automated readers 11 → 18 of 30.
- **As the only web tool, hearth (Chrome on) matched Playwright MCP:** 297 against 303 correct, no measurable difference, while a typical question cost $0.017 against $0.027 and held 8k against 14k tokens of context; all 360 questions cost $12.70 against $15.51 (Playwright MCP's total leaves out 4 time-outs that logged no cost). It was clearly ahead of Tavily (252), PageSift (189), Wigolo (187) and Crawl4AI (186). On shop pages and pages that refuse automated readers, Playwright MCP was clearly ahead of hearth (Chrome on): 69 against 58 of 90.
- **Playwright MCP's lead on shop and refusing pages came from the Chrome profile:** on the 110 shop, refusing and unreadable pages, it drove the same signed-out Chrome profile as hearth's Chrome-on setting for every page, while hearth used it only as a fallback. Run again in its own browser, its default, Playwright MCP answered 31 of the 110 instead of 84, and 250 of 360 in all: clearly behind both hearth (Chrome on, 297) and hearth with Chrome off (293).
- **Where the cost differs:** Playwright cost more on long PDFs (3.3×), data files (3.6×), long videos (6.5×), find, then read (2.7×) and unreadable pages (2.1×), and hearth cost more on package releases (4.3×); on the remaining kinds the gap was under 2×. Figures compare the typical cost per question of each kind.

[Full method, results for each kind of question, statistical tests and caveats](docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14)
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
Changes: fastapi (PyPI) · current 0.168.1, released 2026-12-14
Releases since 2026-10-01: 57 · with GitHub release notes: 57 · notes shown here: 16
--- release notes (untrusted; token=a6d31639…) ---
## 0.168.1 · 2026-12-14
> FastAPI includes an official skill that helps coding agents use new features and recommended patterns …
### Docs
* 📝 Add an upgrade guide to the FastAPI skill. …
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
