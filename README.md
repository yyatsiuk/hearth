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
  <a href="#quick-start">Quick start</a>&ensp;<a href="#tools">Tools</a>&ensp;<a href="#why-hearth">Why&nbsp;hearth</a>&ensp;<a href="#benchmarks">Benchmarks</a>&ensp;<a href="#how-it-works">How&nbsp;it&nbsp;works</a>&nbsp;&nbsp;<a href="docs/README.md">Docs</a>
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

These are the default MCP tools. The CLI also lets you mirror documentation, crawl a site, or find offers for travel, cars, homes, products and jobs. To give an agent those tools, run `hearth mcp --tools all`. [Tools and examples](docs/USAGE.md#tools)

## Why hearth

hearth hands the agent the page itself as Markdown. Pages are rendered in Chrome, and PDFs, Office files and spreadsheets are decoded. A long page is read in parts with an offset, a `query` picks the passages you need, and a page that could not be read comes back with a clear status.

Claude Code's built-in WebFetch does not hand over the page. It gives the first 100,000 characters to a smaller model and returns that model's answer ([WebFetch behaviour](https://code.claude.com/docs/en/tools-reference#webfetch-tool-behavior), [page limit](https://code.claude.com/docs/en/tools-reference#fix-missing-or-outdated-page-content)). When a page redirects to another host, it returns the new URL and no content ([redirects](https://code.claude.com/docs/en/tools-reference#fix-a-failed-webfetch-request)), and it refuses hosts on a blocklist that Anthropic maintains ([domain safety check](https://code.claude.com/docs/en/data-usage#webfetch-domain-safety-check)). On 2026-12-06 we saw it return a 2 MB arXiv PDF as raw bytes that the model could not read.

Codex's built-in web search is on by default in cached mode, which uses an OpenAI-maintained index instead of fetching pages live ([Codex web search](https://learn.chatgpt.com/docs/web-search)). In our test on 2026-12-06, with search set to live, it opened a page and a PDF and found text in both.

## Benchmarks

<details>
<summary>Answers to 150 public fact questions: hearth level with Claude Code's built-in tools (127 and 127)</summary>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/public-questions-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/public-questions-light.svg">
    <img src="assets/public-questions-light.svg" width="540" alt="Answers out of 150, in order: correct, wrong, no answer. hearth 127, 21, 2. Claude Code built-in 127, 21, 2. DuckDuckGo + fetch 111, 8, 31. No tools 93, 27, 30.">
  </picture>
</p>

On 29–30 November 2026, Claude Sonnet 5.5 got the same 150 SimpleQA, SealQA and FRAMES questions, none used in hearth's development, with an 8-turn limit and blind model grading. Using all 15 tools on public sources with paid fallback off, hearth tied Claude Code’s WebSearch and WebFetch. The free DuckDuckGo + fetch pair scored lower and gave no answer on all 21 questions that only hearth got right against it. The model alone got 93 right, so tools could make a difference on the other 57.

Tavily’s credits covered a single run on 50 of those questions. Both hearth and Tavily got 45 of 50 right. Median time per question was 11.0 seconds for hearth and 7.5 seconds for Tavily. [Method and repeats](docs/BENCHMARKS.md#answers-to-public-questions-2026-11-29-and-2026-11-30)

<details>
<summary>Correct answers by question set</summary>

| Tools | SimpleQA (60) | SealQA (45) | FRAMES (45) |
|---|---:|---:|---:|
| hearth | 54 | 32 | 41 |
| Built-ins | 56 | 31 | 40 |
| Free pair | 46 | 25 | 40 |
| No tools | 35 | 24 | 34 |

[Recount the published run](evals/neutral/README.md)

</details>

</details>

### Input tokens added by the tool list

On 30 November 2026, a Claude Sonnet 5.5 turn in Claude Code used 590 input tokens with no MCP server. The bars show what each list added with no tool called. The default is `core`. The public-question run used `all`. [Measurement and baseline](docs/BENCHMARKS.md#cost-of-the-tool-list-2026-11-30)

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/tool-list-cost-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/tool-list-cost-light.svg">
    <img src="assets/tool-list-cost-light.svg" width="540" alt="Input tokens added per idle turn above the 590-token no-server baseline. Default hearth core 2,390. tavily-mcp 3,229. hearth all 5,462.">
  </picture>
</p>

### Where it is weaker

- **Hosted search was faster.** Even the fastest hearth repeat on the matched subset took 8.3 seconds per question at the median. Tavily’s single run took 7.5 seconds.
- **Everyday questions used more input tokens.** On the private panel, hearth averaged 10,613 tokens per question and the built-ins averaged 7,661. [Panel results](docs/evals/builtin-2026-12-02.md#result)
- **Article extraction kept extra text.** On 19 November 2026, Scrapinghub’s body-only scorer measured 82.8% precision (90.2% F1) for hearth on 181 archived articles, against 93.8% (95.8% F1) for Trafilatura and 91.4% (94.7% F1) for Readability.js. The reader keeps captions and comments and also lets some boilerplate through. Part of this corpus was used to develop its extraction rules. [Method and error breakdown](evals/reader-comparison/independent-articles.md)
- **Search coverage depends on free engines.** SearXNG reports which engines answered. Google is outside the default set. [Search troubleshooting](docs/TROUBLESHOOTING.md#search)
- **The project is alpha** and has one maintainer.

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
| Reuse cookies after you pass a check in an ordinary Chrome window | On request | Skip `hearth unlock` or [forget the saved pass](docs/USAGE.md#pages-behind-a-check). |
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
