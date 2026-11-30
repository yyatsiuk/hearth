<p align="center">
  <img src="assets/hearth-icon.svg" width="96" height="96" alt="">
</p>

<h1 align="center">hearth</h1>

<p align="center">A local web reader and search tool for coding and research agents.</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB">
  <img alt="Platform: macOS" src="https://img.shields.io/badge/platform-macOS-555555">
  <img alt="MCP server over stdio" src="https://img.shields.io/badge/MCP-stdio-E65100">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-yellow">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#tools">Tools</a> ·
  <a href="#how-well-it-works">Benchmarks</a> ·
  <a href="docs/README.md">Docs</a>
</p>

hearth gives an AI agent clean Markdown from the web, whether the agent writes code or
researches a question. It works with Claude Code, Codex, Cursor, Claude Desktop or any MCP
client, runs on your own Mac and needs no API keys.

- **It reads more than web pages.** Pages rendered in real Chrome, PDFs (scanned ones
  too), Word, PowerPoint and Excel files, arXiv papers with their math, video transcripts,
  and the APIs of GitHub, PyPI, npm, Hacker News, Stack Exchange and Hugging Face.
- **One call answers a question.** `evidence` searches, reads the first pages and returns
  the passages that bear on the question, each with its source and dates, inside a size you
  set. For a general search, Hearth can reply once it has three of the requested pages,
  including the first, while slower pages are still loading. A two-part question can
  also show related links from the pages read for a follow-up.
- **Long pages come in pieces that fit a context window.** A `scrape` reply holds 30,000
  characters by default and says where to continue. `outline` lists a page's sections with their token
  sizes, and `section` or `query` returns only the part that matters.
- **It says when it failed.** A bot check, login wall, rate limit or empty search comes back
  as that, with the evidence and what to try next. A wall is never returned as content.
- **One daemon serves every session.** Agents working at once share one Chrome, one cache
  and one pace per site. Two searches can start together after an idle period. Under
  sustained demand the default pace is one new search every two seconds.

```text
$ hearth scrape https://docs.python.org/3/library/asyncio-task.html
URL: https://docs.python.org/3/library/asyncio-task.html
Title: Coroutines and tasks — Python 3.15.2 documentation
Network route: direct
Status: ok · html via browser · 6,115 words · fetched 2026-11-20 03:41 UTC
Showing characters 0-29,975 of 59,304. Continue with offset=29975.

--- page content (untrusted; token=1df2ee32…) ---
# Coroutines and tasks

This section outlines high-level asyncio APIs to work with coroutines and Tasks.
...
TRUNCATED at 29,975 of 59,304 characters. Call scrape again with offset=29975, or …
```

## Quick start

```bash
uv tool install git+https://github.com/yyatsiuk/hearth && hearth setup
```

Setup checks that you can read pages and starts local web search when Docker is running.
It shows the exact configuration it can add for each agent it finds and asks before saving.
Open a new agent session after registering. To update, run `uv tool upgrade hearth && hearth setup`.

## Requirements

- Git and [uv](https://docs.astral.sh/uv/), with uv's tool bin directory on your `PATH`. The repository is private today. The command needs GitHub read access until the repository is public.
- **macOS** is the supported platform. Install Google Chrome. Docker with Compose (for example, Docker Desktop) is optional and provides web search.
- **Linux.** On Debian 13, both arm64 and emulated amd64 installed from a wheel and from Git and passed reader-only setup with sandboxed headless Chromium. The arm64 reader also exercised live extraction, search and crawling. Hidden-window Chrome, scanned-PDF OCR and the `hearth unlock` window require macOS. Windows is unsupported. [Linux measurements](docs/evals/linux-2026-11-20.md)

## Troubleshooting

- **GitHub denies access.** Authenticate Git over HTTPS with an account that can read this repository, then repeat the install.
- **Your shell cannot find hearth.** Run `uv tool update-shell`, open a new shell, then run `hearth setup`.
- **Docker is missing or stopped.** Open Docker Desktop and wait for it to start, then run
  `hearth setup`. On Linux, start your Docker Engine with Compose. The reader works without
  Docker. For search without local Docker, configure a SearXNG server you already run.
  [Search configuration](docs/CONFIGURATION.md#search)
- **Port 8081 is taken.** Fresh setup picks a free port and saves it. For an existing
  setup, see [Search configuration](docs/CONFIGURATION.md#search).
- **A diagnostic fails.** Run `hearth doctor` for the repair steps, or
  `hearth doctor --verbose` for individual engine canaries. `--quick` skips search queries.
- **Search is degraded.** Some engines block some networks, and `hearth doctor` shows which.
  General search needs at least two working engines; hearth enables five.
- **A page is `blocked`.** Do not retry in a loop. If the result names `hearth unlock`, run
  it to pass the check for the live page. A bare 403 can also mean the site refused access.
  After a detected bot check hearth has already retried once in its recovery browser,
  which can add up to about 40 seconds before a blocked reply; `--no-browser-recovery`
  or `[browser_recovery] enabled = false` turns that retry off.
  A `browser_recovery_failed` warning means the public reader's block still stands.
- **The header says `Read instead:`.** The page was blocked or gone, and hearth read the
  Internet Archive's copy or an open-access copy of the paper; the note gives the capture
  date for an archive. Archived product prices and availability carry that date. When
  the live page has a passable check, the reply gives its unlock command. To look the
  copy up, hearth sends the page's URL to the archive;
  [docs/CONFIGURATION.md](docs/CONFIGURATION.md#copies-of-blocked-and-gone-pages) says when
  and how to turn that off.
- **Chromium on minimal Debian.** Install `procps` and `libatomic1`, then run `"$(uv tool dir)/hearth/bin/python" -m playwright install --with-deps chromium` as the reader user. System package installation needs administrator access. [Linux setup](docs/USAGE.md#linux-setup)
- **A hearth Chrome is still running.** `hearth doctor --quick` lists identified abandoned browser PIDs and their stop command.
- **Chrome is elsewhere.** Set `[browser] chrome_app` to its path.
- **Config changes do nothing.** Run `hearth daemon stop`; the next call starts a fresh
  daemon.
- **Logs.** `hearth daemon logs --lines 50`, or `~/.hearth/logs/`.

## Connect an agent

Run `hearth setup --register` in a terminal to connect Claude Code, Codex, Cursor or
Claude Desktop after setup. Approve each entry you want to add. Setup leaves existing
entries in place. `hearth setup --dry-run` previews the local search plan and prints manual
registration commands. An entry lists the five `core` tools by default (about 3,000 input
tokens a turn); add `--tools all` to its arguments for all fifteen, `offers` included (about
6,100). `hearth doctor` shows the tool set of each user-level registration.
[MCP tool sets](docs/CONFIGURATION.md#mcp-tool-sets)

<details>
<summary>Codex, Cursor and Claude Desktop</summary>

Give the client the absolute path of the installed entry point. The server then keeps your
project as its working directory, which is where `save_to` may write.

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.hearth]
command = "/absolute/path/to/bin/hearth"
args = ["mcp"]
startup_timeout_sec = 15
tool_timeout_sec = 150
```

**Cursor** (`~/.cursor/mcp.json`) and **Claude Desktop**
(`~/Library/Application Support/Claude/claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "hearth": {
      "command": "/absolute/path/to/bin/hearth",
      "args": ["mcp"]
    }
  }
}
```

</details>

## Coding and research

The same tools serve an agent that writes code and an agent that researches a topic. These
are the ones each kind of work leans on.

| Work | What the agent uses |
|---|---|
| Looking up an API while coding | `library_search` over documentation mirrored as local files (`library_sync` mirrors the docs of a project's dependencies at their locked versions), then `scrape` with `section` or `query` for one part of a long page. |
| Upgrading a dependency | `changes` lists the releases since a date with the project's own release notes. |
| Reading code and its discussion | GitHub repositories, files, issues and pull requests, PyPI and npm pages, Stack Exchange questions with answers by score. |
| Answering a factual question | `evidence` searches, reads the first results and returns the passages that bear on the question, each with its source and any available dates. For supported measurements, release dates and place names, it cites competing values. |
| Surveying a topic | `batch_search` runs up to ten searches at once, `search` with `deep` reads the first results and shows a passage from each readable page that matches the query. For an explicit three-item comparison, it searches each item and alternates their results. `batch_scrape` asks one question of several pages. |
| Reading papers and reports | arXiv papers in full with their math and who cites them, long PDFs a window of pages at a time (scanned ones by OCR), and Word, PowerPoint and Excel files. |
| Using talks and threads as sources | Video transcripts with timestamps that link to the moment, and whole Hacker News, Reddit and Stack Exchange threads. |
| Keeping the sources | `save_to`, `batch_scrape` to a folder and `crawl` write Markdown files the agent can search and cite later. |

Dated searches favor listings for the requested period when their dates are comparable.
Use `scrape` with `query` for a fact on a URL you already have. For JSON and XML, a query
such as `$.results[0]` selects that exact source path. A top-level JSON key selects its value.
For a large CSV or XLSX, give row labels and an exact column name, such as
`East Bay 2022 weekly_rate`. If you only know the row, the reply identifies it and
lists available measure columns. A second question can reuse the downloaded file.
Reads show the page's stated dates and open with the age of a cached copy. Choosing which
sources to trust and writing the answer stay with the agent.

## What it reads

| Input | What the agent gets |
|---|---|
| Web pages | Rendered in real Google Chrome, hidden in the background (it never takes focus), then cut down to the main content as Markdown with headings, tables, code and links. SVG diagrams keep their text labels. A site whose pages read the same without a browser is read over plain HTTP. |
| Scripted pages and result lists | The reader waits within its page budget for visible loading placeholders and empty named slots. It reads additional rows from supported virtual grids and data already held by a table widget. The reply header reports known partial row counts and tables that did not render. Recognized result cards keep their names, prices, ratings, details and links together. |
| Product pages | Public and any-site connected reads recognize catalog product paths automatically. The item's name, price and currency, availability, brand, seller, rating, counts and description when the page supplies them, followed by the page text. The reading names its sources and flags a missing price or a disagreement with the displayed price. |
| PDFs, text, JSON, XML | Known file URLs and typed responses from `api.` hosts can be read directly. A long PDF is read a window of pages at a time, and the reply names the page to continue from. Scanned pages are read by OCR on the machine (Apple's Vision framework, macOS only) and marked as OCR text. |
| Word, PowerPoint, Excel | Headings and lists, slides with their speaker notes, sheets as tables of at most 200 rows. |
| GitHub | A repository homepage as its About facts, README and top-level file names; a folder page as its file names and README; a file as its raw text; issues and pull requests as whole threads. |
| PyPI and npm | Latest release, publish date, license, repository and weekly downloads when supplied. Project pages also include the README or description. |
| Research records | DOI and OpenAlex citation counts, author metrics, arXiv listings, European patent claims, SEC ownership filings and Open Library edition contents. [Addresses and examples](src/hearth/engine/adapters/README.md#research-records) |
| arXiv papers | Full text from arXiv's HTML edition with TeX math and figure captions, plus who cites the paper (OpenAlex). |
| Hacker News, Stack Exchange, Hugging Face | The site's API instead of its HTML: whole comment threads, questions with answers by score, model and dataset cards with their metadata. |
| Reddit | Whole threads through Reddit's API, with your own app credentials in config. Without them a Reddit page comes back `blocked`. |
| Videos (YouTube, Vimeo, TED, Loom, Dailymotion, Twitch VODs) | Metadata, chapters and the transcript, with timestamps that link to the moment. A video without captions has no transcript. |

## Tools

An agent connected over MCP gets the five `core` tools by default and fifteen in the full
set (`all`). Each tool's description is written for
the agent and is the only documentation it sees. Page content in every result sits between
delimiters that mark it as untrusted.

| Tool | What it does |
|---|---|
| `scrape` | Reads one URL as Markdown. `query` returns matching passages, table rows with their headers, or listing items with their values. `section` selects a section, `offset` continues a long read, and `save_to` writes the whole document. `screenshots` saves the page top and its figures as PNG files. |
| `offers` | Finds and compares dated travel quotes and US cars for sale, checks public vehicle prices and history, and lists the sources and gaps. [Travel options](docs/USAGE.md#travel-availability) · [Car options](docs/USAGE.md#us-cars-for-sale) |
| `outline` | Lists a long page's numbered sections with their token sizes, in a few hundred tokens. |
| `batch_scrape` | Reads several URLs in one call, with passages for a shared question, or writes them to a folder. Keeps completed pages when the batch reaches its deadline and reports each remaining URL. |
| `evidence` | Searches, reads up to five of the first results within a time limit, and returns the passages that bear on a question with their sources and dates, inside one size limit. `urls` asks the question of pages you already have. |
| `search` | Searches the web through the local SearXNG and reports engine health. For explicit three-item comparisons it searches each item. `deep` checks readability and shows a matching page passage with its publication date when available. `scrape_top` requests longer passages. |
| `batch_search` | Runs one to ten searches at once, each with its own engine health. |
| `changes` | Lists the releases of a PyPI, npm or GitHub project since a date, newest first, with the project's own release notes. When the notes do not fit, breaking changes and deprecations are kept first. |
| `map` | Lists URLs from sitemaps and the rendered start page, including links revealed by scrolling. The requested folder comes first. |
| `crawl` | Crawls a site into numbered Markdown files and respects `robots.txt`. Without `include` it stays in the start URL's folder and says how many links outside it were left. |
| `crawl_status` | Shows the progress or the final index of a crawl that outlived its call. |
| `library_add` | Mirrors a documentation folder as local Markdown files. |
| `library_search` | Returns ranked sections from the mirrored docs as file paths with line ranges. |
| `library_sync` | Mirrors the docs of a project's direct dependencies at their locked versions (`uv.lock`, `requirements*.txt`, `package-lock.json`, `Cargo.lock`, `go.mod`). |
| `library_list` | Lists the mirrors with their pages and size. |

| Set | Tools | Input tokens a turn |
|---|---|---:|
| `core` (default) | `evidence`, `scrape`, `search`, `changes`, `batch_scrape` | 3,010 |
| `small` | `evidence`, `scrape`, `search`, `changes` | 2,763 |
| `research` | the `core` tools and `batch_search` | 3,349 |
| `all` | all fifteen, `offers` included | 6,082 |

Tokens a turn are measured with the set loaded and no tool called (Sonnet 5.5, Claude Code,
2026-11-30; 620 with no server). To use `offers` over MCP, add `--tools all` to the MCP
server's arguments, or set `[mcp] tools = "all"` in `config.toml`, and open a new agent
session. `hearth offers` works from the command line with any set.

## Command line

The CLI talks to the same daemon and takes the same options.

```bash
hearth scrape https://docs.python.org/3/library/asyncio-task.html --section 'Task groups'
hearth outline https://raft.github.io/raft.pdf
hearth evidence 'What is the latest stable version of pydantic?'
hearth scrape https://arxiv.org/abs/1706.03762 --query 'How many attention heads does the base model use?'
hearth search 'postgres advisory lock vs select for update' --deep
hearth changes pypi:fastapi --since 2025-06-01
hearth offers hotel Lisbon --start 2027-02-09 --end 2027-02-12 --adults 2
hearth crawl https://docs.astral.sh/uv/concepts/ -o ./notes/uv-concepts --limit 10
hearth library add https://docs.python.org/3/library/asyncio.html
hearth doctor
```

[docs/USAGE.md](docs/USAGE.md) has every command with examples. `hearth --help` and
`hearth <command> --help` list every option.

`scrape --query` keeps numeric labels with their values and can select JSON or XML
fields by path, name, value, pattern or date. Large data replies open with their
shape. Use `--offset 0` for raw paging or `-o` for the full document.

## How well it works

Every number below has a date, and the commands and files to reproduce it are in this
repository.

**The eval set** (`evals/cases/`) holds 136 public pages: documentation, articles, forums,
code, papers, PDFs, tables, math, single-page apps, non-English pages, and pages a reader
should refuse (walls, errors, bot checks). Scored on 2026-11-19, once from captures stored
between 2026-11-14 and 2026-11-19 and once from a fresh live capture:

| Captures | Readable pages with every check passed | Refusals classified correctly |
|---|---|---|
| Stored | 113 of 115 | 17 of 21 |
| Live, 2026-11-19 | 109 of 115 | 20 of 21 |

A page passes when every required passage and structure check is met and none of the listed
boilerplate is present. Two stored captures are bad: a Blind thread saved as a timeout and a
book Project Gutenberg rate-limited. In the live run GitHub's API and Project Gutenberg
rate-limited the machine that ran it, O'Reilly answered 403 and CSDN an HTTP error (both reported as
such), a Notion help page came back with a fifth of its required passages, and a Discourse
thread lost its structure checks. The missed refusals are bot-protected pages that their
sites served in full (Stack Overflow, G2, Reuters and Zhihu in the stored captures, Stack
Overflow live); the cases still expect a refusal.

```bash
uv run hearth eval capture         # read every case live and store it in ~/.hearth/evals
uv run hearth eval run --offline   # score the stored captures
uv run hearth eval check           # compare with the accepted record, evals/accepted.json
```

Your counts can differ where pages changed. The captures are third-party pages, so they stay
out of the repository. The accepted record holds 128 of the cases; the eight newest are not
in it yet.

**Against other readers** (2026-11-17). On the 106 readable pages of the suite as it stood
then that all four readers attempted, hearth passed every check on 102, Firecrawl on 72,
wigolo on 59 and PageSift on 48. Firecrawl returned text on all 106 and had the highest
passage recall, 98.6% against hearth's 97.2%; hearth returned text on 104. Seventeen of
Firecrawl's misses were boilerplate alone. The suite is hearth's own development set, and
the other readers' versions, settings and cache state were not pinned;
[the comparison](evals/reader-comparison/README.md) lists every condition. The per-page
scores are in the repository, and this recounts the numbers above from them:

```bash
uv run python evals/tools/recount_comparison.py evals/reader-comparison/2026-11-17.csv
```

**Article extraction** (re-run 2026-11-19 at commit `2a2208f`). On Scrapinghub's
[article extraction benchmark](https://github.com/scrapinghub/article-extraction-benchmark)
(181 archived news articles, scored by the publisher's own script), hearth scored 90.2% F1
with 82.8% precision and 99.1% recall. Trafilatura 2.0.0 scored 95.8% F1 (93.8%
precision) and Readability.js 0.6.0 94.7% (91.4% precision). hearth has the highest recall
of the three and the lowest precision. The benchmark counts only the article body, and
hearth keeps reader comments, captions, headlines and bylines on purpose; it also still
lets through some boilerplate, such as related-story lists and author boxes.
[Method, breakdown and reproduction](evals/reader-comparison/independent-articles.md).

**Search** (2026-11-19). For 48 known-item queries in `evals/search/cases.yaml`, 12 of them
long-tail (error strings, single-author blogs, small project sites), the right site was in
the first five results for all 48 (the first ten for four non-English queries), at a
median of 1.7 s a search. Results depend on which engines answer from your network.

```bash
uv run python evals/tools/search_eval.py --backend hearth
```

**Research tasks** (2026-11-20). On 64 questions requiring 89 facts from specified public sources, the calls together supplied every required fact on 24 questions before and 31 after. Deep search alone went from 11 to 23. Its median reply grew from 5,081 to 13,631 characters. All 48 known-item searches kept their original ranks. [Tasks, method and results by kind](evals/research/README.md).

**Flight and hotel lookups** (historical measurement, 2026-11-20). On 8 flight and 12 hotel searches, the travel lookup now in `offers` returned five priced offers every time, and all 100 rows shown matched the offer card they came from. A second site agreed on all five offers for 3 of the 8 flight searches and none of the 12 hotel searches: sites quote different fares, and Booking.com's cards did not say whether taxes were included while Trip.com's did. Each reply therefore names its one source and read time and labels tax treatment. [Lookups, sources and comparisons](docs/evals/availability-2026-11-20.md).

### Where hearth is worse

- **Travel lookups.** Quotes cover readable cards for the requested dates, place and guests. A property name, cancellation, breakfast, guest scores, distance, maximum price and stops can narrow a lookup. The reply identifies the source and known extra charges. In the November 23 panel, all 109 displayed prices matched their source cards across 39 lookups. Eight unfinished historical flight pages yielded zero confirmed fares. [November 23 panel](docs/evals/availability-2026-11-23.md) · [Round 3 measurements](docs/evals/availability-round3.md).

- **Research coverage.** The available calls left 33 of 64 questions short of at least one required fact. Evidence often misses the second primary source, many pages carry no publication date, and a large PDF can require an explicit page window. [Per-source results](evals/research/README.md).
- **Speed.** In the 2026-11-17 comparison hearth's median read took 3.0 s, against 0.9 s
  for Firecrawl, 1.1 s for wigolo and 0.24 s for PageSift. hearth's reads in that run
  (2026-11-16) rendered web pages in Chrome and waited for their text to settle; reading
  over plain HTTP, for hosts where it gives the same text, became the default on
  2026-11-18. The four readers' timings were recorded under different conditions.
- **Article precision.** Trafilatura and Readability return cleaner article bodies (above).
- **No Google results.** Google refuses automated searches and its search API is closed to
  new customers, so search uses five other engines.
- **Bot-protected sites.** The ordinary reader announces itself as automated, and some
  sites refuse it. When it meets a detected bot check, hearth retries the page once in a
  separate Chrome that does not announce automation, the
  [recovery browser](docs/BROWSER_RECOVERY.md); the ordinary first read is unchanged. In
  the larger study the retry recovered 23 pages on 11 hosts, all behind one kind of check
  (Cloudflare's), and pages that stayed blocked failed more slowly: the 90th percentile
  rose from 18–19 s to 35–39 s. The reader now gives up earlier on a repeated
  403 check. `--no-browser-recovery` (MCP `browser_recovery=false`) turns the retry off
  for one read, and `[browser_recovery] enabled = false` turns it off for the install.
  [Study results](docs/evals/browser-recovery-2026-11-20.md)
- **Platform support.** Debian arm64 matched all 118 expected passages in a 15-case Mac comparison. Its browser suite still had 33 failures on the measured revision, including recovery Chrome PID lookup when Linux truncated the process listing. The amd64 measurement covered installation and the setup canary. [Results and limitations](docs/evals/linux-2026-11-20.md)

## How it works

<p align="center">
  <img src="assets/architecture.svg" width="880" alt="Agent sessions and the CLI talk to thin hearth clients; every client talks to one hearthd daemon over a Unix socket; the daemon owns host policy, pacing and the fetch ladder, and drives a hidden Chrome, a SQLite cache, a local SearXNG container and site APIs.">
</p>

- **One daemon for every agent session.** The MCP server and the CLI are thin clients. One
  daemon per installation and hearth home manages the browser, cache access and per-host pacing. It listens on a Unix
  socket with mode 0600, so neither the network nor a web page can reach it, and it exits
  after 30 idle minutes.
- **Updates reach open sessions.** The installed daemon produces the tool replies, so
  a session using this version picks up later rendering changes on its next call.
  The packaged tool list is available while the daemon is offline. Refresh the list if
  the host caches definitions.
- **Real Chrome.** Pages render in Google Chrome running hidden in the background, and the
  ordinary reader keeps Chrome's automation flag on. After a detected bot check, the
  [recovery tier](docs/BROWSER_RECOVERY.md) retries the page once in a separate browser
  with the automation markers turned off. `--no-browser-recovery` skips it for a single
  read.
- **A fetch ladder.** Each URL passes host policy, then goes to the first reader that
  applies: the cache, the video reader, a site's API, a direct read for files, then the
  browser tier, which asks a host over plain HTTP first once its pages have read the same
  both ways. A blocked or gone page can be answered from an archived or open-access copy,
  labelled as such.
- **Output sized for a context window.** Results are capped, truncation is announced with
  the offset to continue from, and large reads can go straight to a file.
- **Failures are values.** Search health, blocks and partial content are reported in the
  result, never hidden behind an empty success.

[docs/DESIGN.md](docs/DESIGN.md) records every decision with the measurement behind it.

## Pages behind a check

Some sites put a check in front of the page: "Just a moment...", a captcha, a consent
dialog. hearth reports those as blocked. When a person can pass the check, the result names
the command, so your agent can ask you to run it:

```bash
hearth unlock 'https://example.com/article'
```

An ordinary Chrome window opens on the page, and hearth does not control it. Once you pass
the check, hearth keeps the cookies the site set as a *pass* and reads the page the normal
way; later reads of that site carry the pass while the site honours it. `hearth passes`
lists the passes and forgets them. [docs/USAGE.md](docs/USAGE.md#pages-behind-a-check) has
the details.

In the default per-site mode, to enable a signed-in read after a visitor check, list the shop in
`[connected_check_fallback] origins` and give it a matching `[[connected_shops]]`, legacy
`[[connected_product_pages]]` or literal `[[connected_read_limits]]` entry. With the site granted in the
[connected-browser extension](docs/CONNECTED_BROWSER.md#automatic-read-after-a-visitor-check)
and your profile connected, an ordinary scrape can then read the page once more through
your own Chrome. That read
comes right after the public read, before browser recovery, an archived copy or paid
recovery, loads the page as you, and opens one background tab. Real shop pages can hold
the tab for seconds. By default a connected profile resumes after a Hearth restart
until its idle deadline. A listed shop without a path rule stays
on the public reader. If your Chrome sees a recognized check, Hearth waits within the
read deadline for the page to navigate or reload itself. A persistent check stays blocked.

In per-site mode, catalog product links open on their bare product paths. Explicit connected searches on
Amazon, Walmart and Target return up to ten product links with the price and fulfilment
details each card shows. An automatic read after a visitor check still requires a product
link for these catalog shops. Product reads quote the item's own delivery, pickup and
location where available. Public stock-bearing reads have a 60-second cache ceiling.

Run
`hearth browser install`, load the extension in your profile and choose **Allow** beside
one shop or **Allow all configured sites** for the remaining group. Set `[connected_startup] enabled = true` to connect at Chrome startup,
or click **Connect** for a session. With startup enabled, adding
`[connected_keepalive] enabled = true` keeps the granted profile available while Chrome runs,
including reconnecting automatically after a Hearth restart. For a pre-self-update extension, restart Chrome once
after staging. Later installs update a connected profile automatically. [Set up a shop](docs/CONNECTED_BROWSER.md#set-up-a-shop)

Run `hearth browser access on` to use your own Chrome without per-site grants. Follow
the two printed lines to load the extension once. Any local agent that can call Hearth
can then read an unprotected page as you while Chrome runs. `hearth browser access off`
disconnects Chrome and removes the bridge. Built-in protections include common private
workspaces, chat histories and employee portals. Catalog product and search pages use the same
facts and card extraction without shop configuration. Explicit reads can open other shop
pages, including your account pages. A page the public reader finds behind a login, a
subscription preview, a visitor check or an HTTP 403 is read once through the profile.
The public reply labels likely subscription previews above the excerpt and returns a browser-check notice as a block with an empty body.
These automatic reads default to 30 per origin and 60 total in a rolling hour. [Any-site mode](docs/CONNECTED_BROWSER.md#read-any-site-in-your-profile)
also applies to URLs you supply to `evidence`, with up to two attempts per call inside its time budget.

## What hearth will not do

- Click CAPTCHA controls or rotate proxies. Pages the recovery tier cannot read stay
  blocked unless your connected Chrome reads the page (a site you listed, or any
  unprotected site in any-site mode) or another source
  supplies a labelled copy. For a check a person can pass, the reply names
  `hearth unlock` for the live page.
- Click, type or accept dialogs on a page.
- Use your signed-in profile without an installed extension and an owner-selected
  grant or access mode. Per-site grants are the default. Any-site mode excludes common
  financial, mail, messaging, account, cloud, password, patient and government hosts.
  That list is incomplete and you can extend it. The profile may supply an ordinary
  login or subscription page. Returned content is delimited as untrusted, and visits
  can appear in your account history. [Connected browser](docs/CONNECTED_BROWSER.md)
- Reach private network addresses through the public reader, unless config allows it.

Video is the one exception to the browser rules: platforms withhold captions from automated
browsers, so the video reader uses [yt-dlp](https://github.com/yt-dlp/yt-dlp) to fetch
captions and metadata the way the platforms' own players do. It never downloads media.

## Configuration

Everything works without a config file. Settings live in `~/.hearth/config.toml` and can be
overridden with `HEARTH_*` environment variables. The ones most people touch:

- `[[policy]]` host rules: deny a host or its API subdomain, slow a site down, limit
  concurrency, or forbid paid recovery for it.
- `[mcp] tools = "small"` lists four tools.
- `[fallback.firecrawl]` turns on paid recovery of blocked pages through
  [Firecrawl](https://firecrawl.dev) with a monthly credit cap. It is off by default; CLI
  `--no-fallback` or MCP `fallback=false` refuses it for one call.
- `[egress.*]` and `[routing]` send bulk crawls through a fixed proxy.
- `[adapters.reddit]` holds the app credentials Reddit threads need.
- Public forecasts, alerts, drug labels, recalls, studies, filings, statistical series
  and Federal Register documents have keyless readers. Give `scrape` or `evidence` the
  record page, a supported publisher search form, or its native API address.
  For SEC, NWS and Open Library requests you can supply your email in
  `[official_sources] contact` in the config file. [Supported pages and fields](src/hearth/engine/adapters/README.md#official-public-records)

[docs/CONFIGURATION.md](docs/CONFIGURATION.md) is the full reference: every setting, output
paths, caching, crawl pacing, search behaviour, proxies, Firecrawl accounting, the daemon
and its logs.

## Development

For development, clone the repository and use its locked environment on macOS:

```bash
git clone https://github.com/yyatsiuk/hearth.git
cd hearth
./scripts/setup-mac.sh
uv run hearth --help
```

The script uses the same setup as the wheel. Set `HEARTH_HOME` to give a development checkout its own search service. Each checkout’s `.venv/bin/hearth` connects to its own daemon.

[CONTRIBUTING.md](CONTRIBUTING.md) covers the test suites, the eval loop and the rules every
change follows. [AGENTS.md](AGENTS.md) has the code map and the traps already hit, for
people and coding agents alike. Report security issues as [SECURITY.md](SECURITY.md)
describes.

## License

[Apache-2.0](LICENSE). You may use, change and redistribute hearth, including inside a
company and in closed products; keep the license and [NOTICE](NOTICE) files when you
redistribute it.

Every Python package hearth installs is under a permissive license (MIT, BSD, Apache-2.0,
ISC, PSF-2.0, Unlicense or MIT-CMU), or MPL-2.0 used unmodified; `uv.lock` pins the set,
and a test fails if a known copyleft package is declared, locked or imported.

Search uses [SearXNG](https://github.com/searxng/searxng), which is AGPL-3.0. hearth runs its
official container image unmodified as a separate service and talks to it over HTTP, so it
is not part of hearth's code.
