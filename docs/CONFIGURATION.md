# Configuration and behaviour reference

The [README](../README.md) covers installation and everyday use. This page is the
reference: every setting, how output files are written, how crawls and searches pace
themselves, the host policy, egress routes, the optional Firecrawl recovery, and the
daemon. [DESIGN.md](DESIGN.md) explains why each choice was made.

A large CSV/XLSX lookup uses an explicit `timeout_s` (CLI `--timeout`) for transfer and parsing
together. With the default deadline the transfer has the ordinary 30 seconds. A completed
oversized download can reserve up to 30 more seconds to finish scanning. Its fixed limits
are 96 MiB downloaded, 768 MiB of expanded workbook parts, and a
256 MiB parser RSS guard. Active workers use private files under `$HEARTH_HOME/run/tables`.
Focused reads retain completed oversized downloads under `$HEARTH_HOME/cache/tables`
for `cache.ttl_file_s` (seven days by default). Retained table bodies and metadata share
a separate `cache.max_bytes` budget (300 MiB by default). The oldest downloads leave
first. Active workers finish against the version they opened, including during refresh.

## Common settings

Everything works without a config file. The settings most people touch:

- `[[policy]]` host rules: deny a host or its API subdomain, slow a site down, limit
  concurrency, or forbid paid recovery for it. [Host policy](#host-policy)
- `[mcp] tools` selects the tool set an agent sees. [MCP tool sets](#mcp-tool-sets)
- `[browser_recovery] enabled = false` turns off the retry in a second browser after a bot
  check; `[recovery] archive = false` and `open_copy = false` stop looking up copies of
  blocked pages. [Copies of blocked and gone pages](#copies-of-blocked-and-gone-pages)
- `[fallback.firecrawl]` turns on paid recovery of blocked pages through
  [Firecrawl](https://firecrawl.dev) with a monthly credit cap. It is off by default; CLI
  `--no-fallback` or MCP `fallback=false` refuses it for one call.
  [Firecrawl recovery](#firecrawl-recovery-optional)
- `[egress.*]` and `[routing]` send bulk crawls through a fixed proxy. [Egress routes](#egress-routes)
- `[adapters.reddit]` holds the app credentials Reddit threads need.
- `[official_sources] contact` adds your email to requests to SEC, NWS and Open Library.

## Settings

Runtime state defaults to `~/.hearth`. Set `HEARTH_HOME` to run an isolated instance.
Settings are read in this order: constructor arguments, `HEARTH_*` environment variables,
`$HEARTH_HOME/config.toml`, then the defaults below. Nested environment keys use `__`, for
example `HEARTH_SEARCH__SEARXNG_URL=http://127.0.0.1:8081`.

The opt-in switches and caps are strict: they accept a TOML boolean or integer and nothing
else, so you can set them in `config.toml` only. Setting one through the environment stops
startup with a validation error, because the environment supplies a string. The keys are
`fallback.firecrawl.enabled`, `fallback.firecrawl.monthly_credit_cap`,
`connected_startup.enabled`, `connected_keepalive.enabled`, `connected_session.idle_minutes`,
`connected_any_site.enabled`, `connected_any_site.protect_builtin`,
`connected_any_site.per_origin_per_hour` and `connected_any_site.total_per_hour`. The booleans
in `[[policy]]` and the `automatic_reads_per_hour` values are strict as well, and sit in
tables the environment cannot reach.

A value outside the range in the block below (a trailing `# 1 to 16` comment on its key)
stops startup with a validation error. A numeric key with no range comment has no bound.

A running daemon checks the machine policy file and `config.toml` before it admits each
request and rereads both when either changed. Host rules (`[[policy]]`,
`[policy_defaults]`), the `[crawl]` limits `max_host_concurrency` and
`min_host_interval_s`, and `[browser_recovery] enabled` apply to the next request. Settings
the daemon uses when it or its Chrome starts, such as `[browser]`, `[settle]`,
`[ad_blocking]` and `[daemon]`, keep their old values, and a running daemon keeps the
environment variables it started with. After changing one of those, or when unsure, run
`hearth daemon stop`. A successful stop waits for that daemon's Chrome processes to exit.
The next call starts a daemon with the new settings. `hearth doctor --quick` includes a line with the PIDs and termination
command for abandoned hearth or pytest browser profiles that it can identify.

Four more environment variables are not settings. `HEARTH_POLICY_FILE` names the machine
policy file ([Host policy](#host-policy)). `HEARTH_EVALS_DIR` moves the eval folder, which
defaults to `$HEARTH_HOME/evals`. `SEARXNG_SECRET` is the search container's secret,
64 hexadecimal characters that `hearth setup` generates into `search/.env`; setup ignores a
value in your shell. `HEARTH_SEARXNG_PORT` is that container's port ([Search](#search)).

```toml
[browser]
mode = "auto"                 # auto | hidden | headless (auto: a window nobody sees on macOS, and on Linux with Xvfb; else headless)
sandbox = true                # false only in a container that refuses Chrome's sandbox; see LINUX.md
# chrome_app = "/Applications/Google Chrome.app"  # optional explicit location
max_tabs = 8                  # 1 to 16
idle_close_s = 120            # seconds to keep the owned Chrome after the last operation; 0 quits it at once (0 or more)
viewport_width = 1280
viewport_height = 900

[browser_recovery]
enabled = true               # separate Chrome retry on a detected bot check; false turns it off, --no-browser-recovery for one read
timeout_s = 40               # 5 to 90; attempt budget, cleanup uses the outer request reserve
profile = "fresh"            # persistent keeps only dedicated recovery cookies between runs

[reading]
core = "rust"                # default: Rust in the builds that hold its library, else Python; "python" never uses it; "compare" reads both ways and counts differences

[browser_http]
enabled = false              # needs the browser-http extra, see BROWSER_HTTP.md
public_html = false          # read ordinary public HTML over identified HTTP before rendering
timeout_s = 8                # 1 to 30; one browser-like HTTP attempt after a typed URL meets a bot wall

[http_first]
enabled = true               # plain HTTP, no Chrome, for hosts whose pages read the same both ways
agreements = 3               # 1 to 50; agreeing browser/HTTP comparisons in a row before a host is trusted
spot_check_every = 10        # 1 to 1000; every Nth HTTP read of a trusted host is also read in Chrome
timeout_s = 5                # 1 to 30; the plain request; a slower answer goes to the browser

[http_rescue]
after_s = 8                  # 0 to 120; Chrome still busy after this: also ask over HTTP (0 = off)

[evidence]
render_after_s = 0.8         # 0 to 30; Chrome waits this long for a page's plain request before it starts (0 = at once)
prefer_render_s = 1          # 0 to 30; an evidence page rendered by then is read so; after, plain HTTP stands in

[evidence_spares]
after_s = 1.5                # 0 to 30; a page with no plain reading to come gets the next result read beside it (0 = never)
pending_after_s = 3          # 0 to 30; the same for a page whose plain request is still on its way (0 = never)
running = 2                  # 0 to 5; reads beyond `pages` running at once in one call
extra = 3                    # 0 to 9; results started beyond `pages` in one call (0 = only the first pages)
keep_first = 2               # 0 to 5; the first results that get no spare and are waited for (limits: [evidence_enough])

[evidence_enough]
readings = 3                 # 1 to 5; an evidence call answers once it holds this many readings (and its first results ended)
later_kept_s = 2.5           # 0 to 30; with that many in hand, wait this long for kept results after the first (0 = to the deadline)
first_kept_s = 3.5           # 0 to 30; the same for the first result and primary listings (0, or a set wait_s: to the deadline)

[evidence_reply]
after_s = 0.6                # 0 to 30; grace after a general search for enough of the requested pages, including the first (0 disables)

[evidence_extend]
extra_s = 6                  # 0 to 6; how long a searching call may wait past an unset wait_s for its top three results (0 = off)

[evidence_early]
enabled = true               # begin reading pages the first engines agree on while the search runs
top = 3                      # 1 to 10; a page within the first `top` results...
engines = 2                  # 1 to 5; ...of this many engines that have answered
most = 5                     # 1 to 5; pages begun early in one call
ahead = 5                    # 0 to 12; plain requests sent before the order is settled, in one call (0 sends none)
ahead_top = 3                # 1 to 10; ...only for pages among this many first ones of the order so far
settled = 3                  # 0 to 5; engines whose answers settle the order: its first pages are read at once (0 waits for the final order)
pick = false                 # true: pick passages from each page as it arrives, not from all of them at the end (more work, a shorter end)

[early_answers]
enabled = true               # answer a scrape with a query once its passage stands; the page finishes loading behind the reply

[ad_blocking]
enabled = true               # refuse requests to listed ad and tracker hosts in hearth's Chrome

[mcp]
tools = "core"               # core | small | research | all (offers included); see MCP tool sets

[connected_browser]
# allow_mcp = false          # explicitly disable signed-in MCP reads in either mode
login_fallback_origins = []  # exact origins eligible for automatic sign-in fallback (at most 100)
click_checks = true          # click a Cloudflare checkbox in your own Chrome (never in hearth's)

[connected_any_site]
enabled = false              # stage the corresponding Chrome manifest with hearth browser install
protect_builtin = true       # protected.toml host, suffix and portal rules
also_protect = []            # additional domains including their subdomains (at most 500)
allow_protected = []         # exact host exceptions to built-in rules only (at most 500)
per_origin_per_hour = 30     # 0 to 1000; automatic attempts, lower site-specific caps still apply
total_per_hour = 60          # 0 to 1000; automatic attempts across all origins in a rolling hour

[connected_check_fallback]
origins = []                 # exact origins read through the profile after a visitor check (at most 100)

[connected_offers_search]
origins = []                 # exact origins whose search page a product call may run as you, each also in [[connected_shops]] (at most 100)

# Optional limits on an existing connected site grant, one table per exact origin.
# [[connected_read_limits]]
# origin = "https://shop.example.com"
# path_prefixes = ["/products"]
# automatic_reads_per_hour = 30   # 0 to 1000, in all three tables below

# Select one built-in shop by its exact HTTPS origin.
# [[connected_shops]]
# origin = "https://www.target.com"
# automatic_reads_per_hour = 30

# Product-only access for Amazon and Walmart.
# [[connected_product_pages]]
# origin = "https://www.amazon.com"
# layout = "amazon"             # amazon | walmart
# automatic_reads_per_hour = 30

[connected_startup]
enabled = false              # connect a loaded extension on Chrome startup or extension reload

[connected_keepalive]
enabled = false              # keep a startup-opted-in profile connected while Chrome runs

[connected_session]
idle_minutes = 15            # minutes a connected profile stays connected without an explicit connected read (1 to 1440)

[unlock]
timeout_s = 600               # seconds the unlock window waits for you to pass a check; above 0, at most 1800
notify = true                 # a notification with a sound when an agent's `unlock` call opens the window

[settle]
max_s = 8.0
challenge_max_s = 15.0
sample_ms = 250
stable_samples = 3
scroll_max_steps = 12
scroll_max_s = 4.0
virtual_scroll_max_steps = 32  # scroll steps on a virtual list or table (scroll_max_steps otherwise)
virtual_scroll_max_s = 8.0     # scroll seconds on a virtual list or table (scroll_max_s otherwise)

[cache]
ttl_html_s = 86400
ttl_file_s = 604800
ttl_blocked_s = 600
ttl_not_found_s = 600        # a 404 or 410 is remembered this long; fresh=true asks again
ttl_search_s = 900
max_bytes = 314572800
open_page_s = 300             # a no-store page answers its MCP session again this long; 0 to 3600, 0 turns it off
open_pages = 8                # such pages held at once, oldest first out; 0 to 64
open_pages_bytes = 33554432   # memory they may take together; 0 or more

[crawl]
workers = 8                   # 1 to 32
max_host_concurrency = 4      # 1 to 16
min_host_interval_s = 0.25    # 0.25 or more

[routing]
scrape = "direct"
batch = "direct"
crawl = "direct"
eval = "direct"

[fallback.firecrawl]
enabled = false
credentials = "firecrawl-cli"
monthly_credit_cap = 200      # 0 or more
api_url = "https://api.firecrawl.dev/v2/scrape"   # HTTPS; http only for a loopback address

[search]
searxng_url = "http://127.0.0.1:8081"   # leave it out unless you run your own SearXNG; set, it is what hearth asks
timeout_s = 15.0
min_interval_s = 2.0         # 0 or more; seconds to replenish one of two search starts
straggler_wait_s = 2.5        # above 0, at most 15; an engine silent this long is given up once most have answered
cjk_engines = ""              # empty: CJK queries use the default engines
disabled_engines = []         # engine names to exclude, "keenable" among them; see Engines
deep_results = 10             # 1 to 20; first results a deep search reads
deep_timeout_s = 10.0         # above 0, at most 15; seconds for those reads

[output]
default_max_chars = 30000
extra_roots = []

[library]
max_bytes = 2147483648        # mirrors are evicted least recently searched first
default_limit = 200
default_depth = 3

[policy_defaults]
# Uncomment to make these values hard caps for bulk jobs too; the concurrency cap also stops
# silent requests lending places. silent_after_s: no reply for this long stops holding the
# host (0: never).
# default_min_interval_s = 1.0   # 0 or more
default_jitter_s = 0.5           # 0 or more
# default_max_concurrency = 2    # 1 or more
allow_private_hosts = false
silent_after_s = 1.0             # 0 or more

[daemon]
idle_exit_s = 1800
log_max_bytes = 10485760
log_backups = 3

# Optional site API credentials. Reddit refuses anonymous clients, so Reddit threads
# need an app's client id and secret; the others only raise API rate limits.
[adapters.reddit]
# client_id = "..."
# client_secret = "..."       # or HEARTH_ADAPTERS__REDDIT__CLIENT_SECRET
[adapters.github]
# credentials = "gh-cli"                  # GitHub CLI for github.com
# credentials = "keychain:hearth-github"  # alternative macOS Keychain service
# token_env = "GITHUB_TOKEN"              # takes precedence if nonempty in the daemon
[adapters.stackexchange]
# api_key = "..."

# Optional email address to include in the User-Agent sent to SEC, NWS and Open Library endpoints.
# With the setting absent, these services receive just hearth/<version>. Only this file supplies it.
# The same contact applies when a public search form resolves to one of these endpoints.
[official_sources]
# contact = "reader@example.org"

[recovery]
open_copy = true              # a blocked paper is read from an open-access copy (by DOI)
archive = true                # a blocked or gone page, or one whose site is down, is read from the Internet Archive
archive_max_age_days = 730    # 1 or more; oldest capture accepted for a page that is not gone
min_time_s = 5                # 0 to 60; least time left in the read's deadline to look for a copy

# Optional host policy: the longest matching host wins, including subdomains.
# [[policy]]
# host = "example-forum.com"
# deny = false
# deny_subdomains = ["api", "trpc"]
# min_interval_s = 10.0          # 0 or more
# max_concurrency = 1            # 1 or more
# retry_on_block = false
# fallback = false
# connected_browser = false      # keep this host off the signed-in Chrome reader
# egress = "direct"             # optional fixed route; machine pins take precedence
# note = "Use the dedicated tool for this site."
```

To use a token for `hearth changes` and GitHub README, issue and pull request reads,
uncomment one `credentials` line above. For Keychain, enter the token at the prompt.

```sh
/usr/bin/security add-generic-password -a "$USER" -s hearth-github -U -w
```

With `gh-cli`, hearth runs `gh auth token --hostname github.com`. It looks for an
executable `gh` in the absolute directories on the daemon’s `PATH` in order, then
`/opt/homebrew/bin`, `/usr/local/bin` and `/usr/bin`. The token is loaded on first
use and kept in the daemon’s memory. An HTTP 401 from the GitHub API triggers one new
lookup and retry for a request that sent a token. A nonempty `token_env` in the daemon takes
precedence. Run `hearth doctor` to see the source the daemon uses or recheck a failed
lookup after correcting it. The credential check makes no GitHub request.

Chrome is found in `/Applications` or `~/Applications` on macOS. On Linux hearth uses Google
Chrome, else the Chromium that the distribution packages. For another location set
`[browser] chrome_app` to an absolute `.app` or executable path. An invalid explicit path
fails instead of silently selecting another browser.

## Host policy

`[[policy]]` tables in `config.toml` set per-host rules. A second layer of machine
restrictions lives in `~/.config/hearth/policy.toml` (or the file named by
`HEARTH_POLICY_FILE`) and contains only `[[policy]]` tables. Every hearth process loads it,
even one with a temporary `HEARTH_HOME`, so it is the place for rules that must always
hold, such as never touching a site's API subdomain. The default file is optional; an
explicit `HEARTH_POLICY_FILE` must exist. Unreadable or malformed policies stop startup.
Use bare hostnames (or IP literals) and single subdomain labels such as `api`, without
schemes, wildcards, ports or dotted subdomains.

Matching machine rules combine with the most specific home rule: any deny or denied
subdomain wins, intervals take the larger value, concurrency takes the smaller value, and
`retry_on_block = false` or `fallback = false` wins. Home rules and settings overrides
cannot relax machine restrictions. A running daemon reloads changed policy files before
admitting a request and fails closed until an invalid change is repaired. `hearth doctor`
prints the loaded rule counts, file paths and content hashes of both layers.

On the public reader, URLs are normalised: tracking query fields and fragments are removed, other query bytes
keep their order. The private-network guard checks literal addresses and every DNS answer,
including IPv4-mapped IPv6. Private, loopback, CGNAT, link-local, unspecified, multicast
and reserved addresses are refused unless `allow_private_hosts` is set. Connections are
pinned to the admitted IPs while keeping the original Host header and TLS identity, so a
second DNS lookup cannot bypass admission.

## MCP tool sets

`hearth mcp` lists the seven `core` tools by default, and `hearth setup --register` writes
no `--tools`, so a registration follows the home's `[mcp] tools`.

| Set | Tools | Input tokens a turn |
|---|---|---:|
| `core` (default) | `evidence`, `scrape`, `search`, `changes`, `batch_scrape`, `unlock`, `save` | 2,980 before `unlock` and `save` |
| `small` | `evidence`, `scrape`, `search`, `changes`, `save` | 2,733 before `save` |
| `research` | the `core` tools and `batch_search` | 3,319 before `unlock` and `save` |
| `all` | all seventeen: also `outline`, `map`, `crawl`, `crawl_status`, the four library tools and `offers` | 6,052 before `unlock` and `save` |

Tokens are what a turn costs with the set loaded and no tool called (Sonnet 5.5 in Claude
Code's print mode, 2026-11-30; 590 with no server).
[BENCHMARKS.md](BENCHMARKS.md#cost-of-the-tool-list-2026-11-30) gives the measurement method.
`offers` is listed only in `all`: add
`--tools all` to a registration's arguments, or set `[mcp] tools = "all"`, to use it over
MCP. Use `all` for maps, outlines, crawling and the docs library too.
If the agent calls a known tool outside its set, Hearth tells it how to reconnect with `all`.
`hearth doctor` shows the set selected by each user-level registration that setup supports,
and says when the home pins a set other than the default.
Use `hearth offers` from the CLI. Each travel source uses a fresh public scrape with paid fallback off. Flight lookups try Google Flights if KAYAK cannot supply a matching fare. `--compare` requests both. A source that times out, rate-limits or still shows an unfinished search cools down for ten minutes in the running daemon. Calendar mode reads Alaska Airlines and tries Ryanair for an incomplete calendar month. A seven-day lookup also checks KAYAK’s flexible grid. A named hotel comparison also searches for the property’s official site and follows its public booking link when the reservation engine is supported. London–Paris train lookups use the public Eurostar search. Airport car lookups use KAYAK’s completed vehicle totals. KAYAK flights, flexible weeks and car lookups have a 70-second scrape deadline. Ryanair’s calendar has 20 seconds. Other availability sources have 40 seconds. Sort order and filters are per request. Host policy and pacing apply.

The server argument `--tools core|small|research|all` takes precedence over
`HEARTH_MCP__TOOLS`, which takes precedence over `[mcp] tools`; all three accept each of the
four sets. A connection selects its set when it starts, and a `config.toml` that cannot be
read at that moment gives the session every tool.

The installed daemon supplies tool definitions and rendered replies. MCP discovery uses
the packaged catalog if a daemon is unavailable and waits at most 150 ms for a listening
daemon's catalog. The first tool call can start the daemon. An open MCP session picks up
rendering changes on its next call. Tool arguments, descriptions and names refresh when
the host lists tools again.

## Output files

The text reply's content budget comes from `[output] default_max_chars` unless
the call supplies its own limit. Titles and other header fields have separate
display caps. Large JSON and XML previews use the content budget for the shape
or requested fields. Raw paging and saved files retain access to the source.

For a sequential `scrape`, `--max-chars` limits the number of source characters in the
body. Headers, delimiters and continuation instructions are extra. When a page is cut short,
the next `offset` can be earlier than the limit to keep a paragraph, line or word whole.
Code fences are closed and reopened at slice boundaries. Untrusted-content delimiters
carry a fresh random token on every response.

`save`, `map`'s `save_to` and `crawl`'s `out_dir` (MCP) and `-o` (CLI) may write inside the client's working directory,
the system temp directories, `$HEARTH_HOME/out` and any `[output] extra_roots`. Symlinks are
resolved, files are created through directory descriptors so a symlink cannot redirect
them, and final file symlinks are not followed. MCP paths may not contain hidden
components, and a saved page requires `.md`, `.markdown`, `.txt`, `.json`, `.xml`, `.atom` or `.rss` (`.csv` for table rows). Existing files are
kept by default. Crawl and batch output reserves `index.json` and `index.md` before fetching;
reusing a directory requires the CLI's `--overwrite` (MCP cannot overwrite). Successful pages
are numbered Markdown files with front matter; failed pages appear only in the indexes.
The daemon gives a batch up to 120 seconds of elapsed read time, including queueing.
It keeps completed pages and records the outcome of every URL in the index.

## Passes

`hearth unlock <url>` stores the cookies a site set after you passed its check in hearth's
window as a pass in `$HEARTH_HOME/passes.json` (mode 0600; cookie values are credentials and
appear nowhere else). Ordinary reads of that site add them to their throwaway browser
context; Chrome sends each cookie only where its own domain and path allow. `hearth passes`
lists them without values; `--forget <site>` and `--forget-all` remove them. A host with
`retry_on_block = false` never gets a pass, and reads through a proxy route never send one.

## Cache

Only successful, non-thin documents and short-lived block results are cached. When policy
allows a retry, a newer pass for the site supersedes its cached passable check. Files get the
longer TTL. `fresh` bypasses the cache; `max_age_s` can shorten freshness. Search results are
keyed by every search option; empty, degraded or warning-bearing responses are not stored.
SQLite commits each reading before replying. A timer checks capacity 30 seconds after the first write
in a group. Above `max_bytes`, it evicts the oldest entries with 1% headroom and compacts the file.
Compaction yields to foreground cache work and resumes on a later check. The file can exceed
the cap meanwhile. A restarted daemon also checks its existing cache. Firecrawl
results never outlive the HTML TTL and keep their provider attribution on cache hits.
Product reads and stock-bearing shop listings expire after 60 seconds or the configured
HTML TTL, whichever is shorter. A successful cached read opens with its age in seconds, minutes or hours.
For data that changes within the hour, `fresh` asks the site again and `max_age_s`
sets the oldest acceptable cached read.

## HTTP first

With `[http_first] enabled = true` (the default), a host's pages are read in Chrome first, and after
each reply a background comparison asks the same page over plain HTTP (hearth's own
`hearth/<version>` client) and extracts it without a browser. When `agreements` comparisons
in a row agree (0.95 or more of each reading found in the other), the host is trusted: its pages are asked over HTTP first and returned
without rendering, in a fraction of the time (0.30 s against 3.22 s at the median on the
eval's HTML pages). A refusal, timeout, non-HTML or thin answer goes to
Chrome as if HTTP had never been tried, and then the host has to earn its trust again, as
it does when a spot check (every `spot_check_every`-th HTTP read, read again in Chrome in
the background) disagrees. Such a page says `html via plain HTTP` in its header and has
`meta.html_source = "http_first"`; `browser_http=false` (CLI `--no-browser-http`) always
renders. Batches and `evidence` calls use it (see Evidence reads); crawls, evals,
deep-search glances, full mode, screenshots, images, URL fragments, hosts with a
pass and hosts whose policy has `retry_on_block = false` do not, and neither do calls that
select the public-HTML path
(`browser_http=true` or `[browser_http] public_html`). The per-host record lives in the
cache database (`http_first_hosts`), survives restarts and `hearth cache clear`; delete
that table to start over. The comparison and thresholds, and the reasons for them,
are in [DESIGN.md](DESIGN.md) section 5, HTTP first.

`[http_rescue] after_s` (default 8, `0` turns it off) rescues pages Chrome cannot finish in time.
A read with a short limit asks sooner, at 40% of its time (2.4 s into a 6 s read).
When Chrome is still reading such a page (same reads as above, on a host that is not
trusted) that many seconds after it began, the page is also asked once over plain HTTP. If
Chrome finishes, its reading is the reply and that one request is the host's comparison; if
Chrome runs out of time and the plain reading passed the checks, the plain reading is the
reply instead of the timeout error. Chrome keeps its full time; it is given up 0.5 s before
the deadline only when a passing plain reading is in hand, so the reply still arrives within
`timeout_s`. Such a page has `meta.html_source = "http_rescue"`, the warning
`browser_timeout` and the header line "Chrome did not finish this page in time. This is its
HTML read over plain HTTP, not rendered: ...". It is cached like any page (so reading on with
`offset` does not wait again) and reused while HTTP first and the rescue are on and
`browser_http` is omitted; `fresh=true` tries Chrome again. A rescue does not change the
host's record. A block, a refusal, a 404 or a network error keeps its own status.

## Evidence reads

When `evidence` searches, `/v1/evidence` can start reading pages during the search.
Its shared `wait_s` budget starts when the search finishes. With explicit `urls`,
`/v1/evidence-read` counts `wait_s` from receipt of the request, including queue time. Both endpoints
stop unfinished reads 0.25 seconds before the end of their budget to prepare the reply.

When the caller leaves `wait_s` unset (6 s), the budget can stretch. `[evidence_extend]
extra_s` (default 6, `0` turns it off) is how long a searching call may wait past it for
those of its three best-ranked results still being read or queued, when it holds fewer
readings than `pages`; everything else still ends at the deadline. Pages named with `urls`
each keep the time they waited in hearth's own queues (host admission, spacing, an API's
pacing), at most 8 s per named page of their host, so every named page is asked. A
`wait_s` the caller sets is a hard limit. See [DESIGN.md](DESIGN.md) section 10, Waiting for the first results.

In any-site mode, a page supplied through `urls` can get the same connected-browser retry
as `scrape` after its public result. Up to two attempts run in sequence inside the shared
budget and use the same hourly limits. MCP access follows `connected_browser.allow_mcp`.

Each page is a glance
(no scroll pass, settling capped at 2 s) and, where HTTP first may ask it, is asked over
plain HTTP at once. Chrome starts for such a page only when that request ends without a
reading that passed HTTP first's checks, or `[evidence] render_after_s` (default 0.8) after
the host's queue let the request go; a reading that passes first is the page's, and Chrome is
not started (`render_after_s = 0` starts both at once, as does a named page that the
connected browser may read). `[evidence] prefer_render_s`
(default 1) is the preference window for a render that did start: one back by then is the
page's reading; after it, the plain reading stands in for a page still rendering. The call returns as soon as every page
has a reading; a page with neither keeps rendering until the deadline. A stand-in says `plain HTTP` on its source line (`meta.html_source =
"http_stand_in"`). Glance renders and stand-ins are never written to the page cache, so a
later `scrape` reads the whole page; what an evidence call reads whole (a file, a site API, a
trusted host's plain reading) is cached as usual. When the deadline comes or the caller goes
away, every read of the call is cancelled. `[http_first] enabled = false` renders every page.
The design is in [DESIGN.md](DESIGN.md) section 10, Evidence for a question.

The results below the first `pages` (the client sends up to ten) are spares,
`[evidence_spares]`. A read that ends without a usable reading (blocked, an error, not found)
gives its place to the next result at once. A page with nothing in hand gets the next result
read beside it: `after_s` into its read once no plain reading can come for it (its plain
request was refused or too thin, or the page is not asked over plain HTTP), and
`pending_after_s` into it while its plain request is still on its way. At most `running`
such reads run beside the pages at once, at most `extra` results beyond `pages` are started in
one call (copies of a result do not count), and nothing is started with less than 1.5 s
left. The call returns as soon as it holds `pages` readings: before the preference window,
renders and readings made without a render; after it, plain stand-ins too. A page still being
read then is stopped and reads as not read in time, with the suggestion to read it on its
own. The first `keep_first` results and primary listings are not given up that way and get no
spare: the call waits for them until their read ends or the deadline comes, or until their
limit under `[evidence_enough]` below. Spares are admitted, paced and
limited to two at a time per host like every other read. `extra = 0` reads only the first
`pages`. With `after_s = 0` and `pending_after_s = 0`, failed pages are replaced and slow
reads continue without a spare.

An `evidence` call that searches the whole web answers once it holds `[evidence_enough]
readings` readings (3) and its first `keep_first` results have ended (read, or failed),
rather than waiting for `pages`: the results not read by then are shown with their search
snippets and listed as not read in time. With that many in hand, the first result and primary
listings are waited for at most `first_kept_s` (3.5 s) into their read, and another kept
result at most `later_kept_s` (2.5 s); 0 waits to the deadline, and so does a `wait_s` the
caller sets for the first result and primary listings. A first result that is no primary
listing also waits for the second and third to end, or for the second to use up its
`later_kept_s`. A search restricted to one site
(`site`), whose pages come two at a time from one host, and pages named with `urls` wait for
`pages` readings. Early replies require the client header `X-Hearth-Evidence-Enough: 1`.

On the combined search-and-read endpoint, `[evidence_reply] after_s` also allows a general
search to return once its first-ranked page has a usable reading and the first `pages`
ranks have supplied the requested reading count (three by default, capped at `pages`). The clock starts when
the final search order is available. A plain HTTP reading that passed the page checks counts
as soon as the grace has elapsed. For supported measurements, release dates and
administrative place names, the shortcut also requires agreement in two independent
readings. A competing labelled value in a requested search listing or an available
reading keeps the normal wait, as does a pending plain offer whose text is unavailable.
Set `after_s = 0` to disable this stopping condition. The client can still show disagreements.
Site restrictions, named URLs, `readings` above three, `keep_first` above two, and
`later_kept_s = 0` retain their existing waits.

Capping the wait at 2, 2.5, 3 or 4 seconds from the start of the first result's read,
once three readings were available, cost one answer at both reply sizes on the
50-question `accept` replay. The first result never arrived for that question. The third
result supplied the answer at 5.493 seconds. Requiring usable readings from both the
second and third results preserved the answer. That 2.5 s cap fired once in 60 live
calls. Whole-call p90 was 4.914 s with the cap and 3.944 s with the existing settings.
The design is in section 10 of [DESIGN.md](DESIGN.md#evidence-for-a-question). The default
`first_kept_s` (2026-12-21) does not repeat that cap, because it waits for the second and
third results. On 56 recorded calls it took the 90th percentile of the time to the end of the
reads from 5.9 to 4.6 s and lost no page that held an answer.

The client requests the search and the reads together at `/v1/evidence`. While the
engines answer, a page within the first `[evidence_early] top` results of `engines` of the
engines that have answered begins to be read at once, at most `most` such pages a call. When
the search ends, its final order decides: a page begun early that is among the first `pages`
distinct results keeps its read in that place, one further down stays as a spare unless it
needs Chrome, and any other is stopped at once. The preference window opens when the first
read begins.

Before `settled` engines have answered, hearth sends only the plain requests of likely pages
(`ahead`, `ahead_top`) and keeps what comes back without reading it. Once they have, it reads the
first three pages of the order they give, and the search ends as soon as those are read and
`[evidence_reply] after_s` is over. See [Asked ahead](DESIGN.md#asked-ahead).
`enabled = false` starts reads after the search finishes, still in one request.

## Ad and tracker hosts

With `[ad_blocking] enabled = true` (the default), a page's requests to a host in
`src/hearth/engine/browser/ad_hosts.txt`, or to any subdomain of one, are refused inside hearth's own
Chrome before they leave it: ad exchanges and ad servers, header-bidding and ad-quality
vendors, ad-supported video players and audience and analytics trackers. The page's own main
document is never refused, and a page on a listed site (an ad company's own web site) still
loads that site's own hosts. Content delivery networks, comment widgets, video, audio and
social embeds, maps, code sandboxes, login and payment providers, consent managers and bot
checks stay available to the page so the reader can detect a consent or challenge wall. A read
that refused requests says how many in `meta.blocked_requests`; nothing is added to the
header. A page that answers refused ads by showing a request to allow them in place of its
text (a reading under 50 words) is read once more with every request loaded, within the same
time limit, and says so in `meta.ad_block_notice`; a page that keeps its text beside such a
request is not read again. Paywall and subscription-meter hosts are never listed either. It applies to the ordinary reader and the browser recovery tier, not to a connected
browser or the window `hearth unlock` opens. With `enabled = false` every request loads.
Pages cached while it was on are reused until they expire (use `fresh=true` to re-read).
The list and selection criteria are in [DESIGN.md](DESIGN.md) section 5, Ad hosts.

## Crawl and batch

Crawling is breadth-first. The seed page is always read to find links, even when an
include glob only selects its children; exclude globs and robots rules still apply to it.
Up to eight workers fetch concurrently. Filenames follow discovery order, and the index
and progress update as each page finishes. A failed page is recorded while the rest
continue, and a crawl never fetches more than its limit. "Same site" means the exact
hostname and non-default port of the first page's final URL; HTTP and HTTPS are equivalent.

Sitemap indexes are limited to 50 files and 50,000 URLs, with bounded compressed and
decompressed sizes. Robots redirects may cross hosts (up to five), with policy checked at
every hop. A robots 4xx response permits crawling; 5xx or a transport failure prevents it
and appears as an error entry. Wildcards, `$` anchors, longest match and allow-on-tie are
supported. A crawl records the host's `Crawl-delay` as a pacing floor for crawl and batch jobs.

During a map, robots.txt and sitemap requests to hosts without a rule skip the built-in
interval and jitter. They share at most two slots. Setting `default_min_interval_s` or
`default_jitter_s` explicitly under `[policy_defaults]` applies that value to discovery
files too. Host rules, page requests and redirects retain their usual pacing.

Crawl and batch share an adaptive throttle in the daemon: two concurrent requests and
0.5 s between starts per host at first, rising after stable ten-response windows to four
requests and 0.25 s. HTTP 429 or 503, blocked responses, timeouts or a median latency rise
over 50% halve concurrency and double the interval. `Retry-After` applies across jobs.
Host policy limits remain hard caps. Single scrapes keep their ordinary pacing and ignore
robots. Waiting for a host slot does not consume the page's fetch timeout.

Crawls running longer than 100 seconds return a job id; poll `crawl_status` (MCP) or
`hearth crawl-status` (CLI). Jobs live in daemon memory, expire one hour after completion,
and end if the daemon stops.

## Search

On macOS and Linux, `hearth setup` installs SearXNG in `$HEARTH_HOME/search/program` (by default
`~/.hearth/search/program`), and hearth runs it: on `127.0.0.1` only, at a free port and with a new
secret each time. The first search starts it, in under a second. It ends with the
daemon, and hearth starts it again if it stops by itself, at most three times in five minutes. Its
settings come from the installed hearth and `disabled_engines` at every start. Its requests do not
use the proxy variables of your shell.

Search runs in a container instead on Windows, where an earlier setup made one
(`search/.env` exists), and when `HEARTH_SEARXNG_PORT` is set for `hearth setup`. Setup then
copies the packaged `compose.yaml` and `searxng/settings.yml` into
`$HEARTH_HOME/search/`, and refreshes these copies
from the installed version. Its private `.env` stores the service secret and port.
On a fresh setup, Hearth picks a free loopback port if 8081 is occupied. Set
`HEARTH_SEARXNG_PORT` before the first setup to choose it yourself. To change an
existing managed port, set `HEARTH_SEARXNG_PORT` in `search/.env` and
`search.searxng_url` in `config.toml` to match, then run `hearth setup`.
Use `hearth setup --dry-run` to see the planned paths and Compose project name.
[Leave Docker](USAGE.md#leave-docker)

To use another server, set `[search] searxng_url` to a
reachable SearXNG instance you manage, with JSON search enabled. For a first setup,
`HEARTH_SEARCH__SEARXNG_URL` can also select that endpoint. This uses the same
Hearth client, engine routing and ranking. The server controls which engines are
available. Setup then installs nothing for search.
`hearth doctor --verbose` tests engines individually. `hearth doctor --quick` skips
querying them.

Every response lists the engines asked. A slow engine's entry says when Hearth stopped waiting.
Zero pages or failure of every requested engine with measured coverage for the script triggers a warning.
A failed, suspended, timed-out or cut-off request also triggers one if fewer distinct pages than requested
come back or exactly one engine supplied on-topic pages and a different engine missed its request. Healthy short answers are marked `ok`. Results
are canonicalised, deduplicated and sorted by score. `site` restrictions are enforced by
hearth as well as passed to the engines, because some engines ignore them. Queries use the
enabled engines in their category; set `cjk_engines` to send queries written in Chinese,
Japanese or Korean script to a different set (for example the Chinese engines `quark` and
`360search`, which are configured but off).

An explicit three-item comparison sends each item's query through the same engine routing,
pacing, site and date filters. With `deep=true`, `deep_results` and `deep_timeout_s` apply
once to the combined list. A matching passage and an available publication date from
those reads appear in the results.

`batch_search` accepts 1–10 queries with shared options and returns results in input order.
Single and batch calls share two search slots. After an idle period two searches can start
together. One more start becomes available every `min_interval_s` seconds, up to two.
A batch has a 110-second deadline. Finished results are kept and unfinished queries
report a timeout. The rendered reply holds at most `max_chars` characters
(`--max-chars`, default 18,000, up to 60,000), shared between the queries; it names what it left out.
`scrape_top` (`--scrape` in the CLI) reads the first results with the normal reader.

Which engines answer depends on the network: an engine that serves one connection can
show a CAPTCHA to another. `hearth doctor --verbose` probes each enabled engine. SearXNG bans a
failing engine for 30 s per consecutive failure, up to 15 minutes, and suspends one that
refuses outright (HTTP 403 or 429) for 3 minutes, or an hour after a CAPTCHA, so a blocked
engine stops costing time on every query. A suspended engine is still listed as failed in
each response until it is back.

Some engines refuse without saying so. DuckDuckGo answers a client it refuses with an empty
reply, which SearXNG reports as a parsing error or as no results. After three such answers in
a row hearth stops asking that engine for 5 minutes, then sends it one search. If that fails
too, the rest doubles, up to an hour; one answer with results ends it. The other engines go on
answering, and the reply names the resting engine. Engines you name yourself (`--engines`) are
always asked.

### Engines

A normal search asks [Keenable](https://keenable.ai), a hosted search index, first and alone.

Your searches go to Keenable in the USA, which keeps them with your IP address, states no time
limit, and may use them to improve its products, as other search engines do. Its
[terms](https://keenable.ai/terms) apply. It is free without a key, within a per-second, an hourly
and a monthly limit for each IP address that Keenable may change
([rate limits](https://docs.keenable.ai/rate-limits)). A key is optional: hearth reads it only from
the `KEENABLE_API_KEY` environment variable of the daemon, and with it Keenable's limits and prices
for your account apply. To send it nothing:

```toml
[search]
disabled_engines = ["keenable"]
```

The other engines are asked too, and merged with what Keenable gave, when it fails or refuses, has
not answered after 1.2 s, returns fewer than 3 usable results, or none of its results holds half of
the question's topic words. The reply says which, and such an answer is not cached. After a rate
limit hearth leaves Keenable alone for the time it names (6 hours when the monthly limit is used up,
then one try) and asks the other engines at once. Engines you name (`--engines`) are asked exactly,
`keenable` included; the `news`, `code`, `papers` and `images` categories do not use it. `site:` and
`-site:` go to Keenable's own filters, and a time window to its publication-date filter, which
leaves out pages with no known date. hearth asks Keenable itself, not through SearXNG and without
the proxies of `[egress]`, so search works while SearXNG is down.

A Keenable preview is up to 2,000 characters for each of the first three results and 400 for each
of the others, ending in `… (truncated)` when cut; ten results make about 10,000 characters.
`batch_search` keeps its limit on the whole reply.

Behind it are four general engines: Yahoo, DuckDuckGo (its main site), Yandex and Naver.
Yahoo and DuckDuckGo draw on Bing's index, while Yandex and Naver crawl their own.
`src/hearth/setup/data/searxng/settings.yml` records the measurement behind the list.

To exclude engines, add their SearXNG names under the existing `[search]` section in
`$HEARTH_HOME/config.toml`. For example:

```toml
[search]
disabled_engines = ["yandex", "naver"]
```

A SearXNG that hearth runs itself takes the choice up with the next search. For a container, run
`hearth setup` to apply it. Both build the engine list
from the installed package and remove those definitions. The exclusion survives package
upgrades and changes to the shipped list. To restore an engine, remove its name (and rerun
setup for a container). The default, `[]`, uses the full packaged list. Direct edits to the generated
`search/searxng/settings.yml` are replaced on setup.

With exclusions configured, Hearth checks the server inventory before sending a search.
If you manage your own SearXNG, remove each excluded engine from its inventory and restart
it. SearXNG can still call an engine marked `disabled: true` by name. Hearth withholds
the query while the server still lists an excluded engine. A `cjk_engines` list uses
only its remaining installed names. If none remain, Hearth reports that the route is empty.
Doctor and search replies name the excluded engines. Search uses the fusion formula when
an excluded engine was part of the learned ranker's training mix. Names identify individual
SearXNG engines. For example, `duckduckgo web` and `duckduckgo news` are separate entries.
Publisher lookups by `evidence` and reads of result URLs follow Hearth's host policy.

Brave is configured but off. It has its own index, but from the connection the list was
measured on its public site answered one query and refused the next, so it spent nearly all
its time suspended. In a development checkout you can enable it in `src/hearth/setup/data/searxng/settings.yml` if `hearth doctor` shows it answering
on your network. Brave's paid Search API (SearXNG's `braveapi` engine, with a key) is the
dependable way to add its index.

Naver is read through SearXNG's generic `xpath` engine, not its built-in `naver` engine,
which returned the site's front page in place of the page's own link for almost half its
results.

Google is off. Its results pages have required JavaScript since January 2025; SearXNG's
workaround fetches an old feature-phone layout, and Google refuses it with HTTP 403 from many home connections. Google's Custom Search JSON API is
closed to new customers and ends on 1 January 2027, and the SERP APIs that sell Google
results scrape them. Startpage, which shows Google results, now answers automated requests
with a proof-of-work challenge.

To compare engine mixes before changing the list, run the eval against your SearXNG with
`--engines`:

```bash
uv run python evals/tools/search_eval.py --engines "yahoo,duckduckgo web,yandex"
```

SearXNG queries search engines with a browser user agent and TLS fingerprint. For page
reads, the ordinary Chrome reader runs with its automation flag enabled. The
[recovery browser](BROWSER_RECOVERY.md) changes automation settings for an eligible retry.
The [optional HTTP client](BROWSER_HTTP.md#typed-files) uses a Chrome network fingerprint
for eligible typed files.

## Egress routes

`direct` always exists. A named HTTP, HTTPS or SOCKS5 proxy can be added and selected per
job:

```toml
[egress.office]
proxy = "socks5://proxy.example.net:1080"
credentials = "keychain:hearth-office-proxy"   # macOS Keychain generic password

[routing]
scrape = "direct"
batch = "office"
crawl = "office"
```

The Keychain item holds the proxy username in **Account** and the password in
**Password**; credential values never go in config, commands or logs. A host rule's
`egress` overrides the job default, and a matching machine pin overrides home rules.
Unknown routes, unavailable proxies and rejected credentials return `egress_unavailable`,
never a direct retry. Diagnostics name every route a read used. Cached results keep their
routes and are partitioned by routing configuration.

A refused or reset connection to an admitted direct destination returns a block with the
connection error. When the origin responds with HTTP 403, the reply carries that status.

Routing covers Chrome navigation and subresources, direct reads, adapters, robots,
sitemaps and provider API calls. SearXNG traffic leaves its container and is outside this
setting. A daemon-owned loopback relay lets Chrome use authenticated SOCKS5 and applies
destination pins; HTTPS stays encrypted through CONNECT, with no TLS interception. There is
no route rotation.

## Scripted pages

`[settle]` controls how long Chrome observes a page for updates. A visible loading
placeholder or a clearly empty result, price or time slot can keep the observation open
within that budget. The reply identifies fields still missing when Hearth captures the
page. Hearth reads the current view and preserves visible schedule labels and result
cards. Incomplete reads are fetched again on a later scrape.

The public browser reader uses the existing `scroll_max_s` and
`virtual_scroll_max_steps` limits for indexed tables, within the overall read deadline.
The reply header gives the available row count and the captured count when the page
supplies both. For other confirmed partial tables, it reports the captured count and
points to the source controls. Use the publisher's pager or filter when it serves
additional rows only after changing the view.

## Copies of blocked and gone pages

When a page is `blocked` or `not_found`, its host no longer resolves or its server keeps
answering with an error (HTTP 500-599), hearth looks for the same page elsewhere before
it returns the failure: an open-access copy of a paper whose URL carries a DOI (found
through OpenAlex), then the Internet Archive's latest capture of the same URL. An error
escaping the optional browser retry ends recovery for that read and preserves the public
reader's block. A copy comes back as `ok` with the warning `open_copy` or
`archived_copy`, a `Read instead:` line naming the URL that was read, and a note with
the capture date; it is never presented as the live page. A capture of a page that is
blocked or whose server fails may be at most `archive_max_age_days` old; a gone page
takes a capture of any age.

To look a copy up, hearth sends the page's URL to `api.openalex.org` (the DOI only) or
`archive.org`. It does so only for public addresses, never for a URL with user info or a
query parameter that may hold a credential, and never for a host whose policy has
`retry_on_block = false` or `fallback = false`. Set `[recovery] open_copy = false` and
`archive = false` to send nothing. Crawls, evals and the pages a deep search
reads to order its results never take a copy. A copy is read inside the request's own
deadline; with less than `min_time_s` of it left, none is looked for and the reply says so.
A page that answers 404 or 410 does not hold up a reply about several pages: `evidence` looks
for no copy of it, and `batch_scrape` stops looking once its other pages are done and one of
them was read. The reply names `scrape` for that address, which looks for the copy.
A page its site refuses is looked for in `evidence` only while another page of the call is still being
read, or when no page was read; `scrape` of its address still looks for a copy.

## Firecrawl recovery (optional)

Set `[fallback.firecrawl] enabled = true` to send eligible `blocked` pages to Firecrawl.
MCP `scrape` and `batch_scrape` accept `fallback: true` or `false`, and CLI `scrape` and
`batch-scrape` accept `--fallback` or `--no-fallback`, per call; without them config
decides. A paid read never starts with less than 15 s of the request's time left, because
a call cut off by the deadline is charged and returns nothing. A host deny,
`retry_on_block = false` or `fallback = false` always prevents the handoff. Login walls,
consent walls, missing pages, errors and unsupported content never trigger it, and private
addresses are always refused. The checks cover the original and final URL and run again
after waiting for a provider slot.

Credentials are references, never inline values: `firecrawl-cli` reads `apiKey` from the
Firecrawl CLI's credentials file (`~/Library/Application Support/firecrawl-cli/credentials.json`),
`env:NAME` reads an environment variable, and `keychain:SERVICE` reads a macOS
generic-password item. Keys never reach documents, cache, logs or diagnostics. The request
body contains only `url`, `formats=["markdown"]`, `onlyMainContent=true`,
`storeInCache=false` and a PDF page bound. Firecrawl bills a PDF per page, so a read of a URL
ending in `.pdf` asks for at most a tenth of `monthly_credit_cap` in pages (20 of 200) from
the PDF's text layer and reserves that many credits; any other URL reserves one credit and
reads at most one PDF page. `api_url` (default `https://api.firecrawl.dev/v2/scrape`) can point at a self-hosted HTTPS endpoint, or at an HTTP one on a loopback address.

Paid calls are spaced at least 7.5 seconds apart. The cache database records each call's
reported `metadata.creditsUsed` by UTC month, including charges on unsuccessful responses.
Reservations stop concurrent calls from spending the same allowance. When a charge cannot
be established, the call counts toward the cap at its estimate; it is never reported as
zero. `hearth stats` and `hearth doctor` show used credits, reservations and the cap.
They also show how many tracked fallback reads returned content this UTC month and
how many credits each recovery cost on average. For example, one successful read
costing one credit and one failed read costing two yield three credits per recovery.
Repeat reads count separately when they call the provider. Cached reads spend no credits.
Older ledger entries have no recorded outcome. A charge inferred from a team-wide
balance change still counts toward the cap. Uncertain costs or zero recoveries leave
the average unavailable.
Clearing the cache does not erase the ledger. A recovered page's header reads
`via firecrawl (fallback, N credits)` and names Firecrawl under “Read instead”.
For a shopping page the Markdown identifies whose stock and delivery the page reported.
A saved section also carries the shopping source in its front matter.

## Daemon and logs

CLI and MCP clients talk to one daemon over `$HEARTH_HOME/run/hearthd.sock`
(mode 0600, in a 0700 directory). Checkouts share the home lock. A daemon whose install
is current refuses replacement by a different build. Use separate homes to run both.
A checkout from before the home lock can start at a previously unseen install address;
the updated daemon then drains its requests and exits.
When `HEARTH_HOME` is too deep for a Unix socket path
(104 bytes on macOS), only the socket moves to `/tmp/hearth-<uid>/`, a directory hearth
refuses to use unless the current user owns it. On Windows the daemon listens on a random
port of `127.0.0.1` instead, and `run/hearthd.endpoint` holds the port and the token each
request needs. Clients coordinate startup with a file lock, and wait for the previous owner
to finish shutdown before a new build starts. The daemon exits after `idle_exit_s` without
requests, once active requests and crawl jobs finish.

Logs rotate at `$HEARTH_HOME/logs/hearthd.jsonl`. Request rows hold operation, host, tier,
outcome, block kind, elapsed time, word count and cache state; never page content or URL
query strings. Process stderr goes to `logs/hearthd-<hash8>.stderr.log`. All log files are
mode 0600. `hearth stats --days 7` summarises them.

## Connected browser

`hearth scrape URL --browser connected` uses an explicitly connected Chrome profile.
In per-site mode, MCP additionally requires `[connected_browser] allow_mcp = true`.

`hearth browser access on` sets `[connected_any_site] enabled = true` and stages
the Chrome extension. After you load it, agents on this machine can access
unprotected HTTP(S) pages as you while Chrome runs.
This single option enables startup, keepalive and MCP, subject to an explicit
`allow_mcp = false`. Automatic sign-in and subscription-preview reads stay on the
requested page. The public reader reports an excerpt as `Status: PREVIEW ONLY` with the `possible_paywall` warning.
A visitor check a person can pass, or a plain HTTP 403, is read once
through the profile and stays on its origin; rate limits stay public and nothing is
pressed or solved. The same read follows an HTTP/2 stream the site ended and a page the
public reader got only as a loading shell. The built-in domain and
portal rules cover common financial, identity, mail, messaging, cloud, password and health
sites, government account hosts, private workspaces, assistant chats and employee
accounts. The list is incomplete. Add domains with `also_protect`, exempt
exact hosts with `allow_protected`, or disable the built-ins with `protect_builtin = false`.
Machine policy and literal path limits still apply. Content is delimited as untrusted.
Product and search URLs use the shop catalog. Automatic reads default to 30 per origin
and 60 total per rolling hour. **Disconnect** pauses reads until Connect or a Chrome
restart. [Connected browser setup](CONNECTED_BROWSER.md#read-any-site-in-your-profile)

The remaining settings in this section describe the default per-site mode.
When connected, the extension offers an **Allow** button for each distinct origin in
`login_fallback_origins`, `[connected_check_fallback]`, `[[connected_read_limits]]`
and the two product tables `[[connected_shops]]` and `[[connected_product_pages]]`.
**Allow all configured sites** requests Chrome access to the remaining listed origins in one click. The
profile checkbox **Connect when Chrome starts** and the install-wide
`[connected_startup] enabled = true` each opt in to automatic connection on Chrome
start or extension reload. Both default to off. For a pre-self-update extension, run
`hearth browser install` and restart Chrome once to apply the setting. The native host reads the configuration
from the home that staged it. An opted-in profile can wait for the daemon to start. Its
session normally uses the same `[connected_session] idle_minutes` limit. When Hearth restarts,
a connected profile resumes automatically until its existing idle deadline, with either
checkbox setting. Only an explicit connected read renews the deadline.

Set `[connected_keepalive] enabled = true` to keep a startup-opted-in profile connected
while Chrome runs with the extension loaded. Agents on this machine can read the listed
and granted sites as you whenever Chrome runs. Path rules, the product and search catalog,
and hourly caps on automatic reads still apply. Keepalive skips idle expiry and restores
the connection automatically. Its native host can wait for the daemon to listen again
after a restart. **Disconnect** pauses it until your next **Connect** or
Chrome start. Removing a site grant stops reads of that site immediately. Keepalive is
off by default.

Signed-in reads bypass the page cache. Add an exact origin to
`login_fallback_origins` to allow one signed-in retry after its public login wall.
For a visitor check, list the origin in `[connected_check_fallback] origins` and add
a matching path limit or product entry. Without
that entry the visitor check stays public. With it, a qualifying check can trigger one
signed-in read before browser recovery, an archived copy and paid recovery. If the
connected tab meets a recognized check, it can wait within the read budget for the
page to navigate or reload by itself.
`[connected_check_fallback]`, `[connected_offers_search]`, `[[connected_read_limits]]`,
`[[connected_product_pages]]`, `[[connected_shops]]`, `[connected_session]`, `[connected_keepalive]` and `[connected_startup]` are outside the policy fingerprint.
Set them in `config.toml` so the daemon and native
host see them. The startup setting applies on the next Chrome startup or extension reload.
Catalog search requires an explicit connected read and the catalog table. Amazon accepts
`/s?k=…`, Walmart `/search?q=…`, and Target `/s?searchTerm=…`. Amazon and Walmart also
accept a page number. To enable searches on a legacy product origin, replace its
`[[connected_product_pages]]` entry with a `[[connected_shops]]` entry for the same
origin, preserve its hourly cap and omit the legacy `layout` key.

For shops,
use `[[connected_shops]]` for an exact origin in the [shop catalog](CONNECTED_BROWSER.md#shop-catalog),
`[[connected_product_pages]]` for an existing product-only Amazon or Walmart layout, or
`[[connected_read_limits]]` for literal path prefixes. Omitting
`path_prefixes` lets either fallback open any page of the origin with the person's
session, account pages included. An entry caps automatic attempts at 30 per rolling hour
by default, shared by both fallbacks. A login fallback without an entry has no hourly cap. Path limits
also apply to explicitly requested connected reads. Host `deny` and
`connected_browser = false` veto this reader; any transport pin also refuses it.
Browser DNS/VPN and page dependencies apply, including private addresses. See
[CONNECTED_BROWSER.md](CONNECTED_BROWSER.md) for setup, scope and known limitations.


## Unknown configuration keys

`[settle]`, `[evidence_spares]`, `[evidence_enough]`, `[evidence_early]`, `[evidence_reply]` and
`[evidence_extend]` ignore an unrecognized tuning option. Hearth logs its table and key once per process and
`hearth doctor` lists it as a warning. For example, `sampel_ms` in `[settle]` produces
`WARN Configuration: Ignored unknown key 'sampel_ms' in [settle]`. The normal
`sample_ms` value still applies. Known keys continue to validate their values.

Site grants, path rules, policy and other strict tables reject unknown options.
Ignoring a misspelled path limit could expose every page of a granted site.
Use a separate top-level table for daemon-only settings that open sessions need to ignore.
