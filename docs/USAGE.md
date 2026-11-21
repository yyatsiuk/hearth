# Using hearth from the command line

The CLI and the MCP server are two front doors to the same daemon, so a command here does
what the tool of the same name does for an agent. `hearth --help` and
`hearth <command> --help` list every option. Quote a URL that holds `?` or `&`, since the
shell treats those characters itself.

## Install and update

```bash
uv tool install git+https://github.com/yyatsiuk/hearth && hearth setup
uv tool upgrade hearth && hearth setup   # later, to apply an update
```

The Git install needs read access while the repository is private. Setup checks the reader,
starts search if Docker is available, and prints the registration commands for your agent.
Use `hearth setup --dry-run` to see the files and commands. Use `hearth setup --quick` to
check the search service without querying upstream engines. See the
[requirements and troubleshooting](../README.md#requirements).

### Linux setup

On minimal Debian 13, install Git, uv and these system packages. Run Playwright from
hearth's installed tool environment so the Chromium revision matches the Python package.

```sh
sudo apt-get install procps libatomic1
"$(uv tool dir)/hearth/bin/python" -m playwright install --with-deps chromium
hearth setup
```

Run hearth and the browser download as a regular user. Playwright can request administrator
access for the system packages. In a container, Chromium also needs a working sandbox.
The Debian test used a non-root user, 1 GiB of shared memory and Playwright's published
Docker seccomp profile. The default Docker profile on the test host gave `No usable sandbox`.
[Playwright container setup](https://playwright.dev/python/docs/docker)

Without Docker in the reader environment, setup checks a real page and reports search
as unavailable. For a sibling SearXNG on the same private container network, set
`HEARTH_SEARCH__SEARXNG_URL=http://searxng:8080` to its service address. On Debian arm64
the extension loaded in a disposable Chromium profile and connected to the daemon.
Hidden-window mode, scanned-PDF OCR and the interactive unlock window require macOS.
[Platform measurements](evals/linux-2026-11-20.md)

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
hearth batch-scrape https://example.com https://example.org -o ./notes/batch
```

`--section` takes a number or a title from `outline`. `--query` shows the passages that
match a question, in page order, within the size limit. `--screenshots` saves the page top
and its charts and figures as PNG files under `~/.hearth/shots/` and lists their paths. A
long PDF is read a window of pages at a time; `--first-page N` reads the window that starts
at page N.

## Travel availability

Use airport codes for flights. Omit `--end` for one way. A return fare covers both legs for
one adult. Use a city and both dates for lodging. The lookup checks that Booking.com applied the hotel property
filter. Each result covers one room for the requested one or two adults.

```bash
hearth availability flight JFK --origin SFO --start 2027-02-09 --compare
hearth availability flight ORD --origin LAX --start 2027-02-09 --end 2027-02-16
hearth availability hotel Lisbon --start 2027-02-09 --end 2027-02-12 --adults 2
```

In the full MCP set, call `availability` with the same fields, for example
`{"kind":"hotel","destination":"Lisbon","start":"2027-02-09","end":"2027-02-12","adults":2}`.
The reply shows up to five offers in source order. Flight times are local and preserve
next-day arrivals. Each room price is the quoted stay amount, with a calculated average
per night. An unspecified tax treatment needs a check before comparing two quotes.

For one-way flights, `--compare` or MCP `compare=true` reads Google Flights as well as
KAYAK. It keeps only offers with matching airports, date, local times, carrier label,
stop count and USD fare. Each source has its own read time. Fare brands come from KAYAK.
The two sites may quote different prices, so this mode can return fewer than five matches.
For hotels, the comparison table includes dated Trip.com URLs that show a quoted stay total
including taxes and fees for Lisbon, London and New York. [Measured results](evals/availability-2026-11-20.md)

To inspect the complete results page, copy the source URL into
`hearth scrape "$url" --fresh --browser public --no-browser-recovery --no-fallback`. An empty or partial reading
leaves availability unknown. On a visitor check, use the reader's suggested next step.
If the owner has already connected Chrome and granted that exact origin,
`hearth scrape "$url" --fresh --browser connected --no-fallback` reads the same URL. A path-limited
grant may refuse its query parameters. [Connected reader](CONNECTED_BROWSER.md)

## Search and answers

```bash
hearth evidence 'What is the latest stable version of pydantic?'
hearth evidence 'What happens to the other tasks when one task in a TaskGroup raises?' \
  --url https://docs.python.org/3/library/asyncio-task.html --max-chars 2000
hearth search 'python asyncio taskgroup' -n 5 --site docs.python.org --scrape 2
hearth search 'postgres advisory lock vs select for update' --deep   # read the first results, then order them
hearth batch-search 'kafka consumer lag' 'kafka rebalance protocol' -n 5
```

`evidence` searches, reads the first pages within one time limit (`--wait-s`, 6 s by
default) and returns the passages that bear on the question inside `--max-chars` (4,000 by
default). With `--url` (up to five) it asks the question of those pages and does not search.
Every search reply ends with the health of each engine, so an empty result is never
mistaken for "nothing exists".

## Sites

```bash
hearth map https://docs.astral.sh/uv/ --search guide --limit 100
hearth crawl https://docs.astral.sh/uv/concepts/ -o ./notes/uv-concepts --limit 10
hearth crawl https://docs.astral.sh/uv/ -o ./notes/uv-guides --limit 10 --depth 2 --include '/uv/guides/*'
```

A crawl respects `robots.txt` and paces itself per host. Without `--include` it keeps to the
start URL's folder and says what it left out:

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
releases. Without `--since` the reply covers the last twelve months.

## Docs library

```bash
hearth library add https://docs.python.org/3/library/asyncio.html   # mirrors the 20 asyncio pages
hearth library search 'TaskGroup cancel exception'
hearth library sync --dry-run      # in your project's folder: docs for its locked dependencies
hearth library list
```

The library is a folder of Markdown files (`hearth library path` prints it) with an
`AGENTS.md` that tells an agent what is mirrored and how to search it, so an agent's own
file tools work on it too.

## Health

```bash
hearth doctor
hearth stats --days 7
hearth daemon status
hearth daemon logs --lines 50
hearth daemon stop
```

`--json` on `scrape`, `search`, `batch-search`, `map` and `changes` returns structured
output.

## Pages behind a check

Some sites put a check in front of the page: "Just a moment...", a captcha, a consent
dialog. hearth reports those as blocked, and when a person can pass the check the result
names the command, so your agent can ask you to run it:

```bash
hearth unlock 'https://example.com/article'
```

An ordinary Chrome window opens on the page; hearth does not control it. Pass the check
there. The window closes by itself once the site has cleared you (it can take half a
minute), or close it yourself when the page shows. hearth then keeps the cookies the site
set as a *pass* and reads the page the normal way. Later reads of that site carry the pass
for as long as the site honours it: Cloudflare remembers a passed check for 30 minutes by
default, so on many sites a pass is short-lived, and when one stops working hearth removes
it and says to run unlock again. Ctrl-C cancels, and nothing is kept.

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
results and their quality limits, and [delivery status](ACCESS_STATUS.md) lists what has
shipped and what remains.
