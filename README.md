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
  <a href="#how-it-works">How it works</a> ·
  <a href="docs/README.md">Docs</a>
</p>

hearth gives an AI agent the web as clean Markdown, whether the agent writes code or
researches a question. It works with Claude Code, Codex, Cursor, Claude Desktop or any MCP
client, runs on your own Mac, and needs no API key or hosted service between your agent and
the web.

- **It reads more than web pages.** Pages rendered in Chrome, PDFs (scanned ones too),
  Word, PowerPoint and Excel files, arXiv papers with their math, video captions, and the
  APIs of GitHub, PyPI, npm, Hacker News, Stack Exchange and Hugging Face.
- **One call answers a question.** `evidence` searches, reads the first results and returns
  the passages that bear on the question, each with its source and dates.
- **Long pages fit a context window.** A `scrape` reply holds 30,000 characters and says
  where to continue. With `query` it returns only the matching passages, table rows or JSON
  fields.
- **It knows what shipped after your model was trained.** `changes` lists a project's
  releases since a date, with their notes.
- **It finds prices and listings behind search pages.** Flights, hotels, rental cars, cars
  for sale, homes, store prices and job postings, with `hearth offers`.
- **It says when it failed.** A detected bot check, login wall, rate limit or empty search
  comes back as that, with what to try next. Detection is heuristic; the
  [recovery evaluation](docs/evals/browser-recovery-2026-11-20.md) records one miss.

A reply as the agent reads it, shortened (links and repeated notes left out):

```text
$ hearth changes pypi:fastapi --since 2026-10-01
Changes: fastapi (PyPI) · current 0.165.0, released 2026-11-18
Releases since 2026-10-01: 51 · with GitHub release notes: 51 · notes shown here: 14
Sources: https://pypi.org/simple/fastapi/ · … · read 2026-12-02 20:06 UTC
--- release notes (untrusted; token=873cd91c…) ---
## 0.165.0 · 2026-11-18
### Features
* ✨ Add configurable form parsing limits. …
…
## 0.162.0 · 2026-10-23
Omitted boolean model fields are excluded from `model_dump(exclude_unset=True)`, …
### Breaking Changes
* 🐛 Restore default handling for omitted boolean form fields. …
…
```

Version 0.1.0 is alpha.

## Quick start

On a Mac with Google Chrome, Git and [uv](https://docs.astral.sh/uv/) on your `PATH`,
one command installs the reader. hearth runs on Python 3.13 (3.12 also works), and uv
installs it if needed. Put uv's tool
directory on your `PATH` so your shell can find `hearth`.

```bash
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
```

You can now run `hearth scrape https://example.org`. hearth uses your installed Chrome
in a separate profile and downloads no browser. On one Apple silicon Mac, a cold install
from a local source copy took about 4 seconds, excluding the Git clone. The first page
took 3.2 seconds with the daemon and Chrome starting, and the next uncached page took 1.2 seconds.

Run `hearth setup` to add web search. With Docker and Compose running, setup starts
SearXNG by default and prints its address and Compose project. On the same Mac the image
was about 100 MB to download and 272 MB on disk. The reader install itself downloaded
about 101 MiB including Python. Its files totalled 654 MB across the tool, Python and
uv's cache.

`hearth setup --no-search` checks the reader and skips Docker. You can also configure
your own SearXNG server for search and for `evidence` without URLs. Interactive setup
shows each agent registration and saves it if you agree. Open a new agent session afterwards.

Chrome closes after 2 minutes idle and the daemon after 30. Run `hearth daemon stop`
to stop both immediately. The search container keeps running separately. To stop it,
run the following with the project name printed by setup in place of `PROJECT`.

```bash
(cd "${HEARTH_HOME:-$HOME/.hearth}/search" && docker compose -p PROJECT stop)
```

To update the package and its search service, run `uv tool upgrade --compile-bytecode hearth-reader && hearth setup`.
After a package-only upgrade, run `hearth doctor` to see whether `hearth setup` is needed to refresh search settings.
Linux (Debian) works with limits and is not tested in CI ([Compatibility](#compatibility)). Windows is unsupported.
If something fails, run `hearth doctor`, then see
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

Run `hearth reads` to see which sites agents read and the UTC time span on record.
Use `hearth reads --by client` to group by agent session or `--by day --site HOST` for one site's history.
Daily records cover 90 days. `--json` prints groups and `--raw` prints individual records.

## Connect an agent

`hearth setup --register` offers the registrations again, and `hearth setup --dry-run`
prints the plan without changing anything. Any other MCP client runs `hearth mcp` over
stdio, given the absolute path of the installed `hearth`:

```json
{ "mcpServers": { "hearth": { "command": "/absolute/path/to/hearth", "args": ["mcp"] } } }
```

[docs/USAGE.md](docs/USAGE.md#connect-an-agent) has the Codex, Cursor and Claude Desktop
entries.

## What the agent gets

By default the server lists five tools, the `core` set:

| Tool | What it does | Example call |
|---|---|---|
| `evidence` | Searches, reads up to five of the first results, and returns the passages that bear on the question with their sources and dates. `urls` asks known pages instead. | `evidence(question="What is the latest stable version of pydantic?")` |
| `scrape` | Reads one URL as Markdown. `query` returns matching passages, table rows or JSON fields; `section` and `offset` read part of a long page. | `scrape(url="https://arxiv.org/abs/1706.03762", query="number of attention heads")` |
| `search` | Web search with a health line for each engine. `deep` reads the first results and shows a matching passage from each. | `search(query="postgres advisory lock vs select for update", deep=true)` |
| `changes` | Releases of a PyPI, npm or GitHub project since a date, newest first, with the project's release notes. | `changes(target="pypi:fastapi", since="2025-06-01")` |
| `batch_scrape` | Reads several URLs in one call, with passages for one shared question, or saves them to a folder. | `batch_scrape(urls=["https://a.example", "https://b.example"], query="pricing")` |

`hearth mcp --tools research` adds `batch_search` (up to ten searches in one call).
`hearth mcp --tools all` lists all fifteen tools: it also adds `outline`, `map`, `crawl`,
`crawl_status`, four tools for a local mirror of documentation, and `offers` for priced listings. [MCP tool sets](docs/CONFIGURATION.md#mcp-tool-sets) says how to choose a set.

Every tool is also a command (`hearth scrape URL`, `hearth evidence "question"`) that
talks to the same local daemon; [docs/USAGE.md](docs/USAGE.md) lists them all.

## What it reads

- Web pages, rendered in Google Chrome hidden in the background, cut to the main content
  with headings, tables, code and links. Hosts whose pages read the same over plain HTTP are
  read without the browser.
- PDF files a window of pages at a time, scanned ones by on-device OCR (macOS only); Word,
  PowerPoint and Excel files.
- Data files and data APIs: JSON, XML, CSV and Excel, with selection of fields and rows by
  name, and records of public agencies such as SEC, NWS, NHTSA and PubMed.
- Video captions and metadata from YouTube, Vimeo, TED, Loom, Dailymotion and Twitch, with
  timestamps. A video without captions has no transcript.
- Site APIs instead of HTML for GitHub, PyPI, npm, arXiv (full text with math), Hacker News,
  Stack Exchange and Hugging Face, and Reddit with your own app credentials.

## Find prices and listings with `hearth offers`

| Kind | What it finds |
|---|---|
| `flight` · `calendar` | Fares for a flight or the lowest fare shown for each day in a date range |
| `hotel` · `rental` · `car_rental` · `train` | Hotel rooms, vacation rentals, airport rental cars or one-way London–Paris train fares |
| `car_sale` · `car_check` · `car_compare` · `car_model` | US cars for sale, one car’s price and history, a comparison of two to five cars, or a model’s costs and safety records |
| `home_rent` · `home_sale` · `home_check` | US rentals, homes for sale or recently sold, or one home’s price or rent against comparable listings |
| `product` | Prices across stores for a model or for products matching a description |
| `job` | Postings on job sites and employers’ boards, with pay when published |

Offers reads public pages and site data without logging in, booking, adding anything to a cart or submitting forms.
Hearth spaces requests to each host and backs off when a site rate-limits reads.
Searching a store through your signed-in Chrome is off by default and requires opting that store into `[connected_offers_search]` as well as granting it in `[[connected_shops]]`.
[Commands and examples](docs/USAGE.md#travel-availability)

## How well it works

Measured on 2026-11-29 and 2026-11-30; [docs/BENCHMARKS.md](docs/BENCHMARKS.md) gives
each method and how to repeat it.

- **Answers to public questions.** 150 questions from SimpleQA, SealQA and FRAMES, sets
  hearth was not built on, answered by the same model with each toolset: hearth 127 correct,
  Claude Code's built-in search and fetch 127, a common free toolset (mcp-server-fetch and a
  DuckDuckGo server) 111, no tools 93. On the 50 questions Tavily's free credits covered,
  hearth and Tavily each answered 45. hearth is level with the best tools measured and ahead
  of the free toolset.
- **Cost of the tool list.** Input tokens a turn with the tools loaded and none called:
  `core` 2,980, `all` 6,052, Tavily's server 3,819.
- **Research questions from real use.** On 148 questions taken from hearth's own use, a
  set it has been developed against, hearth answered 137 and Claude Code's built-in tools
  127. The 90 everyday questions were level (84 and 83). The 58 hard ones were not (53 and
  44): the built-in tools ran out of turns or were refused the page. hearth made a third
  fewer tool calls and took 12 seconds a question against 17.
  [Method and limits](docs/evals/builtin-2026-12-02.md)
- **Official statistics.** On twelve tasks that need figures from statistics offices and
  central agencies, hearth answered 10 and Claude Code's built-in tools 8.
- **Where it is weaker.** It is slower than a hosted search API: about 8 to 11 seconds a
  question against about 7.5 for Tavily. Search results come from free engines through
  SearXNG, not from Google. It has one maintainer and is new.

## How it works

<p align="center">
  <img src="assets/architecture.svg" width="880" alt="Agent sessions and the CLI talk to thin hearth clients; every client talks to one hearthd daemon over a Unix socket; the daemon owns host policy, pacing and the fetch ladder, and drives a hidden Chrome, a SQLite cache, a local SearXNG container and site APIs.">
</p>

- **One daemon for every agent session.** The MCP server and the CLI are thin clients of
  one daemon that owns the browser, the cache and per-host pacing. It listens on a Unix
  socket with mode 0600, so neither the network nor a web page can reach it, and it exits
  after 30 idle minutes.
- **A fetch ladder.** Each URL passes host policy, then goes to the first reader that
  applies: the cache, the video reader, a site's API, a direct read for files, then Chrome.
  Hosts whose pages read the same over plain HTTP skip the browser.
- **Output sized for a context window.** Replies are capped, a cut is announced with the
  offset to continue from, and a large read can go straight to a file.
- **Failures are values.** Search health, blocks and partial content are reported in the
  reply, never hidden behind an empty success.

[docs/DESIGN.md](docs/DESIGN.md) records each decision with the measurement behind it.

## What it does and does not do toward websites

hearth does not click, type, solve a CAPTCHA or other check, log in to a site on its own,
or rotate IP addresses. Every request passes per-host pacing and host rules you can set.
Crawls respect `robots.txt`; a single read of a URL an agent asked for does not consult it.
What a site operator may care about, with the default of each:

- **A second browser after a bot check (on).** When the ordinary reader, which announces
  itself as automated, meets a detected bot check, hearth retries the page once in a
  separate Chrome that does not announce automation. `--no-browser-recovery` turns it off
  for one read, `[browser_recovery] enabled = false` for the install.
  [Browser recovery](docs/BROWSER_RECOVERY.md)
- **Archived copies (on).** A blocked or gone page can be answered from the Internet
  Archive's capture, or a paper from an open-access copy, labelled with its date. Looking
  one up sends the page's URL to that service. `[recovery] archive = false` and
  `open_copy = false` turn it off.
- **`hearth unlock` (per use).** When a person can pass a page's check, the reply names
  `hearth unlock URL`. It opens an ordinary Chrome window that hearth does not drive; you
  pass the check, and hearth reuses the cookies the site set while the site honours them.
- **Your own signed-in Chrome (off).** With its extension installed, hearth can read
  through your profile: exact sites you grant, or, with `hearth browser access on`, any
  site outside a built-in list of protected hosts (banking, mail, government and others).
  [Connected browser](docs/CONNECTED_BROWSER.md)
- **A paid reading service (off).** You can configure Firecrawl, with a monthly credit
  cap, to read pages hearth could not.
- **Optional HTTP readers (off).** For public HTML, hearth can send a request that identifies
  itself. For a typed file behind a detected bot check, an optional extra can retry the
  file with Chrome's network signature.
  [Browser-like HTTP](docs/BROWSER_HTTP.md)
- **Video captions.** Platforms withhold captions from automated browsers, so hearth fetches
  captions and metadata with [yt-dlp](https://github.com/yt-dlp/yt-dlp). It never downloads
  media.

## Compatibility

hearth is at 0.x. Until 1.0, a minor release (0.2.0) may rename or remove a CLI command or
flag, an MCP tool or argument, or a `config.toml` key. The [changelog](CHANGELOG.md) lists
each such change under Changed or Removed and says what to use instead. A patch release
(0.1.1) changes none of them.

Three things are internal and carry no promise: the daemon's socket protocol (hearth
replaces the daemon when the installed build changes), the cache's file format,
and the Python modules under `hearth`. Use the CLI or the MCP server, not imports.

CI runs the checks on macOS with Python 3.13. Python 3.12 is supported and checked
locally. Linux (Debian) was [measured once](docs/evals/linux-2026-11-20.md) and is not
tested in CI. Windows is unsupported.

## Documentation

[Usage](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) ·
[Troubleshooting](docs/TROUBLESHOOTING.md) · [Benchmarks](docs/BENCHMARKS.md) ·
[Design](docs/DESIGN.md) · [Contributing](CONTRIBUTING.md) · [Code map](AGENTS.md) ·
[Changelog](CHANGELOG.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Security](SECURITY.md)

## Licence

Keep the [Apache-2.0 licence](LICENSE) and [NOTICE](NOTICE) when redistributing hearth.
Its Python runtime dependencies are permissively licensed except for certifi
(MPL-2.0), which hearth uses unmodified. A repository test checks installed runtime
dependencies against the licence allowlist. Search runs the official SearXNG container
(AGPL-3.0) as a separate service that hearth talks to over HTTP.

The place and ZIP Code Tabulation Area points come from the public-domain 2025 U.S. Census Bureau Gazetteer files. [NOTICE](NOTICE)
