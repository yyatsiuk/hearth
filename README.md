<p align="center">
  <img src="assets/hearth-icon.svg" width="96" height="96" alt="">
</p>

<h1 align="center">hearth</h1>

<p align="center">A local web reader and search tool for any AI agent.</p>

<p align="center">
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-blue"></a>
  <img alt="Python 3.12 and 3.13" src="https://img.shields.io/badge/python-3.12%20%7C%203.13-3776AB">
  <img alt="Platform: macOS, Linux and Windows 11" src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows%2011-555555">
  <img alt="MCP server over stdio" src="https://img.shields.io/badge/MCP-stdio-E65100">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-yellow">
</p>

<p align="center">
  <a href="#what-your-agent-gets">What your agent gets</a>&ensp;<a href="#benchmark">Benchmark</a>&ensp;<a href="#quick-start">Quick&nbsp;start</a>&ensp;<a href="#tools">Tools</a>&ensp;<a href="#how-it-works">How&nbsp;it&nbsp;works</a>&ensp;<a href="docs/README.md">Docs</a>
</p>

Give hearth a URL and your agent gets the page as Markdown. Give it a question and it searches the web, reads the results and returns the passages that answer it, with links to the sources. It runs on your own computer, with no API key.

**Works with any agent that supports MCP**, the standard way to give an agent tools: Claude Code, Codex, Cursor, Claude Desktop, Antigravity, Grok Build or one you built yourself.

<p align="center"><picture>
  <source media="(max-width: 600px)" srcset="assets/demo-raft-narrow.svg">
  <img src="assets/demo-raft.svg" alt="A terminal runs hearth scrape on the Raft paper (a 14,507-word PDF) with the query &quot;randomized election timeouts&quot;. hearth returns only the passage that answers it: election timeouts are chosen randomly from a fixed interval (e.g., 150–300ms).">
</picture></p>
<p align="center"><sub>One question to a 14,507-word paper: hearth returns the passage that answers it, word for word.</sub></p>

<!-- b3-card:start -->
<p align="center"><a href="#benchmark"><picture>
  <source media="(max-width: 600px)" srcset="assets/benchmark3-card-narrow.svg">
  <img src="assets/benchmark3-card.svg" alt="Benchmark of 360 hard web questions. Right more often: Claude Code alone 224, Claude Code + hearth 271 (correct answers out of 360). Cheaper to run: Claude Code alone $0.049, Claude Code + hearth $0.043 (typical cost per question). Holds its own: hearth only 293, 5 similar tools 186–252 (correct out of 360, each tool alone). Used on its own, hearth also had the lowest typical cost ($0.016) and the least context (8k tokens) of the six web tools tested.">
</picture></a></p>
<!-- b3-card:end -->

## What your agent gets

- 🤝 **One server for every agent.** All your agents share one local daemon, one cache and one pace per site. Fetched text comes back fenced as untrusted.
- 📄 **The page itself, not a summary.** hearth returns the source: headings, tables, code and exact quotes. Built-in tools can give less: Claude Code's WebFetch, for example, hands the model a smaller model's answer about the first 100,000 characters of a page ([docs](https://code.claude.com/docs/en/tools-reference#webfetch-tool-behavior)).
- 🌐 **Pages that need a browser.** Pages built by JavaScript are read in Chrome.
- 📚 **Files, not only web pages.** PDFs (scans by OCR on macOS and Linux), Word, PowerPoint, Excel and CSV, arXiv papers with math, and the captions of long videos.
- 🔎 **Long pages in full.** Read on with an offset, or pass a `query` and get only the passages, rows or fields that match.
- 🆕 **What changed since your model was trained.** Release notes of any PyPI, npm or GitHub project since a date.
- 🔓 **Pages behind a check, with you.** When a site shows a check a person can pass, hearth opens it in Chrome and notifies you. Once you pass it, later reads of that site work.

## Benchmark

We ran this benchmark in Claude Code. hearth is the same MCP server in every agent.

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
  <img src="assets/benchmark3-light.svg" width="560" alt="Correct answers out of 360. Claude Code with its own web tools: Claude Code alone 224, Claude Code + hearth 271. One web tool only: hearth only 293, Tavily 252, Playwright MCP 250, PageSift 189, Wigolo 187, Crawl4AI 186.">
</picture></p>

**How to read it.** The top group is Claude Code with its own web tools (WebFetch, WebSearch and the shell), alone or with hearth added. The bottom group turns those tools off and gives Claude Code just one web tool, to show how each does on its own. Every setup runs at its defaults; the method page also has setups that read through a Chrome profile on your Mac. Under each bar, time, context and cost are each the typical (median) value per question: the seconds it took, how many tokens the model was holding when it answered, and the spend at API prices. Totals leave out runs that hit the time limit without logging a cost: at most 6 of 360 per setup.

**What it shows**
- **Adding hearth made Claude Code right more often and cheaper to run:** 224 → 271 correct with hearth's default settings, costing $0.043 per question instead of $0.049, and $17.94 instead of $19.99 for all 360 questions.
- **The largest gains:** speech late in long videos 10 → 29 of 30, shop pages 14 → 27 of 60, long PDFs 21 → 28 of 30.
- **As Claude Code's only web tool, hearth held its own:** it got 293 of 360 right, against 186 to 252 for five similar tools (Tavily 252, Playwright MCP 250, PageSift 189, Wigolo 187 and Crawl4AI 186). On this benchmark it was clearly ahead of each one. It also had the lowest typical cost ($0.016) and the least context (8k tokens) of the six web tools tested.
- **Where the cost differs:** Playwright cost more on long PDFs (3.3×), data files (5.5×), long videos (6.4×) and find, then read (2.9×), and hearth cost more on package releases (3.4×); on the remaining kinds the gap was under 2×. Figures compare the typical cost per question of each kind.

[Full method, results for each kind of question, statistical tests and caveats](docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14)
<!-- b3-readme:end -->

## Quick start

On a Mac you need Google Chrome, Git and [uv](https://docs.astral.sh/uv/). Docker with Compose is optional and runs local web search. **On Linux**, first install the programs in [hearth on Linux](docs/LINUX.md#install). **On Windows 11**, follow [hearth on Windows](docs/WINDOWS.md) instead. Support for both is new.

```bash
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
hearth setup                        # connect your agents; start local search if Docker runs
hearth scrape https://example.org   # try a read
```

If your shell can't find `hearth`, run `uv tool update-shell` and open a new terminal.

`hearth setup` finds Claude Code, Codex, Cursor, Claude Desktop and Antigravity, and adds hearth to the ones you approve. For any other agent, it prints the command to add as a local (stdio) MCP server. Many agents take it in this form:

```json
{
  "mcpServers": {
    "hearth": { "command": "/Users/you/.local/bin/hearth", "args": ["mcp"] }
  }
}
```

Open a new agent session and ask it to read a page with hearth.

[Install, update and uninstall](docs/USAGE.md#install-and-update) · [Linux](docs/LINUX.md) · [Windows](docs/WINDOWS.md) · [Configuration](docs/CONFIGURATION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

## Tools

| Tool | What it does |
|---|---|
| `scrape` | Reads a URL or file as Markdown. `query` returns only the matching passages, table rows or fields. |
| `batch_scrape` | Reads several URLs in one call. |
| `search` | Searches the web through local SearXNG, reads the first results and returns their matching passages, then the other results. |
| `evidence` | The same search and passages with the size, pages and wait you choose, or asked of pages you name. |
| `save` | Writes a read to a new file, or several reads to a folder. |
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

<p align="center"><picture>
  <source media="(max-width: 600px)" srcset="assets/architecture-narrow.svg">
  <img src="assets/architecture.svg" width="880" alt="How hearth answers an agent. A question is searched on four engines merged into one ranking; a link and a query go straight in. 1, site rules, the cache and one pace per site. 2, the reader that fits: site API, file reader, video captions, plain HTTP or hidden Chrome. 3, a check that the page was really read, with other ways to read it if not, and the reason and next step if it stays unread. 4, build Markdown. 5, fit the reply to the query. In the example the agent gets about 129 of 14,507 words.">
</picture></p>

Every agent and the command line share one local process, so they also share its cache and its pace on each site. A login wall, bot check or rate limit comes back as a status line, not as an empty page. hearth never clicks, types, solves a CAPTCHA, logs in on its own or rotates IP addresses.

[Design](docs/DESIGN.md) · [Security](SECURITY.md) · [For site operators](docs/SITE_OPERATORS.md)

## Contributing

hearth is closed to contributions for now, so pull requests won't be reviewed or merged. You're welcome to fork it and change it however you like under the [Apache-2.0 licence](LICENSE); the [contributing guide](CONTRIBUTING.md) explains the setup and checks.

## Documentation

[User guide](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) · [Benchmarks](docs/BENCHMARKS.md) · [All documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Licensed under [Apache-2.0](LICENSE); keep the licence and [NOTICE](NOTICE) when redistributing. SearXNG (AGPL-3.0) runs as a separate service over HTTP, and certifi (MPL-2.0) is used unmodified.
