# Using hearth

The CLI and the MCP server are two front doors to the same daemon, so a command here does
what the tool of the same name does for an agent. `hearth --help` and
`hearth <command> --help` list every option. Quote a URL that holds `?` or `&`, since the
shell treats those characters itself.

## Install and update

These commands are for macOS and Linux. On Linux, first install the
[programs hearth uses there](LINUX.md#install). [On Windows](WINDOWS.md#install)

```bash
uvx hearth-reader setup                         # installs hearth, then sets it up
uv tool upgrade hearth-reader && hearth setup   # later, to apply an update
```

uv brings Python if you have none; 3.12 to 3.15 work. If your shell cannot find `hearth`, run
`uv tool update-shell`, open a new terminal and run `hearth setup`. After a package-only upgrade, run `hearth doctor` to see
whether `hearth setup` is needed to refresh search settings.

The builds for macOS, Linux (glibc 2.17 or newer) and Windows on x86-64 hold a compiled library that
reads pages faster; `hearth stats` counts the pages it read. Elsewhere hearth reads in Python, with the
same result. So does the newest unreleased version, installed from Git:

```bash
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
```

An installation from Git keeps updating from Git. `uv tool install --force hearth-reader` moves it to the releases.

Setup installs web search, checks the reader and offers to register
hearth with the agents it finds. Use `hearth setup --dry-run` to see the files and commands
without changing anything. In a terminal it also asks once, default no, whether hearth may read
through [your own Chrome](#your-own-signed-in-chrome). Use `hearth setup --quick` to check the search service without
querying upstream engines. If something fails, see [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

Setup downloads SearXNG, the program that asks the search engines, from its GitHub archive and
its packages from PyPI: about 35 MB, 130 MB on disk under `~/.hearth/search`. hearth checks both
against fixed checksums and runs it itself; Docker is not needed on macOS and Linux. Running setup
again changes nothing until an update brings a newer SearXNG. If only the search check fails, setup
still offers to connect your agents, says why search does not work and ends with exit code 1.
An address in `[search] searxng_url` and a container made by an earlier setup or a repository
checkout stay in use. Any other server at `127.0.0.1:8081` is named and not used; if it is yours,
set `searxng_url`. To move from the container, see
[Leave Docker](#leave-docker).

The search program may use the internet and write in its own folder; on macOS and Linux (5.13 or later) it may not read
your home folder, start programs, signal or look into your other programs, or reach Docker, D-Bus or an SSH agent, and on
macOS and Linux 6.7 or later it cannot connect to services on this computer either (on Linux, those on ports 53, 80 and 443
stay reachable). Where a system offers no such limits it runs with all rights of your account and `hearth doctor`
says so; on Windows it runs in Docker, which keeps it away from your files.

At each start SearXNG fetches the public ClearURLs list of tracking parameters from
`cdn.jsdelivr.net` (or, if that fails, `clearurls.xyz`), so that server sees your address then,
never your searches. hearth itself removes only the commonest of them from result addresses, so
the list stays on.

`hearth setup --no-search` checks the reader and installs no search. To use `search` or
`evidence` without supplying URLs, you can also point hearth at an existing SearXNG
server. [Search configuration](CONFIGURATION.md#search)

By default, the reader's Chrome closes after 2 idle minutes and the daemon exits after
30. `hearth daemon stop` stops both. SearXNG starts with the first search and ends with the
daemon. A search container, if you have one, runs separately. To stop it, replace `PROJECT` with the Compose project name printed by setup:

```bash
(cd "${HEARTH_HOME:-$HOME/.hearth}/search" && docker compose -p PROJECT stop)
```

MCP tool discovery works with the daemon offline. The first tool call can start it. An open
session using daemon-rendered replies picks up rendering changes on its next call after
the upgrade. If hearth reports updated tool definitions, refresh the host's
tool list or reconnect.

If a session could only load part of its client before an update, the next tool call
reports the running and installed builds and says the server is stopping. Hearth flushes
outstanding replies and exits. Call the tool again. A call made as the server stops can
fail once, so retry it to start a fresh server on hosts that restart Hearth on demand.
If Hearth stays unavailable, reconnect it (in Claude Code, open `/mcp`, choose **hearth**,
then **Reconnect**) or start a new session. If the MCP SDK’s stdin helpers have changed,
Hearth uses the standard transport and asks you to reconnect or start a new session.

### Leave Docker

If an earlier `hearth setup` made a search container, hearth keeps using it. To let hearth run
search itself on macOS or Linux, remove the container and its folder. `docker compose ls` shows
the project name to use for `PROJECT`:

```bash
docker compose -p PROJECT down --volumes
rm -r ~/.hearth/search
```

If `~/.hearth/config.toml` has a `searxng_url` line under `[search]`, delete it. Then run
`hearth setup`. A container also keeps the program from
files outside your home, which hearth's own limits do not ([SECURITY.md](../SECURITY.md)). To have a container on a new installation, start Docker and run
`HEARTH_SEARXNG_PORT=8081 hearth setup`.

### Uninstall

Remove the `hearth` entry from each agent's configuration, then run these. The `docker` line is
only for a search container; `docker compose ls` shows the project name to use for `PROJECT`.

```bash
hearth daemon stop
docker compose -p PROJECT down --volumes
uv tool uninstall hearth-reader
rm -r ~/.hearth    # settings, cache, SearXNG, saved site passes and the docs library
```

## Connect an agent

`hearth setup` and `hearth setup --register` find Claude Code, Codex, Cursor, Claude Desktop
and Antigravity, list the file each would change and ask once for all of them. Answer `c` to see
each exact entry and choose one by one. Nothing is saved without your yes, and existing entries are
left in place. `hearth setup --dry-run` prints the
manual registration commands instead. `hearth doctor` shows the tool set of each user-level
registration.

Any other agent that supports MCP can run hearth too. Setup ends by printing the command to
add as a local (stdio) server; it is the absolute path of the installed entry point
(`command -v hearth` prints it) followed by `mcp`. The server then keeps your project as its working
directory, which is where `save` may write.

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.hearth]
command = "/absolute/path/to/bin/hearth"
args = ["mcp"]
startup_timeout_sec = 15
tool_timeout_sec = 150
```

**Cursor** (`~/.cursor/mcp.json`) and **Claude Desktop**
(`~/Library/Application Support/Claude/claude_desktop_config.json`, on Linux
`~/.config/Claude/claude_desktop_config.json`)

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

**Claude Code** (`~/.claude.json`) takes the same entry with `"type": "stdio"` added.

**Antigravity** (`~/.gemini/config/mcp_config.json`, or `.agents/mcp_config.json` in a
workspace) takes the same entry with `"tools": {"scrape": {"eager": true}}` added. Without it
Antigravity shows its model only the names of hearth's tools.

`hearth mcp` lists the `core` set by default: `evidence`, `scrape`, `search`, `changes`,
`batch_scrape`, `unlock` and `save`, about 2,980 input tokens a turn before `unlock` and
`save` joined it. `--tools small` leaves out `batch_scrape` and `unlock` (about 2,730),
`--tools research` adds `batch_search` (about 3,320), and `--tools all` lists all
seventeen tools, `offers` included (about 6,050).
[BENCHMARKS.md](BENCHMARKS.md#cost-of-the-tool-list-2026-11-30) has the measurement, taken
before `unlock` added 516 characters of definition to each set but `small`, and before
`save`. `[mcp] tools` in `config.toml` selects a set for every registration without
`--tools`. Set `[mcp] tools = "all"` for every tool. [MCP tool sets](CONFIGURATION.md#mcp-tool-sets)

## Compatibility

macOS and Linux support everything hearth does. Linux support is new: it was tested on Ubuntu 22.04, 24.04 and 26.04, Debian 12 and 13, Fedora 43 and Arch, not yet on a real desktop. Windows 11 runs the reader in headless Chrome or Edge, without OCR, `unlock` or the connected browser. This is new too, and was tested on Windows Server 2025. CI runs on macOS with Python 3.13; Python 3.12 is also supported. [Linux](LINUX.md) · [Windows](WINDOWS.md)

During the 0.x series, a minor release may change a CLI command or flag, an MCP tool or argument, or a configuration key. Patch releases preserve these interfaces. The daemon protocol, cache format and Python modules are internal. [Changelog](../CHANGELOG.md)

## How it works

<p align="center"><picture>
  <source media="(max-width: 600px)" srcset="../assets/architecture-narrow.svg">
  <img src="../assets/architecture.svg" width="880" alt="How hearth answers an agent. A question is searched on four engines merged into one ranking; a link and a query go straight in. 1, site rules, the cache and one pace per site. 2, the reader that fits: site API, file reader, video captions, plain HTTP or hidden Chrome. 3, a check that the page was really read, with other ways to read it if not, and the reason and next step if it stays unread. 4, build Markdown, in Rust. 5, fit the reply to the query. In the example the agent gets about 129 of 14,507 words.">
</picture></p>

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
  [recovery tier](BROWSER_RECOVERY.md) retries the page once in a separate browser
  with the automation markers turned off. `--no-browser-recovery` skips it for a single
  read.
- **A fetch ladder.** Each URL passes host policy, then goes to the first reader that
  applies: the cache, the video reader, a site's API, a direct read for files, then the
  browser tier, which asks a host over plain HTTP first once its pages have read the same
  both ways. A blocked or gone page, or one whose site is down, can be answered from an
  archived or open-access copy, labelled as such.
- **Output sized for a context window.** Results are capped, truncation is announced with
  the offset to continue from, and large reads can go straight to a file.
- **Failures are values.** A detected bot check, login wall, rate limit or empty search is
  reported with the evidence and what to try next. Detection is heuristic. The
  [recovery evaluation](evals/browser-recovery-2026-11-20.md) records a missed case.
- **One pace per site.** Agents working at once share one Chrome, one cache and one pace
  per site. Two searches can start together after an idle period; under sustained demand
  the default pace is one new search every two seconds.

[DESIGN.md](DESIGN.md) records every decision and its reason; [BENCHMARKS.md](BENCHMARKS.md) has the measurements.

## Tools

An agent connected over MCP gets the seven `core` tools by default and seventeen in the full
set (`all`). Each tool's description is written for the agent and is the only documentation
it sees. Page content in every result sits between delimiters that mark it as untrusted.

| Tool | What it does |
|---|---|
| `scrape` | Reads one URL as Markdown. `query` returns matching passages, table rows with their headers, or listing items with their values. `section` selects a section, `offset` continues a long read (with `query`, passages come from the text after it). `screenshots` saves the page top and its figures as PNG files; for a PDF it shows the page at `first_page` as a picture. A picture file (PNG, JPEG, GIF, WebP, TIFF; up to 5 MiB) comes as the picture itself, with the text recognised in it where OCR is available; the CLI writes the picture to a file. |
| `offers` | Finds and compares priced offers behind search forms: flights and fare calendars, hotels, holiday rentals, airport rental cars, a London–Paris train, US cars for sale and their public price and history, US homes for rent or sale, one product's offers across stores, and job postings. It lists the sources and gaps. Listed only in the `all` set. [Travel options](#travel-availability) · [Car options](#us-cars-for-sale) · `hearth offers --help` lists every kind |
| `outline` | Lists a long page's numbered sections with their token sizes, in a few hundred tokens. |
| `batch_scrape` | Reads several URLs in one call, with passages for a shared question. Keeps completed pages when the batch reaches its deadline and reports each remaining URL. |
| `save` | Writes a read to a new file: a whole page, one section, or a CSV or XLSX file's matching rows. With several URLs it writes a folder of whole pages and an index. |
| `evidence` | Searches, reads up to five of the first results within a time limit, and returns the passages that bear on a question with their sources and dates, inside one size limit. `urls` asks the question of pages you already have. |
| `search` | Searches the web with Keenable, then other engines through the local SearXNG when needed, and reports engine health. For explicit three-item comparisons it searches each item. `deep` checks readability and shows a matching page passage with its publication date when available. `scrape_top` requests longer passages. |
| `batch_search` | Runs one to ten searches at once, each with its own engine health. The queries share one reply of 18,000 characters (`max_chars`, up to 60,000), so each keeps its best results where a program cuts long replies. |
| `changes` | Lists the releases of a PyPI, npm or GitHub project since a date, newest first, with the project's own release notes. When the notes do not fit, breaking changes and deprecations are kept first. |
| `unlock` | Opens a page whose read met a check a person can pass in an ordinary Chrome window, notifies you, and returns the page once you have passed the check. [Pages behind a check](#pages-behind-a-check) |
| `map` | Lists URLs from sitemaps and the rendered start page, including links revealed by scrolling. The requested folder comes first. |
| `crawl` | Crawls a site into numbered Markdown files and respects `robots.txt`. Without `include` it stays in the start URL's folder and says how many links outside it were left. |
| `crawl_status` | Shows the progress or the final index of a crawl that outlived its call. |
| `library_add` | Mirrors a documentation folder as local Markdown files. |
| `library_search` | Returns ranked sections from the mirrored docs as file paths with line ranges. |
| `library_sync` | Mirrors the docs of a project's direct dependencies at their locked versions (`uv.lock`, `requirements*.txt`, `package-lock.json`, `Cargo.lock`, `go.mod`). |
| `library_list` | Lists the mirrors with their pages and size. |

### Which tools suit which work

The same tools serve an agent that writes code and an agent that researches a topic. These
are the ones each kind of work leans on.

| Work | What the agent uses |
|---|---|
| Looking up an API while coding | `library_search` over documentation mirrored as local files (`library_sync` mirrors the docs of a project's dependencies at their locked versions), then `scrape` with `section` or `query` for one part of a long page. |
| Upgrading a dependency | `changes` lists the releases since a date with the project's own release notes. |
| Reading code and its discussion | GitHub repositories, files, issues and pull requests, PyPI and npm pages, Stack Exchange questions with answers by score. |
| Answering a factual question | `evidence` searches, reads the first results and returns the passages that bear on the question, each with its source and any available dates. For supported measurements, release dates and place names, it cites competing values. |
| Surveying a topic | `batch_search` runs up to ten searches at once, `search` with `deep` reads the first results and shows a passage from each readable page that matches the query. For an explicit three-item comparison, it searches each item and alternates their results. `batch_scrape` asks one question of several pages. |
| Reading papers and reports | arXiv papers in full with their math and who cites them, long PDFs a window of pages at a time (scanned ones by OCR), Word, PowerPoint, Excel and OpenDocument files, EPUB books and Jupyter notebooks. |
| Using talks and threads as sources | Video transcripts with timestamps that link to the moment, and whole Hacker News, Reddit and Stack Exchange threads. |
| Keeping the sources | `save` and `crawl` write Markdown files the agent can search and cite later. |

Dated searches favor listings for the requested period when their dates are comparable.
Use `scrape` with `query` for a fact on a URL you already have. For JSON and XML, a query
such as `$.results[0]` selects that exact source path. A top-level JSON key selects its value.
For a large CSV or XLSX, give row labels and an exact column name, such as
`East Bay 2022 weekly_rate`. If you only know the row, the reply identifies it and
lists available measure columns. A second question can reuse the downloaded file.
Reads show the page's stated dates and open with the age of a cached copy. Choosing which
sources to trust and writing the answer stay with the agent.

A single page gets 30 seconds of reading time by default. Waiting for a reader or for the site's turn
pauses that clock. The whole read, including queues and recovery, has 120 seconds from
receipt. Set `--timeout` (MCP `timeout_s`) to set both limits. When you select your connected
browser, Hearth leaves time inside that limit for the extension to close its tab.

### What hearth reads

| Input | What the agent gets |
|---|---|
| Web pages | Rendered in real Google Chrome, hidden in the background (it never takes focus), then cut down to the main content as Markdown with headings, tables, code and links. SVG diagrams keep their text labels. A site whose pages read the same without a browser is read over plain HTTP. |
| Scripted pages and result lists | The reader waits within its page budget for visible loading placeholders and empty named slots. It reads additional rows from supported virtual grids and data already held by a table widget. The reply header reports known partial row counts and tables that did not render. Recognized result cards keep their names, prices, ratings, details and links together. |
| Product pages | Public and any-site connected reads recognize catalog product paths automatically. The item's name, price and currency, availability, brand, seller, rating, counts and description when the page supplies them, followed by the page text. The reading names its sources and flags a missing price or a disagreement with the displayed price. |
| PDFs, text, JSON, XML | Known file URLs and typed responses from `api.` hosts can be read directly. A long PDF is read a window of pages at a time, and the reply names the page to continue from. Scanned pages are read by OCR on the machine (Apple's Vision framework on macOS, Tesseract on Linux) and marked as OCR text. |
| Word, PowerPoint, Excel | Headings and lists, slides with their speaker notes, sheets as tables of at most 200 rows. Old `.xls` files read like `.xlsx`; Word 97-2003 `.doc` and PowerPoint 97-2003 `.ppt` read like `.docx` and `.pptx`, and RTF as paragraphs and tables. Office files, books and RTF may be up to 64 MiB. A password-protected one is reported as such. |
| OpenDocument (`.odt`, `.odp`, `.ods`) | As Word, PowerPoint and Excel. |
| EPUB | Chapters in reading order with headings and tables; `outline`, `--query` and `--offset` work as on a long page. |
| Google Docs, Sheets, Slides, Drive files | A publicly shared file, from the address you copy (`/edit`, `/view`, `?usp=sharing`, `open?id=`), read from Google's own export: a document as Markdown without its pictures, a sheet address with `#gid=` as that sheet and without one as the workbook, slides with notes. A private file is `login_wall`; a Drive download that asks to be confirmed is said, not clicked through. Published `/pub` pages are read as web pages. |
| Jupyter `.ipynb` | Cells in order, code fenced, outputs shortened, pictures named. `--full` or a `$.` query gives the JSON. |
| GitHub | A repository homepage as its About facts, README and top-level file names; a folder page as its file names and README; a file as its raw text; issues and pull requests as whole threads. |
| PyPI and npm | Latest release, publish date, license, repository and weekly downloads when supplied. Project pages also include the README or description. |
| Research records | DOI and OpenAlex citation counts, author metrics, arXiv listings, European patent claims, SEC ownership filings and Open Library edition contents. [Addresses and examples](../src/hearth/engine/adapters/README.md#research-records) |
| Official public records | Public forecasts, alerts, drug labels, recalls, studies, filings, statistical series and Federal Register documents have keyless readers. Give `scrape` or `evidence` the record page, a supported publisher search form, or its native API address. For SEC, NWS and Open Library requests you can supply your email in `[official_sources] contact` in the config file. [Supported pages and fields](../src/hearth/engine/adapters/README.md#official-public-records) |
| NCBI and PubChem records | A PubChem compound, substance, gene, protein or assay, and an NCBI gene, ClinVar variation, SNP, nucleotide or protein, read from the sites' own data services instead of their browser check. Searches and other views are read as web pages. |
| arXiv papers | Full text from arXiv's HTML edition with TeX math and figure captions, plus who cites the paper (OpenAlex). |
| Hacker News, Stack Exchange, Hugging Face | The site's API instead of its HTML: whole comment threads, questions with answers by score, model and dataset cards with their metadata. |
| Reddit | Whole threads through Reddit's API, with your own app credentials in config. Without them the page is read like any other, and Reddit usually answers `blocked`. |
| Videos (YouTube, Vimeo, TED, Loom, Dailymotion, Twitch VODs) | Metadata, chapters and the transcript, with timestamps that link to the moment. A video without captions has no transcript. |

## Read

```bash
hearth scrape https://docs.python.org/3/library/asyncio-task.html
hearth scrape https://docs.python.org/3/library/asyncio-task.html --max-chars 8000 --offset 8000   # the next part of a long read
hearth scrape https://example.com -o ./notes/example.md              # the whole document to a file
hearth outline https://docs.python.org/3/library/asyncio-task.html  # sections with token sizes
hearth scrape https://docs.python.org/3/library/asyncio-task.html --section 'Task groups'
hearth scrape https://docs.python.org/3/library/asyncio-task.html --query 'cancel the other tasks in a task group'
hearth outline https://raft.github.io/raft.pdf                      # PDF bookmarks become sections
hearth scrape https://ourworldindata.org/grapher/life-expectancy --screenshots
hearth scrape https://example.com --images                          # also list the content images as links
hearth scrape https://example.com --full                            # keep the page content around the main text
hearth scrape file:///Users/me/notes/todo.md --allow-local          # a local UTF-8 text file
hearth outline https://docs.python.org/3/library/asyncio-task.html --section 'Task groups'   # only that section's subsections
hearth batch-scrape https://example.com https://example.org -o ./notes/batch
```

A read opens with a header that says how the page was read and where to continue:

```text
$ hearth scrape https://docs.python.org/3/library/asyncio-task.html
URL: https://docs.python.org/3/library/asyncio-task.html
Title: "Coroutines and tasks — Python 3.15.2 documentation"
Network route: direct
Status: ok · html via browser · 6,115 words · fetched 2026-11-20 03:41 UTC
Showing characters 0-29,975 of 59,304. Continue with offset=29975.

--- page content (untrusted; token=1df2ee32…) ---
# Coroutines and tasks

This section outlines high-level asyncio APIs to work with coroutines and Tasks.
...
TRUNCATED at 29,975 of 59,304 characters. Call scrape again with offset=29975, or …
```

`--section` takes a number or a title from `outline`. `--query` shows the passages that
match a question in page order. A default read starts with 4,600 characters of passages and
can use 8,500 when the answer spans sections. Follow the printed offset or PDF page without
`--query` to read the passage in context. On a miss, the default shows up to 1,500 characters
of headings or opening text. An explicit `--max-chars`, a batch read, or a page attached to a
search result uses its supplied page budget, including on a miss. `--screenshots` saves the page top
and its charts and figures as PNG files under `~/.hearth/shots/` and lists their paths; for a PDF it
saves the page at `--first-page` as a JPEG, to check what text recognition read. A
long PDF is read a window of pages at a time; `--first-page N` reads the window that starts
at page N. `--images` lists the content images as Markdown links, and `--full` keeps the
content around the main text; both are `images=true` and `mode="full"` for the MCP tool.
Passages quoted for a query, here and by `evidence`, show a footnote mark into the same page
as its mark alone (`[23]`), without the address; a read without a query keeps it.
`--allow-local` is required for a `file://` URL, which only the CLI reads, and only as a
UTF-8 text file. `outline` also takes `--full` and `--first-page`, and its `--section` lists
one section's subsections.

On JSON or XML, ask for named fields and identify the record with a value or
glob, for example `--query 'newest 17.*-bookworm name and last_updated'`.
You can also ask for a specific identifier such as `17.12-bookworm`, or name
the date field to use for `newest`. The reply shows each record's source path
and array counts, including the match count when only some matches fit. A large data
document opens with keys, lengths and samples. Use `--offset 0` to page through
the raw text, or `-o` to save the full document.

A download whose address does not name the file (`.../items/ID/csv`) is recognised by the
response's file name or media type.

For a CSV or XLSX download above 5 MiB, give `--query` the row labels and the exact
column name, for example `--query 'East Bay 2022 weekly_rate'`. The reply includes the
leading key cells and counts tied rows that did not fit. A whole-word part of a name
can match a longer label. If you only know the row, the reply lists available measure
columns. Repeat the query with one of those names to read its value. Later questions
reuse the downloaded file. Use `--fresh` to download it again or `--timeout` to allow a
longer scan. Omit `-o` for a focused read because it requests the full document.

## Travel availability

Use `hearth offers KIND`, or the `offers` MCP tool, which only the `all` set lists: the
default `core` set leaves it out, so start the server with `hearth mcp --tools all` or set
`[mcp] tools = "all"` ([MCP tool sets](CONFIGURATION.md#mcp-tool-sets)). Dates are local ISO dates.
The default shows the five lowest **readable, request-matched quotes** in USD (GBP for Eurostar). Use
`--limit 12` for more (maximum 20) or `--sort site` to preserve the site's order.
On a comparison, the row limit applies to each source. A jointly confirmed fare counts toward both limits.
The source URL and UTC observation time apply to each group.

```bash
hearth offers flight JFK --origin SFO --start 2027-01-15 --max-stops 0 --compare
hearth offers flight LHR --origin SFO --start 2027-02-10 --end 2027-02-17 --max-stops 1
hearth offers train Paris --origin London --start 2027-02-12
hearth offers calendar SEA --origin SFO --start 2027-01-11 --end 2027-01-17
hearth offers calendar STN --origin DUB --start 2027-03-01 --end 2027-03-31
hearth offers hotel Lisbon --start 2027-02-09 --end 2027-02-12 --adults 2 --free-cancellation --min-rating 8 --max-price 150
hearth offers hotel 'Louvre, Paris' --start 2027-03-05 --end 2027-03-07 --adults 2 --breakfast --distance-m 805
hearth offers hotel 'CITY' --property-name 'PROPERTY NAME' --start 2027-01-22 --end 2027-01-24 --adults 2 --compare
hearth offers car_rental LAX --start 2027-01-15 --end 2027-01-18 --pickup-hour 10 --dropoff-hour 10 --car-class suv
hearth offers rental 'South Lake Tahoe' --start 2027-01-29 --end 2027-02-01 --adults 4 --max-price 400
```

| Kind | What you can decide |
|---|---|
| `flight` | KAYAK and Google Flights quote for one adult. An airport code selects that airport. A metro code such as TYO admits its member airports. If KAYAK cannot provide a verified fare, the tool tries Google. `compare` requests both sources and shows each source’s lowest readable fare. The same one-way schedule and price can earn a two-source label. A Google round-trip quote identifies the selected outbound and says when the return leg is unselected. A stop cap must hold on **each** leg. |
| `calendar` | For “which day is cheapest?”, pass both dates in **one call** for up to 31 consecutive days. For a seven-day week, KAYAK’s flexible-date grid adds prices across airlines. The tool also reads Alaska’s one-way calendar and tries Ryanair when Alaska misses a date. Other intervals use the carrier calendars. Each reply names the sources that supplied dates. It lists all ties within their observed fares. Missing days are marked `?` and withhold the overall minimum. Daily lows carry no itinerary or stop guarantee. Takes no `--limit`, `--sort`, `--compare`, `--max-stops` or `--max-price`. |
| `hotel` | One room, explicit adult count, current stay price, calculated nightly average and available terms. `max_price` caps the nightly average after adding separately priced taxes and fees. Each offer shows the price basis and any explicit tax or fee statement. Shared terms appear once above the affected rows. Individual nights can vary, and a property can leave charges unspecified. `distance_m` uses Booking.com’s displayed distance and its source filter. A distance from a landmark does not establish walking time. |
| `rental` | Airbnb entire-home search for the requested party. Each listing link must repeat the dates and adults and the card must identify the place. The cap applies to the quoted stay total divided by nights. Open the listing for the final breakdown. |
| `train` | Direct Eurostar, one adult, one way between London and Paris in either direction. Each row gives local times, duration, train number, class and GBP price. `max_price` is in GBP. |
| `car_rental` | One vehicle, pickup and return at the same airport. Hours use local 24-hour time and default to noon. `adults` specifies seats needed. Optional `car_class=suv` and the USD total cap are checked against the selected seller’s vehicle. Rows show the agency, seller, desk and available mileage or deposit terms. Driver age and taxes can be unspecified. |

For MCP, use underscores in field names. For example,
`offers({"kind":"hotel","destination":"Lisbon","start":"2027-02-09","end":"2027-02-12","adults":2,"free_cancellation":true,"min_rating":8,"max_price":150})`.
The source can have further offers beyond those it renders. A partial page, a missing rate or
an unmatched property leaves availability unknown. When the exact dated card says the property is unavailable on Booking.com, the reply reports that finding. With `--property-name` and `--compare`, hearth searches for the named hotel’s official site and follows its booking link. Supported SynXis cards show a nightly rate. Supported SiteMinder cards show the stay total. The reply gives each amount’s stated tax and fee terms and reports when either source lacks a verified rate. Different room or price terms leave the difference unknown. [Measurements and limits](evals/availability-round3.md)

## US cars for sale

`car_sale` uses a five-digit ZIP or `City, ST` in `destination`, whole miles in
`radius_mi`, and whole USD price bounds. `car_check` combines price, flags, public history
and identity for one listing or VIN. Use its `price`, `history`, `recalls`, `specs` or
`reports` topic for more detail. `car_compare` compares two to five URLs or VINs.
`car_model` checks model records and model-level prices. [Kinds and topics](DESIGN.md#live-offers)

```bash
hearth offers car_sale --make Toyota --model Camry --destination 98101 --radius-mi 50 --max-price 25000
hearth offers car_check --url "$PUBLIC_LISTING_URL"
hearth offers car_check --vin "$VIN" --topic specs
hearth offers car_compare --url "$FIRST_URL" --url "$SECOND_URL" --url "$THIRD_URL"
hearth offers car_model --make Toyota --model Camry --years 2022 --topic recalls
hearth offers car_sale --make Honda --model Civic --trim Sport --years 2020:2023 --zip 94103 --market used --price-usd :25000 --sort price
```

`car_sale` and `car_check` also take `--trim`, `--years` (a year or inclusive `LOW:HIGH`),
`--price-usd` (cash bounds such as `:25000`), `--miles` (inclusive mileage bounds), `--zip`
(the same option as `--destination`), `--market` (`new`, `used`, `enthusiast` or `salvage`),
`--state` (`active` or `sold`) and `--sort` (`price`, `mileage`, `year`, `distance` or
`value`).

The CLI aliases `hearth availability` and `hearth cars` still accept their original arguments.

## Homes, products and jobs

`home_rent` and `home_sale` list US homes. `--destination` is a ZIP, `City, ST` or
`Neighbourhood, City, ST`, and it is required. `--beds` is a number or `LOW:HIGH` such as `3:`
(0 is a studio), `--baths` a minimum, `--features` words every listing must show,
`--min-price` and `--max-price` USD (monthly for rent), `--sort` `price`, `newest` or
`price_per_sqft`, and `--limit` at most 20. `home_sale --state sold` lists recent sales.
`home_check` compares one home's asked rent, or its sale price with `--topic sale`, with
comparable listings. `product` compares one product's current offers across stores, and
`job` finds postings across job sites and an employer's own board.

```bash
hearth offers home_rent --destination 'Austin, TX' --beds 2 --baths 2 --max-price 2500 --sort price
hearth offers home_sale --destination 98101 --radius-mi 5 --state sold --beds 3: --sort newest
hearth offers home_check --destination 78704 --beds 2 --sqft 900 --max-price 2300
hearth offers product 'Sony WH-1000XM6' --market new --max-price 400
hearth offers product --query '65 inch OLED TV' --min-price 800 --max-price 1500
hearth offers job 'data engineer' --employer 'Example Corp' --destination remote --min-price 150000 --sort pay
```

`product` takes the product as its first argument or as `--model`, `--make` when the name
lacks the brand, `--query` for a kind of product, and `--market` (`new`, or `used` with
refurbished). Stock for a ZIP is not available. `job` takes title or keywords first or as
`--query`, `--employer` for one company (its own board first), `--destination` as
`City, ST`, a state or `remote`, `--min-price` as minimum yearly pay in USD, `--start` as the
first posting date (`YYYY-MM-DD`) and `--sort` `newest` (default) or `pay`.

## Search and answers

```bash
hearth evidence 'What is the latest stable version of pydantic?'
hearth evidence 'What happens to the other tasks when one task in a TaskGroup raises?' \
  --url https://docs.python.org/3/library/asyncio-task.html --max-chars 2000
hearth search 'python asyncio taskgroup' -n 5 --site docs.python.org --scrape 2
hearth search 'postgres advisory lock vs select for update' --deep   # read the first results, then order them
hearth batch-search 'kafka consumer lag' 'kafka rebalance protocol' -n 5
hearth search 'rust release notes' --time month --lang en        # results from the last month, in English
hearth batch-search 'tokio runtime' 'async-std runtime' --categories general --time year
hearth evidence 'What changed in the latest Playwright release?' --time month --site github.com --pages 3
```

`evidence` searches, reads the first pages within one time limit (`--wait-s`, 6 s by
default after a search and 30 s with `--url`) and returns the passages that bear on the question inside `--max-chars` (4,000 by
default). With `--url` (up to five) it asks the question of those pages and does not search.
`--pages` (1 to 5, default 5) sets how many results it reads.
Left unset, the limit can stretch a little for a top-three result still being read and for
hearth's own pacing between named pages; a `--wait-s` you set is a hard limit.
For a general search it can reply once it holds three of the requested pages, including
the first, while slower pages are still loading. A two-part question can also show related
links from the pages read, for a follow-up.
For a question that plainly asks for a US-listed company's quote, an earnings date or
calendar, or insider transactions by ticker (`NVDA`, `$MSFT`), it also reads the
publisher's own record (Nasdaq, SEC) and lists it first.
`search --scrape` and `batch-search --scrape` take `--no-fallback` as `scrape` does, and
`batch-scrape` takes `--max-chars` as another name for `--max-chars-each` (per page, at
most 30,000); its whole reply holds at most 60,000 characters, and `-o` writes every page whole.
`--time day|week|month|year` limits `search`, `batch-search` and `evidence` to that period
(`--time-range` is the same option on `evidence`, and `time_range` for the MCP tools).
Pages dated inside the window come first. Other results keep their rank order. “Date not
confirmed on the page” means the read yielded no usable date, or no reader was configured.
“Page was not read within the search limits” means the row limit was reached or the read
did not finish in time. “Page read failed” means the reader encountered a refusal or error.
An in-window engine date is named separately. A result is removed when all its page dates fall outside the window.
When publication and revision disagree, both dates appear on the result. One warning counts the shown outcomes and the pages dropped. The health line identifies
engines asked without the window. Hearth checks the page dates itself, in rank order.
`--lang` takes a language code such as `uk` or `de-DE`, or `all`. Unset, an ASCII query gets
the engines' default language (English) and any other query all languages. On
`batch-search`, `--categories` takes a comma-separated list of engine categories (`general`
when unset).
Every search reply ends with the health of each engine, so an empty result is never
mistaken for "nothing exists".

## Sites

```bash
hearth map https://docs.astral.sh/uv/ --search guide --limit 100
hearth crawl https://docs.astral.sh/uv/concepts/ -o ./notes/uv-concepts --limit 10
hearth crawl https://docs.astral.sh/uv/ -o ./notes/uv-guides --limit 10 --depth 2 --include '/uv/guides/*'
hearth crawl https://docs.astral.sh/uv/ -o ./notes/uv-no-reference --include '/*' --exclude '/uv/reference/*'
```

A crawl respects `robots.txt` and paces itself per host. Without `--include` it keeps to the
start URL's folder and says what it left out. `--exclude` takes a path glob not to follow.
`hearth crawl-status JOB_ID` shows a crawl that outlived the command.

```text
$ hearth crawl https://docs.astral.sh/uv/concepts/ -o ./notes/uv-concepts --limit 10
Job: bce9e137bc01456497b225cf781a37cc · done · 10 visited · 0 queued
Output: …/notes/uv-concepts
Scope: /uv/concepts/, the start URL's folder. 59 same-site links outside it were not followed; include widens it ("/*" is the whole site).
```

## Releases since a date

```bash
hearth changes pypi:fastapi --since 2025-06-01
hearth changes npm:@playwright/test --max-chars 12000
hearth changes github:astral-sh/uv
```

The versions and dates come from the registry, the notes from the project's GitHub
releases. Without `--since` the reply gives only the current and the previous release with
their dates, and the `--since` to pass for their notes.

An excerpt from the FastAPI reply recorded on December 2, 2026, with links and repeated notes omitted:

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

## Docs library

```bash
hearth library add https://docs.python.org/3/library/asyncio.html   # mirrors the 20 asyncio pages
hearth library search 'TaskGroup cancel exception'
hearth library sync --dry-run      # in your project's folder: docs for its locked dependencies
hearth library sync --project ~/work/app --limit 50 --depth 1
hearth library list
hearth library refresh docs.python.org   # crawl one mirror again; without a name, every mirror
hearth library remove docs.python.org    # delete a mirror by host, host/name or root URL
```

The library is a folder of Markdown files (`hearth library path` prints it) with an
`AGENTS.md` that tells an agent what is mirrored and how to search it, so an agent's own
file tools work on it too. `library add` and `library sync` take `--limit` (1 to 500) and
`--depth` (0 to 10); `add` uses the `[library]` defaults (200 and 3) and `sync` uses 100 and 2.
`sync --project` names the folder that holds the lockfiles (default: the current folder).
The MCP `library_sync` takes `project` as the absolute path of that folder, because its default is the
server's working directory, and `pages_each` (1 to 200, default 60).

## Health

```bash
hearth doctor
hearth stats --days 7   # --hosts N lists N hosts with a failed or refused read; 0 lists all
hearth daemon status
hearth daemon logs --lines 50
hearth daemon stop
hearth daemon start
hearth cache stats
hearth cache clear
hearth reads --by day --site docs.python.org --since 2026-11-01
```

`hearth daemon start` starts the daemon, or replaces one that no longer matches the installed
version or the policy files, and prints its PID, version and build. A call starts it
anyway, so you rarely need this. `hearth cache stats` prints the number of cached documents
and searches and the size of the cache file, and `hearth cache clear` deletes the cached
documents and searches. `hearth reads` summarises the local read journal: `--by` groups by
`site` (default), `day`, `hour`, `tool` or `client`, `--site` matches one exact host,
`--since` and `--until` bound the UTC dates (`YYYY-MM-DD`, inclusive), `--json` prints groups
as JSON lines and `--raw` prints individual records. The journal retains 90 days of
daily records. Try `hearth reads --by client` for activity by agent session or
`hearth reads --by day --site HOST` for one site's history and the UTC time span on record.

`--json` on `scrape`, `search`, `batch-search`, `map`, `changes`, `reads` and these
`hearth offers` kinds returns structured output: `home_*`, `car_sale`, `car_check`,
`car_compare`, `car_model`, `product` and `job`. The travel kinds print text only.

## Pages behind a check

Some sites show a “Just a moment...” check, a consent dialog, or a slider or puzzle in
place of the content. A puzzle screen appears as `blocked (verification_widget)`. When
unlock is available and policy allows it, the reply says how to pass it.

**From an agent.** An agent connected with the `unlock` tool (the default `core` set and
`all`) is told to call it, by a `scrape` reply or, for one unread page, by an `evidence`
reply's first line. hearth opens an ordinary Chrome window on the page and posts a
notification with a sound; pass the check in that window. The agent's call waits about a
minute and a half, then calls again while the window stays open, up to `unlock.timeout_s`
(ten minutes by default). Once you have passed, the agent gets the page, and later reads of
the site carry the pass. The window opens only for a check hearth detected that a person can
pass, one window at a time. `[unlock] notify = false` turns the notification off.

**From a terminal.** On the command line, or for an agent without the tool, the reply names
the command:

```bash
hearth unlock 'https://example.com/article'
```

An ordinary Chrome window opens on the page; hearth does not control it. Pass the check
there. The window closes by itself once the site has cleared you (it can take half a
minute), or close it yourself when the page shows. hearth then keeps the cookies the site
set as a *pass* and reads the page the normal way. Later reads of that site carry the pass
for as long as the site honours it: Cloudflare remembers a passed check for 30 minutes by
default, so on many sites a pass is short-lived, and when one stops working hearth removes
it and says to run unlock again. Ctrl-C cancels, and nothing is kept. The command opens the
window for any page you name, including one hearth did not recognise as a check.

```bash
hearth passes                        # sites with a pass: created, expires, last used
hearth passes --forget example.com
hearth passes --forget-all
```

Passes live in `~/.hearth/passes.json`, readable only by you, and are never shown. Unlock
refuses logins, sites whose policy says not to retry, and pages with nothing to pass (a
missing page, an error, a rate limit).

Two more routes exist for blocked pages. The
[browser recovery tier](BROWSER_RECOVERY.md), on by default, retries a detected bot check
once in a separate owned Chrome with its automation markers turned off;
`hearth scrape <url> --no-browser-recovery` skips it for one read. The
[browser-like HTTP transport](BROWSER_HTTP.md), off by default, can retry a typed file URL
that met a bot wall using curl_cffi; it has no established live-site benefit yet. The
[48-host](evals/browser-recovery-2026-11-17.md) and
[November 20](evals/browser-recovery-2026-11-20.md) recovery comparisons record the browser
results and their quality limits, and [the design](DESIGN.md#access-features-and-their-evidence)
lists each access feature with its evidence and what remains open.

## Your own signed-in Chrome

Off by default. [CONNECTED_BROWSER.md](CONNECTED_BROWSER.md) is the full reference; this is
the summary. In per-site mode, reads through the profile over MCP also need
`[connected_browser] allow_mcp = true`; any-site mode includes MCP access unless that
setting is explicitly `false`.

In the default per-site mode, to enable a signed-in read after a visitor check, list the shop in
`[connected_check_fallback] origins` and give it a matching `[[connected_shops]]`, legacy
`[[connected_product_pages]]` or literal `[[connected_read_limits]]` entry. With the site granted in the
[connected-browser extension](CONNECTED_BROWSER.md#automatic-read-after-a-visitor-check)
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
or open the extension's window to connect for a session. With startup enabled, adding
`[connected_keepalive] enabled = true` keeps the granted profile available while Chrome runs,
including reconnecting automatically after a Hearth restart. For a pre-self-update extension, restart Chrome once
after staging. Later installs update a connected profile automatically. [Set up a shop](CONNECTED_BROWSER.md#set-up-a-shop)

Some sites, mostly online shops, refuse hearth's own browser and open in your Chrome. When a
page is refused (HTTP 403 or 418, a visitor check) or comes back almost empty, and no Chrome is
connected, the reply has one line that starts with `For the user:` and names the command below.
It appears once for each site in an agent's session (on the command line, once in half an hour).
Hearth never turns this on by itself, and the line tells the agent to leave it to you.
`hearth browser access off` records a no: the line and the question in `hearth setup` stop.
Install the extension from the [Chrome Web Store](https://chromewebstore.google.com/detail/hearth-connected-reader/mgpffobhheklacjcpcpbbopniofojkmb), then run
`hearth setup --from-store` (or `hearth browser access on --from-store`). Say in its window which
sites it may read ([what each version asks](CONNECTED_BROWSER.md#chrome-web-store-copy)).

To load the extension from a folder instead, run `hearth browser access on`. At a terminal it
opens what you need, prints the steps left to load the extension once, and waits until Chrome has
connected ([details](CONNECTED_BROWSER.md#read-any-site-in-your-profile)). Any local agent that can call Hearth
can then read an unprotected page as you while Chrome runs. `hearth browser access off`
disconnects Chrome and removes the bridge. Built-in protections include common private
workspaces, chat histories and employee portals. Catalog product and search pages use the same
facts and card extraction without shop configuration. Explicit reads can open other shop
pages, including your account pages. A page the public reader finds behind a login, a
subscription preview, a visitor check or an HTTP 403 is read once through the profile.
The public reply labels likely subscription previews above the excerpt and returns a browser-check notice as a block with an empty body.
These automatic reads default to 30 per origin and 60 total in a rolling hour. [Any-site mode](CONNECTED_BROWSER.md#read-any-site-in-your-profile)
also applies to URLs you supply to `evidence`, with up to two attempts per call inside its time budget.

hearth does not use your signed-in profile without an installed extension and a
grant or access mode you select. Per-site grants are the default. Any-site mode excludes
common financial, mail, messaging, account, cloud, password, patient and government hosts.
That list is incomplete and you can extend it. The profile may supply an ordinary login or
subscription page. Returned content is delimited as untrusted, and visits can appear in
your account history.

## Run from a checkout

For development, clone the repository and use its locked environment on macOS:

```bash
git clone https://github.com/yyatsiuk/hearth.git
cd hearth
./scripts/setup-mac.sh
uv run hearth --help
```

The script uses the same setup as the wheel. Set `HEARTH_HOME` to give a development
checkout its own search service. Each checkout's `.venv/bin/hearth` connects to its own
daemon. [CONTRIBUTING.md](../CONTRIBUTING.md) covers the test suites and the eval loop.

### The eval kit

`hearth eval` is for contributors who change how pages are read. It scores extraction
against the cases in `evals/cases` and is not part of everyday use.

```bash
hearth eval capture                       # fetch every case once and store it under ~/.hearth/evals
hearth eval run --offline                 # re-score extraction from the stored captures
hearth eval check                         # short verdict against evals/accepted.json; exit 1 on a regression
hearth eval run --live --only <case-id>   # one case against the live web
hearth eval compare RUN_A RUN_B           # two runs side by side: run directories or evals/accepted.json
```

`eval score --outputs DIR` scores another reader's output files. `eval accept RUN` records a
run as the accepted one, and `eval baseline` runs a competing reader (Firecrawl by default)
at a cost in API credits; the maintainer runs both. `HEARTH_EVALS_DIR` moves the folder.
[CONTRIBUTING.md](../CONTRIBUTING.md#evals) and [evals/README.md](../evals/README.md) cover
writing cases and the full loop.
