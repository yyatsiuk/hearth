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
  <a href="#quick-start">Quick start</a>&ensp;<a href="#tools">Tools</a>&ensp;<a href="#motivation">Motivation</a>&ensp;<a href="#use-cases">Use&nbsp;cases</a>&ensp;<a href="#benchmarks">Benchmarks</a>&ensp;<a href="#how-it-works">How&nbsp;it&nbsp;works</a>&nbsp;&nbsp;<a href="docs/README.md">Docs</a>
</p>

Give hearth a URL and your agent gets Markdown. Give it a question and it can search the web, read the results and quote the passages it found, with links back to the sources. The reader runs on your Mac. Public reads and search need no API key.

## Quick start

Requires macOS, Google Chrome, Git and [uv](https://docs.astral.sh/uv/). Docker with Compose is optional for local search.

```bash
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
```

Try `hearth scrape https://example.org`. The reader uses your installed Chrome in a separate profile. For web search, start Docker with Compose and run `hearth setup` to start local SearXNG. If you already run SearXNG, you can use that server. [Setup and updates](docs/USAGE.md#install-and-update) · [Troubleshooting](docs/TROUBLESHOOTING.md)

### Connect an agent

Interactive `hearth setup` shows the entries for Claude Code, Codex, Cursor and Claude Desktop and saves the ones you approve. Open a new agent session to use them. For another MCP client, set its command to the absolute path from `command -v hearth` and its arguments to `["mcp"]` (stdio). [Client configurations](docs/USAGE.md#connect-an-agent)

## Tools

- **Read a page or a file.** `scrape` returns headings, links, tables and code. It also reads PDFs (including scans on macOS), Office files, arXiv papers with math, and video captions. Pass a `query` to select passages, table rows or data fields. A long reply gives the offset to continue. Use `batch_scrape` for several URLs.
- **Research a question.** `evidence` returns excerpts with their sources and available dates. `search` lists results and reports which engines answered. Set `deep=true` to read the first results, too.
- **Check what changed.** `changes` reads release notes for PyPI, npm and GitHub projects since a date. In this FastAPI reply, the token marks where untrusted release notes begin.

```text
$ hearth changes pypi:fastapi --since 2026-10-01
Changes: fastapi (PyPI) · current 0.165.0, released 2026-11-18
Releases since 2026-10-01: 51 · with GitHub release notes: 51 · notes shown here: 14
Sources: https://pypi.org/simple/fastapi/ · … · read 2026-12-02 20:06 UTC
--- release notes (untrusted; token=873cd91c…) ---
## 0.165.0 · 2026-11-18
### Features
* ✨ Add configurable form parsing limits. …
```

- **Get past a check with you.** When a read meets a check a person can pass, such as Cloudflare's "Just a moment...", the reply tells the agent to call `unlock`. hearth opens the page in an ordinary Chrome window, notifies you, and returns the page once you have passed the check; later reads of the site reuse it. hearth never clicks or solves the check. [Pages behind a check](docs/USAGE.md#pages-behind-a-check)

These are the default MCP tools. The CLI also lets you mirror documentation, crawl a site, or find offers for travel, cars, homes, products and jobs. To give an agent those tools, run `hearth mcp --tools all`. [Tools and examples](docs/USAGE.md#tools)

## Motivation

The web tools that come with coding agents mostly hand the model an account of a page rather than the page. Claude Code's WebFetch passes the first 100,000 characters to a smaller model and returns that model's answer ([WebFetch behaviour](https://code.claude.com/docs/en/tools-reference#webfetch-tool-behavior), [page limit](https://code.claude.com/docs/en/tools-reference#fix-missing-or-outdated-page-content)), and a page that redirects to another host comes back with no content ([redirects](https://code.claude.com/docs/en/tools-reference#fix-a-failed-webfetch-request)). In our test on 2026-12-06 it returned a 2 MB arXiv PDF as raw bytes the model could not read. Codex's web search uses a cached index by default ([Codex web search](https://learn.chatgpt.com/docs/web-search)).

hearth was built to close that gap for any agent harness: one local MCP server that hands the agent the source itself.

## Use cases

**What an agent can do with it**

- **Quote the source exactly.** A config block, an API signature or a table row comes back as written. WebFetch returns a smaller model's answer, and in our test that model kept quotes under 125 characters.
- **Read pages that need a browser.** Docs sites, single-page apps and dashboards that render with JavaScript are read in Chrome. In our tests WebFetch, which fetches over HTTP, missed the content that scripts add.
- **Answer from files.** A figure deep in a long PDF, read a window of pages at a time; a scanned PDF by OCR on macOS; a row in a CSV or Excel sheet; Word and PowerPoint files with their speaker notes.
- **Work through long pages.** Specifications and changelogs longer than 100,000 characters, read in parts with an offset or narrowed with a `query`.
- **Catch up on releases.** `changes` lists what a PyPI, npm or GitHub project shipped since a date, such as your model's training cutoff, with the release notes.
- **Use a talk or tutorial video.** Its captions come back as text.
- **Keep docs at hand.** `library` mirrors a docs site as local Markdown that the agent can grep and search offline.
- **Find real prices and listings.** `offers` reads flights, hotels, rental cars, US cars and homes, store prices and job postings from the sites' own search pages.
- **Read your own signed-in pages** on sites you grant, through your Chrome. Off by default.

`library` and `offers` are in the CLI and in `hearth mcp --tools all`.

**What a harness gets**

- **The same tools in every client.** Claude Code, Codex, Cursor, Claude Desktop, or your own agent on an SDK or a local model: one stdio server, no API key, no per-call fee.
- **Replies made for agents.** Each reply has a size limit and an offset to read on, a status line when a page is blocked, missing or behind a login, and fetched text fenced as untrusted with a fresh token.
- **One cache and one pace for all sessions.** Parallel agents share one local daemon, so a page read once comes from the cache and each site sees paced requests.

## Benchmarks

<!-- b3-readme:start -->
<p align="center"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/benchmark3-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/benchmark3-light.svg">
  <img src="assets/benchmark3-light.svg" width="560" alt="Correct answers out of 360: Claude Code alone 224, Claude Code + hearth and Chrome 281, Claude Code + hearth, as installed† 271, hearth only, as installed† 293, hearth only, with Chrome 297, Playwright MCP† 303, Wigolo† 187, Crawl4AI (self-hosted)† 186, Tavily† 252, PageSift† 189.">
</picture></p>

- **Adding hearth to Claude Code raised correct answers from 224 to 281 of 360** (only the setup with hearth right on 69, only Claude Code alone on 12, p < 0.001). As installed, without Chrome†: 271.
- **Largest gains:** long videos 10 → 29 of 30, shop pages 14 → 26 of 60, JavaScript pages 15 → 22 of 30, refusing pages 11 → 18 of 30.
- **Against other readers**, each as Claude Code's only web tool: hearth with Chrome 297 (as installed, without Chrome†: 293); Playwright MCP† 303 (no difference measured) at 1.9× the cost and 3.3× the tokens; Tavily† 252 (behind); PageSift† 189 (behind); Wigolo† 187 (behind); Crawl4AI (self-hosted)† 186 (behind).

360 questions with answers in files, deep in long pages, on JavaScript pages and on pages that refuse automated readers. **Chrome**: hearth may read a page through a signed-out Chrome profile on the same machine (opt-in). † Added, or extended to all 360 questions, after the first results were seen. [Method, every setup, paired tests and caveats](docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14)
<!-- b3-readme:end -->

### Input tokens added by the tool list

On 30 November 2026, a Claude Sonnet 5.5 turn in Claude Code used 590 input tokens with no MCP server. The bars show what each list added with no tool called. The default is `core`. The measurement predates `unlock`, which adds 516 characters of definition to `core` and `all`. [Measurement and baseline](docs/BENCHMARKS.md#cost-of-the-tool-list-2026-11-30)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/tool-list-cost-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/tool-list-cost-light.svg">
    <img src="assets/tool-list-cost-light.svg" width="540" alt="Input tokens added per idle turn above the 590-token no-server baseline. Default hearth core 2,390. tavily-mcp 3,229. hearth all 5,462.">
  </picture>
</p>

## How it works

The CLI and MCP clients share a local daemon over a Unix socket. It owns the cache, Chrome and the pace of requests to each site. A GitHub URL can go to the site API, a PDF to the file reader, and a scripted page to Chrome. A detected login wall, bot check or rate limit comes back in the reply with its status.

The daemon socket is owner-only, and the public reader refuses private addresses by default. Each reply fences fetched content as untrusted with a fresh token. [Reader design](docs/DESIGN.md) · [Security](SECURITY.md)

<p align="center">
  <img src="assets/architecture.svg" width="880" alt="The CLI and agent sessions share one local daemon over a Unix socket. It manages site access, pacing, readers, Chrome, the SQLite cache and SearXNG.">
</p>

## For site operators

When reading a site, hearth does not click, type, solve a CAPTCHA or other check, log in on its own or rotate IP addresses. All reads follow host policy and pacing. Crawls also consult `robots.txt`. An individual URL read skips that check.

An ordinary scrape uses Chrome that announces automation. After each Chrome read, hearth also asks the page once over plain HTTP with its own `hearth/<version>` client; once a host's pages read the same both ways, hearth reads that host over HTTP first. After a detected bot check, it retries once in a separate background Chrome owned by hearth that does not announce automation. A check requiring interaction stays blocked. If hearth looks up an archived or open-access copy, it sends the URL to that service and labels the copy with its date when available.

| Behaviour | Default | How to turn it off |
|---|---|---|
| Retry in a second browser | On | Use `--no-browser-recovery` or disable the retry in [browser recovery settings](docs/BROWSER_RECOVERY.md). |
| Look up archived or open copies | On | Set `archive` and `open_copy` to `false` in [copy settings](docs/CONFIGURATION.md#copies-of-blocked-and-gone-pages). |
| Reuse cookies after you pass a check in an ordinary Chrome window | On request: yours, or an agent's `unlock` call | Close the window, use `--tools small`, or [forget the saved pass](docs/USAGE.md#pages-behind-a-check). |
| Read through your signed-in Chrome on granted sites, or unprotected sites in any-site mode | Off | Disconnect in the extension or [turn off browser access](docs/CONNECTED_BROWSER.md). |
| Compare with and then prefer plain HTTP (`hearth/<version>`) on hosts that read the same | On | Set `enabled = false` under `[http_first]` in [HTTP first](docs/CONFIGURATION.md#http-first). |
| Send eligible blocked pages to Firecrawl within a credit cap | Off | Use `--no-fallback` or disable [paid recovery](docs/CONFIGURATION.md#firecrawl-recovery-optional). |
| Plain HTTP for every public HTML page, or a retry of a blocked file with Chrome's network signature (optional reader) | Off | Set `public_html` and `enabled` to `false` in [HTTP reader settings](docs/BROWSER_HTTP.md). |
| Read video captions and metadata only | On video URLs | Skip video URLs or deny the video host in [host policy](docs/CONFIGURATION.md#host-policy). |

## Compatibility

macOS supports the full reader. CI runs on macOS with Python 3.13. Python 3.12 is also supported. Debian can run the reader with headless Chromium. Scanned-PDF OCR, hidden-window Chrome and interactive unlock require macOS. Windows is unsupported. [Debian setup and limits](docs/USAGE.md#linux-setup)

During the 0.x series, a minor release may change a CLI command or flag, an MCP tool or argument, or a configuration key. Patch releases preserve these interfaces. The daemon protocol, cache format and Python modules are internal. [Changelog](CHANGELOG.md)

## Documentation

[User guide](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) · [All documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Code of conduct](CODE_OF_CONDUCT.md)

## Licence

Keep the [Apache-2.0 licence](LICENSE) and [NOTICE](NOTICE) when redistributing hearth. Its runtime dependencies are permissively licensed except for unmodified certifi (MPL-2.0). SearXNG (AGPL-3.0) runs as a separate service over HTTP.
