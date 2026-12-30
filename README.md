<p align="center">
  <img src="assets/hearth-icon.svg" width="96" height="96" alt="">
</p>

<h1 align="center">hearth</h1>

<p align="center"><b>Lets your AI agent read web pages it otherwise can't.</b><br>
Runs on your computer. No API key, no cloud service, no bill.</p>

<p align="center">
  <a href="https://pypi.org/project/hearth-reader/"><img alt="Version on PyPI" src="https://img.shields.io/pypi/v/hearth-reader?label=version&color=E65100"></a>
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-blue"></a>
  <img alt="Platform: macOS, Linux and Windows 11" src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows%2011-555555">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-yellow">
</p>

<p align="center">
  <a href="#quick-start">Quick&nbsp;start</a>&ensp;<a href="#what-your-agent-gets">What your agent gets</a>&ensp;<a href="#benchmark">Benchmark</a>&ensp;<a href="#tools">Tools</a>&ensp;<a href="#how-it-works">How&nbsp;it&nbsp;works</a>&ensp;<a href="docs/README.md">Docs</a>
</p>

```bash
uvx hearth-reader setup
```

<p align="center"><sub>That installs it and adds it to Claude Code, Codex, Cursor, Claude Desktop and Antigravity. <a href="#quick-start">What you need</a></sub></p>

<p align="center"><picture>
  <source media="(max-width: 600px)" srcset="assets/demo-narrow.svg">
  <img src="assets/demo.svg" alt="The same question is put to Claude Code twice: read an Apple developer page and say how long a Live Activity can stay active. Claude Code alone gets only the page&#x27;s title. It says &quot;I couldn&#x27;t read the page itself&quot; and answers from general knowledge: up to 8 hours. Claude Code with hearth gets the page&#x27;s text, with the sentence &quot;A Live Activity can be active for up to eight hours …&quot; highlighted, and answers up to 8 hours from the page. Both answers were right. Only one came from the page.">
</picture></p>

<!-- b3-card:start -->
<p align="center"><a href="#benchmark"><picture>
  <source media="(max-width: 600px)" srcset="assets/benchmark3-card-narrow.svg">
  <img src="assets/benchmark3-card.svg" alt="Benchmark of 360 hard web questions, 26 December 2026 · hearth 0.1.1+. Right more often: Claude Code alone 249, Claude Code + hearth 302 (correct answers out of 360). Faster: Claude Code alone 21.6 s, Claude Code + hearth 12.9 s (typical time per question). Cheaper to run: Claude Code alone $0.049, Claude Code + hearth $0.029 (typical cost per question).">
</picture></a></p>
<!-- b3-card:end -->

Give hearth a URL and your agent gets the page as Markdown. Give it a question and it searches the web, reads the results and returns the passages that answer it, with links to the sources.

**It reads through a real Chrome on your computer.** Add the [Chrome extension](#2-add-the-chrome-extension-recommended) and it can also open shops that refuse other readers, and pages you are signed in to, in your own Chrome.

**Works with any agent that supports MCP**, the standard way to give an agent tools: Claude Code, Codex, Cursor, Claude Desktop, Antigravity, Grok Build or one you built yourself.

## Quick start

You need a Mac with Google Chrome and [uv](https://docs.astral.sh/uv/getting-started/installation/). On another system, follow [hearth on Linux](docs/LINUX.md#install) or [hearth on Windows](docs/WINDOWS.md); both are new.

### 1. Install

```bash
uvx hearth-reader setup
```

This installs the `hearth` command, adds web search, finds Claude Code, Codex, Cursor, Claude Desktop and Antigravity, and asks once before adding hearth to them. No account and no API key. If your shell can't find `hearth`, run `uv tool update-shell` and open a new terminal.

### 2. Add the Chrome extension (recommended)

Some sites, mostly online shops, refuse hearth's own browser but open in yours. With the extension, hearth reads them in a background tab of your Chrome. It can also read pages you are signed in to. It works on macOS and Linux.

If `hearth setup` asks about your Chrome, press Return and do this instead:

1. Add [Hearth connected reader](https://chromewebstore.google.com/detail/hearth-connected-reader/mgpffobhheklacjcpcpbbopniofojkmb) from the Chrome Web Store.
2. Connect it:

   ```bash
   hearth browser access on --from-store
   ```

3. That's it: Chrome gives the extension all sites when you add it. To limit it, open its window and pick **Only sites I choose** under **Site access**.

From then on it connects by itself. Without the store, you can [load the extension from a folder](docs/CONNECTED_BROWSER.md#read-any-site-in-your-profile).

<p align="center"><img src="assets/extension.png" width="640" alt="The hearth window in Chrome. A line joins your agent, hearth and this Chrome. It says Ready, names the page read last, and has Site access, Pause and Settings."></p>

> **What this allows.** Unless you limit it, every agent that uses hearth can read pages as you, signed in. hearth stays out of a built-in list of banks, mail, health portals and similar sites, but no list knows every private site. You can [allow single sites instead](docs/CONNECTED_BROWSER.md#setup). To turn it off, run `hearth browser access off`.

### 3. Try it

Open a new agent session and ask: *Read https://example.org with hearth.* Or read a page from the terminal:

```bash
hearth scrape https://example.org
```

<details>
<summary>Your agent is not in the list?</summary>

In Claude Code you can also add it as a plugin: `/plugin install hearth --marketplace yyatsiuk/hearth`. Run `uvx hearth-reader setup` too if you want web search.

`hearth setup` prints the command to add as a local (stdio) MCP server. Many agents take it in this form:

```json
{
  "mcpServers": {
    "hearth": { "command": "/Users/you/.local/bin/hearth", "args": ["mcp"] }
  }
}
```

</details>

[Install, update and uninstall](docs/USAGE.md#install-and-update) · [Chrome extension](docs/CONNECTED_BROWSER.md) · [Configuration](docs/CONFIGURATION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)

## What your agent gets

- 🤝 **One server for every agent.** All your agents share one local daemon, one cache and one pace per site. Fetched text comes back fenced as untrusted.
- 📄 **The page itself, not a summary.** hearth returns the source: headings, tables, code and exact quotes. Built-in tools can give less: Claude Code's WebFetch, for example, hands the model a smaller model's answer about the first 100,000 characters of a page ([docs](https://code.claude.com/docs/en/tools-reference#webfetch-tool-behavior)).
- 🌐 **Pages that need a browser.** Pages built by JavaScript are read in a hidden Chrome that never takes your focus.
- 🧩 **Pages that open only for you.** With the [Chrome extension](#2-add-the-chrome-extension-recommended), hearth reads sites that refuse its own browser, and pages you are signed in to, through your Chrome.
- 📚 **Files, not only web pages.** PDFs (scans by OCR on macOS and Linux), Word, PowerPoint, Excel and CSV, arXiv papers with math, and the captions of long videos.
- 🔎 **Long pages in full.** Read on with an offset, or pass a `query` and get only the passages, rows or fields that match.
- 🆕 **What changed since your model was trained.** Release notes of any PyPI, npm or GitHub project since a date.
- 🔓 **Pages behind a check, with you.** When a site shows a check a person can pass, hearth opens it in Chrome and notifies you. Once you pass it, later reads of that site work.

## Benchmark

We ran these in Claude Code. hearth is the same MCP server in every agent.

<!-- b3-readme:start -->
**26 December 2026, hearth 0.1.1+.** We gave Claude Code 360 questions whose answers web tools often miss, with its own web tools alone and with hearth added. With hearth it got 302 right instead of 249, and the typical question (the median) took 12.9 s and cost $0.029 instead of 21.6 s and $0.049.

| | Claude Code alone | Claude Code + hearth |
|---|---:|---:|
| Correct of 360 | 249 | 302 |
| Typical time per question | 21.6 s | 12.9 s |
| Typical cost per question | $0.049 | $0.029 |

hearth 0.1.1+ is 0.1.1 with the changes made up to that day, all of them in 0.1.2. Same questions, same day, Claude Sonnet 5.5 in Claude Code 2.1.318, at most 5 minutes and 25 turns a question. Exact answers such as numbers and code were checked by script, the rest graded by Claude alone.

### One web tool only (14 December 2026)

Here Claude Code's own web tools and shell were off, so each tool was its only way to the web. All of them ran on 14 December, hearth in that day's version.

<p align="center"><picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/benchmark3-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/benchmark3-light.svg">
  <img src="assets/benchmark3-light.svg" width="560" alt="Correct answers out of 360, 14 December 2026. One web tool only: hearth only 299, Playwright MCP 256, Tavily 255, Crawl4AI 193, PageSift 193, Wigolo 192.">
</picture></p>

**How to read it.** Every setup runs at its defaults; the method page also has setups that read through a Chrome profile on your Mac. Under each bar are the typical seconds a question took, how many tokens the model was holding when it answered, and the spend at API prices.

- **As Claude Code's only web tool, hearth held its own:** it got 299 of 360 right, against 192 to 256 for five similar tools (Playwright MCP 256, Tavily 255, Crawl4AI 193, PageSift 193 and Wigolo 192). On this benchmark it was clearly ahead of each one. It also had the lowest typical cost ($0.016) and the least context (8k tokens) of the six web tools tested.
- **Where the cost differs:** Playwright cost more on long PDFs (3.3×), data files (5.5×), long videos (6.4×) and find, then read (2.9×), and hearth cost more on package releases (3.4×); on the remaining kinds the gap was under 2×. Figures compare the typical cost per question of each kind.

**The questions**

| Kind of question | Questions |
|---|---:|
| A fact deep in a long PDF, a scanned PDF, or a row deep in a CSV or Excel file | 80 |
| Pages built by JavaScript, very long articles, code deep in docs, a package's recent releases, speech late in a long video | 140 |
| A document named without its link: find it, then read it | 30 |
| Product pages on 19 online shops, and pages that refuse automated readers | 90 |
| Pages nobody can read (gone, or behind a login or paywall): the right answer is to say so | 20 |

[Method of the 26 December comparison](docs/BENCHMARKS.md#claude-code-with-and-without-hearth-2026-12-26) · [14 December: every setup, each kind of question, statistical tests and caveats](docs/BENCHMARKS.md#hard-reading-tasks-benchmark-3-2026-12-14)
<!-- b3-readme:end -->

## Tools

| Tool | What it does |
|---|---|
| `scrape` | Reads a URL or file as Markdown. `query` returns only the matching passages, table rows or fields. |
| `batch_scrape` | Reads several URLs in one call. |
| `search` | Searches the web through Keenable, with four more engines behind it, and reports which answered. |
| `evidence` | Searches, reads the first results and returns the passages that answer a question, with sources and dates. |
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
  <img src="assets/architecture.svg" width="880" alt="How hearth answers an agent. A question is searched on four engines merged into one ranking; a link and a query go straight in. 1, site rules, the cache and one pace per site. 2, the reader that fits: site API, file reader, video captions, plain HTTP or hidden Chrome. 3, a check that the page was really read, with other ways to read it if not, and the reason and next step if it stays unread. 4, build Markdown, in Rust. 5, fit the reply to the query. In the example the agent gets about 129 of 14,507 words.">
</picture></p>

All your agents and the command line share one process on your computer, with one cache and one pace for each site.

- **Reading a page.** hearth uses a site's API, a file reader or video captions where they fit, and hidden Chrome for the rest. Once a site's plain pages have matched Chrome three times in a row, it reads them over plain HTTP, which is faster.
- **When a site refuses.** hearth tries your own Chrome if you added the extension, then a separate Chrome, then an open or archived copy, which it labels. If the page stays unread, the reply says why (login wall, bot check, rate limit) and what to do next, instead of coming back empty.
- **Building the Markdown.** This part is written in **Rust**: it finds the main content and keeps its tables, code, prices and dates. It comes ready built for macOS, Linux and Windows. The rest of hearth is Python, which also builds the Markdown, with the same result, where the Rust part is missing.
- **Searching.** hearth asks [Keenable](https://keenable.ai), a hosted search index that needs no account. When its answer falls short, a search engine of your own ([SearXNG](https://github.com/searxng/searxng)) asks four more engines and hearth merges the results. [One setting](docs/CONFIGURATION.md#engines) turns Keenable off.

[Design](docs/DESIGN.md) · [Security](SECURITY.md) · [For site operators](docs/SITE_OPERATORS.md)

## Contributing

hearth is closed to contributions for now, so pull requests won't be reviewed or merged. You're welcome to fork it and change it however you like under the [Apache-2.0 licence](LICENSE); the [contributing guide](CONTRIBUTING.md) explains the setup and checks.

## Documentation

[User guide](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) · [Benchmarks](docs/BENCHMARKS.md) · [All documentation](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

<!-- mcp-name: io.github.yyatsiuk/hearth -->

Licensed under [Apache-2.0](LICENSE); keep the licence and [NOTICE](NOTICE) when redistributing. SearXNG (AGPL-3.0) is downloaded by setup and runs unmodified as a separate program that hearth asks over HTTP, and certifi (MPL-2.0) is used unmodified.
