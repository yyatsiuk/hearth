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

MCP tool discovery works with the daemon offline. The first tool call can start it. An open
session using daemon-rendered replies picks up rendering changes on its next call after
the upgrade. If hearth reports updated tool definitions, refresh the host's
tool list or reconnect. Sessions from before daemon-rendered replies need one restart.

`hearth mcp` lists the `core` set by default: `evidence`, `scrape`, `search`, `changes` and
`batch_scrape`, about 3,000 input tokens a turn. `--tools small` leaves out `batch_scrape`
(about 2,750), `--tools research` adds `batch_search` (about 3,350), and `--tools all` lists
all fifteen tools, `offers` included (about 6,100). `[mcp] tools` in `config.toml` selects a
set for every registration without `--tools`. Until 2026-11-30 the default was `all`; an
install that wants every tool sets `[mcp] tools = "all"`.
[MCP tool sets](CONFIGURATION.md#mcp-tool-sets)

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

On JSON or XML, ask for named fields and identify the record with a value or
glob, for example `--query 'newest 17.*-bookworm name and last_updated'`.
You can also ask for a specific identifier such as `17.12-bookworm`, or name
the date field to use for `newest`. The reply shows each record's source path
and array counts, including the match count when only some matches fit. A large data
document opens with keys, lengths and samples. Use `--offset 0` to page through
the raw text, or `-o` to save the full document.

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
| `calendar` | For “which day is cheapest?”, pass both dates in **one call** for up to 31 consecutive days. For a seven-day week, KAYAK’s flexible-date grid adds prices across airlines. The tool also reads Alaska’s one-way calendar and tries Ryanair when Alaska misses a date. Other intervals use the carrier calendars. Each reply names the sources that supplied dates. It lists all ties within their observed fares. Missing days are marked `?` and withhold the overall minimum. Daily lows carry no itinerary or stop guarantee. |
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
```

The CLI aliases `hearth availability` and `hearth cars` still accept their original arguments.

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
Left unset, the limit can stretch a little for a top-three result still being read and for
hearth's own pacing between named pages; a `--wait-s` you set is a hard limit.
For a question that plainly asks for a US-listed company's quote, an earnings date or
calendar, or insider transactions by ticker (`NVDA`, `$MSFT`), it also reads the
publisher's own record (Nasdaq, SEC) and lists it first.
`search --scrape` and `batch-search --scrape` take `--no-fallback` as `scrape` does, and
`batch-scrape` takes `--max-chars` as another name for `--max-chars-each` (per page, at
most 30,000); its whole reply holds at most 60,000 characters, and `-o` writes every page whole.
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
