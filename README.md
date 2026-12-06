<p align="center">
  <img src="assets/hearth-icon.svg" width="96" height="96" alt="">
</p>

<h1 align="center">hearth</h1>

<p align="center">A local web reader and search tool for coding and research agents.</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <img alt="Python 3.12 and 3.13" src="https://img.shields.io/badge/python-3.12%20%7C%203.13-3776AB">
  <img alt="Platform: macOS" src="https://img.shields.io/badge/platform-macOS-555555">
  <img alt="MCP server over stdio" src="https://img.shields.io/badge/MCP-stdio-E65100">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-yellow">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-the-agent-gets">Tools</a> ·
  <a href="#how-well-it-works">Benchmarks</a> ·
  <a href="#how-it-works">Design</a> ·
  <a href="docs/README.md">Docs</a>
</p>

Give hearth a URL and your agent gets Markdown. Give it a question and it can search the web, read the results and quote the passages it found, with links back to the sources. The reader runs on your Mac. Public reads and search need no API key.

## Quick start

On a Mac with Google Chrome, Git and [uv](https://docs.astral.sh/uv/) on your `PATH`, run the installer.

```bash
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
```

Try `hearth scrape https://example.org`. The reader uses your installed Chrome in a separate profile. For web search, start Docker with Compose and run `hearth setup` to start local SearXNG. If you already run SearXNG, you can use that server. [Setup and updates](docs/USAGE.md#install-and-update) · [Troubleshooting](docs/TROUBLESHOOTING.md)

### Connect an agent

Interactive `hearth setup` shows the entries for Claude Code, Codex, Cursor and Claude Desktop and saves the ones you approve. Open a new agent session to use them. For another MCP client, set its command to the absolute path from `command -v hearth` and its arguments to `["mcp"]` (stdio). [Client configurations](docs/USAGE.md#connect-an-agent)

## What the agent gets

- **Read a page or a file.** `scrape` returns headings, links, tables and code. It also reads PDFs (including scans on macOS), Office files, arXiv papers with math, and video captions. Pass a `query` to select passages, table rows or data fields. A long reply gives the offset to continue. Use `batch_scrape` for several URLs.
- **Research a question.** `evidence` returns excerpts with their sources and available dates. `search` lists results and reports which engines answered. Set `deep=true` to read the first results, too.
- **Check what changed.** `changes` reads release notes for PyPI, npm and GitHub projects since a date. This excerpt comes from a recorded FastAPI lookup.

```text
$ hearth changes pypi:fastapi --since 2026-10-01
Changes: fastapi (PyPI) · current 0.165.0, released 2026-11-18
Releases since 2026-10-01: 51 · with GitHub release notes: 51 · notes shown here: 14
Sources: https://pypi.org/simple/fastapi/ · … · read 2026-12-02 20:06 UTC
…
## 0.165.0 · 2026-11-18
### Features
* ✨ Add configurable form parsing limits. …
```

These are the default MCP tools. The CLI also lets you mirror documentation, crawl a site, or find offers for travel, cars, homes, products and jobs. To give an agent those tools, run `hearth mcp --tools all`. [Tools and examples](docs/USAGE.md#tools)

## How well it works

### Answering public questions

On November 29–30, 2026, Claude Sonnet 5.5 tried the same 150 questions under each condition shown below. The questions came from SimpleQA, SealQA and FRAMES and were held out of hearth’s development. Each run used the same prompt and an eight-turn limit. A model graded the answers blind to the tools used.

<p align="center">
  <img src="assets/public-questions.svg" width="540" alt="Correct answers out of 150 in the first run. Hearth 127, Claude Code built-in search and fetch 127, DuckDuckGo plus fetch 111, no tools 93.">
</p>

Hearth used public reads with paid fallback off and tied Claude Code’s WebSearch and WebFetch. The free DuckDuckGo and fetch servers gave fewer wrong answers than hearth (8 versus 21) but left 31 questions unanswered.

Tavily's credits covered 50 of the same questions. Tavily and hearth each answered 45 correctly. In that run the median time per question was 7.5 seconds for Tavily and 11.0 for hearth. [Method, repeats and results](docs/BENCHMARKS.md#answers-to-public-questions-2026-11-29-and-2026-11-30) · [Recount the scores](evals/neutral/README.md)

### Extracting article text

On November 19, 2026, Scrapinghub's scorer compared the output with reference bodies for 181 archived news articles. Hearth scored 90.2% F1, behind Trafilatura (95.8%) and Readability.js (94.7%). Hearth keeps captions and comments that the scorer treats as extra text, and it also lets some boilerplate through. Part of this corpus was used to develop hearth's extraction rules. [Method and error breakdown](evals/reader-comparison/independent-articles.md)

The benchmark index also covers tool-list token costs, official statistics, and comparisons on questions hearth was developed against. [All benchmarks](docs/BENCHMARKS.md)

## How it works

The CLI and MCP clients share a local daemon over a Unix socket. It owns the cache, Chrome and the pace of requests to each site. A GitHub URL can go to the site API, a PDF to the file reader, and a scripted page to Chrome. A detected login wall, bot check or rate limit comes back in the reply with its status. [Reader design](docs/DESIGN.md)

<p align="center">
  <img src="assets/architecture.svg" width="880" alt="The CLI and agent sessions share one local daemon over a Unix socket. It manages site access, pacing, readers, Chrome, the SQLite cache and SearXNG.">
</p>

All reads follow host policy and pacing. Crawls also consult `robots.txt`. Individual URL reads skip that check. By default, hearth retries a detected visitor check once in a separate browser and can look for an archived or open-access copy. The reply labels a substitute and gives its date when available. Looking up a copy sends the URL to the archive or open-access service. Reads through your own signed-in Chrome and paid Firecrawl recovery both require opt-in. [Access settings](docs/CONFIGURATION.md) · [Browser recovery](docs/BROWSER_RECOVERY.md) · [Connected browser](docs/CONNECTED_BROWSER.md)

## Compatibility

macOS supports the full reader. CI runs on macOS with Python 3.13. Python 3.12 is also supported. Debian can run the reader with headless Chromium. Scanned-PDF OCR, hidden-window Chrome and interactive unlock require macOS. Windows is unsupported. [Debian setup and limits](docs/USAGE.md#linux-setup)

During the 0.x series, a minor release may change a CLI command or flag, an MCP tool or argument, or a configuration key. Patch releases preserve these interfaces. The daemon protocol, cache format and Python modules are internal. [Changelog](CHANGELOG.md)

## Documentation

[User guide](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) · [All documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Code of conduct](CODE_OF_CONDUCT.md)

## Licence

Keep the [Apache-2.0 licence](LICENSE) and [NOTICE](NOTICE) when redistributing hearth. Its runtime dependencies are permissively licensed except for unmodified certifi (MPL-2.0). SearXNG (AGPL-3.0) runs as a separate service over HTTP.
