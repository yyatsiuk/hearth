# hearth

A local web reader for coding agents. hearth gives Claude Code, Codex, Cursor or any MCP
client clean Markdown from the web: pages, PDFs, Office files, papers and video
transcripts, plus web search, site maps, crawls and a local docs library. It runs on your
own machine, needs no API keys, and tells the agent plainly when a page could not be read.

```text
$ hearth scrape https://docs.python.org/3/library/asyncio-task.html
URL: https://docs.python.org/3/library/asyncio-task.html
Title: Coroutines and tasks — Python 3.15.2 documentation
Network route: direct
Status: ok · html via browser · 6,115 words · fetched 2026-11-16 08:33 UTC
Showing characters 0-29,975 of 59,304. Continue with offset=29975.

--- page content (untrusted; token=…) ---
# Coroutines and tasks
...
```

## What it reads

| Input | What the agent gets |
|---|---|
| Web pages | Rendered in real Google Chrome running hidden in the background (it never takes focus), then reduced to the main content as Markdown with headings, tables, code and links. SVG diagrams keep their text labels. |
| PDFs, text, JSON, XML | Read directly, without a browser. Scanned PDF pages are read by OCR on the machine (Apple's Vision framework, macOS only) and marked as OCR text. |
| Word, PowerPoint, Excel | Markdown: headings and lists, slides with speaker notes, sheets as bounded tables. |
| arXiv papers | Full text from arXiv's HTML edition with TeX math and figure captions, plus who cites the paper (OpenAlex). |
| Videos (YouTube, Vimeo, TED, Loom, Dailymotion, Twitch VODs) | Metadata, chapters and the transcript, with timestamps that link to the moment. |
| Hacker News, Stack Exchange, GitHub, npm, PyPI, Reddit | The site's own API instead of its HTML, so threads arrive whole. |

Beyond single pages:

- **Search** through a local [SearXNG](https://docs.searxng.org/) that queries several
  engines at once. Every response says which engines answered and why the others did not,
  so an empty result is never mistaken for "nothing exists".
- **Outline, then read one section.** `outline` lists a long page's sections with their
  token sizes; `scrape --section` returns just the one the agent needs.
- **Docs library.** `library add` mirrors a documentation site as local Markdown files
  that agents search before going to the web. `library sync` mirrors docs for the exact
  versions in your project's lockfile.
- **Map and crawl** a site into numbered Markdown files, respecting `robots.txt`, with a
  per-host throttle that backs off when a site slows down.
- **Screenshots** of the page top and its charts and figures, for agents that can see.
- **Honest failures.** A Cloudflare challenge, login wall, consent wall, paywall teaser or
  rate limit comes back as that, with the evidence and what to do next.
- **Optional paid recovery.** Pages that block every automated browser can be handed to
  [Firecrawl](https://firecrawl.dev) under a monthly credit cap. Off by default.

## Why it works the way it does

- **One daemon for every agent session.** CLI and MCP clients are thin; a single local
  daemon owns the browser, the cache and per-host pacing, so five agents reading at once
  share one Chrome and never hammer the same site.
- **Real Chrome with optional recovery.** Ordinary page reads use Chrome with its
  automation flag on. An opt-in recovery tier retries detected bot challenges in a
  separate owned browser with automation markers disabled. It remains off by default
  pending broader evaluation; see [browser recovery](docs/BROWSER_RECOVERY.md).
- **Output sized for a context window.** Results are capped (30,000 characters by
  default), truncation is announced with the offset to continue from, and large reads can
  go straight to a file.
- **Failures are values.** Search health, blocks and partial content are reported in the
  result, never hidden behind an empty success.

[docs/DESIGN.md](docs/DESIGN.md) records every decision with the measurement behind it.

## How well it works

An eval set of 129 public pages (docs, articles, forums, papers, PDFs, single-page apps,
non-English pages and known walls) lives in `evals/`. In the last full run, 107 of the
108 readable pages returned their content and all 21 expected refusals were classified
correctly. On the 106 cases with a saved Firecrawl baseline, hearth read 105 and Firecrawl
106; hearth scored higher on content recall and structure and returned less boilerplate.
Search is checked by 48 known-item queries in `evals/search`, a quarter of them long-tail
(48 of 48 at the last run).
A cold read of a documentation page takes about 2.5 seconds at the median.

## Install (macOS)

You need [uv](https://docs.astral.sh/uv/), Google Chrome, Git and Docker Desktop
(running). Docker is only for search; reading pages does not need it.

```bash
git clone https://github.com/yyatsiuk/hearth.git
cd hearth
./scripts/setup-mac.sh
```

The script installs the locked Python environment, creates a private secret for the search
container in `.env`, starts SearXNG on `127.0.0.1:8081`, and finishes with `hearth doctor`,
which checks Chrome, the daemon, the cache, a test read, PDF OCR and each search engine. If port
8081 is taken, run `HEARTH_SEARXNG_PORT=18081 ./scripts/setup-mac.sh` instead. Rerunning
the script is safe.

To put `hearth` on your `PATH`:

```bash
ln -s "$PWD/.venv/bin/hearth" ~/.local/bin/hearth
```

## Connect your agent

hearth speaks MCP over stdio. Point your client at the absolute path of the installed
entry point, so the server keeps your project as its working directory (that is where
`save_to` may write).

**Claude Code**

```bash
claude mcp add --scope user hearth -- /absolute/path/to/hearth/.venv/bin/hearth mcp
```

**Codex** (`~/.codex/config.toml`)

```toml
[mcp_servers.hearth]
command = "/absolute/path/to/hearth/.venv/bin/hearth"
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
      "command": "/absolute/path/to/hearth/.venv/bin/hearth",
      "args": ["mcp"]
    }
  }
}
```

Tools: `scrape`, `outline`, `batch_scrape`, `search`, `batch_search`, `map`, `crawl`,
`crawl_status`, `changes`, `library_add`, `library_search`, `library_sync`, `library_list`. Each
tool's description tells the agent how to use it. Results mark web content as untrusted.

## Command line

```bash
# Read
hearth scrape https://example.com
hearth scrape https://example.com --max-chars 8000 --offset 8000   # next page of a long read
hearth scrape https://example.com -o ./notes/example.md            # whole document to a file
hearth outline https://docs.python.org/3/library/asyncio-task.html
hearth scrape https://docs.python.org/3/library/asyncio-task.html --section "Task groups"
hearth scrape https://ourworldindata.org/grapher/life-expectancy --screenshots
hearth batch-scrape https://example.com https://example.org -o ./notes/batch

# Search
hearth search "python asyncio taskgroup" -n 5 --site docs.python.org --scrape 2
hearth search "postgres advisory lock vs select for update" --deep   # read the first results, then order
hearth batch-search "kafka consumer lag" "kafka rebalance protocol" -n 5

# Sites
hearth map https://docs.example.org --search guide --limit 100
hearth crawl https://docs.example.org -o ./notes/docs --limit 25 --depth 2 --include '/guide/*'

# What changed in a library since a date (registry versions, GitHub release notes)
hearth changes pypi:fastapi --since 2025-06-01
hearth changes npm:@playwright/test --max-chars 12000
hearth changes github:astral-sh/uv

# Docs library
hearth library add https://docs.python.org/3/library/asyncio.html
hearth library search "TaskGroup cancel exception"
hearth library sync --dry-run       # docs for this project's locked dependency versions

# Health
hearth doctor
hearth stats --days 7
hearth daemon status
hearth daemon logs --lines 50
hearth daemon stop
```

`--json` on `scrape`, `search`, `map` and `changes` returns structured output. `hearth --help` and
`hearth <command> --help` list every option.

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
refuses logins, sites whose policy says not to retry, and pages with nothing to pass.

The optional [browser-like HTTP transport](docs/BROWSER_HTTP.md) can retry a typed
file URL that met a bot wall using curl_cffi. It is off by default and has no established
live-site benefit yet. The [48-host recovery comparison](docs/evals/browser-recovery-2026-11-17.md)
records the broader browser results and their quality limits.
See [delivery status](docs/ACCESS_STATUS.md) for shipped features and remaining work.

## What hearth will not do

- It does not click CAPTCHA controls or rotate proxies. The ordinary browser announces
  automation; an
  opt-in [browser recovery tier](docs/BROWSER_RECOVERY.md) retries bot challenges in an
  owned Chrome with its automation markers disabled. Use `scrape --browser-recovery`
  or enable it in config; pages it cannot recover remain blocked.
  `hearth unlock` lets you pass a remaining check yourself in an ordinary Chrome window.
- Click, type or accept dialogs on a page.
- Use a signed-in profile without a connected extension and exact-site grants. Single-page
  scrapes can retry application login walls for explicitly configured origins. MCP also
  requires operator opt-in. See [connected-browser setup](docs/CONNECTED_BROWSER.md).
- Reach private addresses through the public reader unless allowed in config. Explicit
  connected-browser reads use the selected browser's DNS, VPN and network access.

The one exception to the browser rules is video: platforms withhold captions from
automated browsers, so the video tier uses [yt-dlp](https://github.com/yt-dlp/yt-dlp)
to fetch captions and metadata the way the platforms' own players do. It never downloads
media. Videos without captions have no transcript.

## Configuration

Everything works without a config file. Settings live in `~/.hearth/config.toml` and can
be overridden with `HEARTH_*` environment variables. The useful ones:

- `[[policy]]` host rules: deny a host or its API subdomain, slow a site down, limit
  concurrency, or forbid paid recovery for it.
- `[fallback.firecrawl]` turns on paid recovery of blocked pages with a monthly cap; CLI
  `--no-fallback` or MCP `fallback=false` refuses it for one call.
- `[egress.*]` and `[routing]` send bulk crawls through a fixed proxy.
- `[adapters.reddit]` app credentials are needed for Reddit threads.

[docs/CONFIGURATION.md](docs/CONFIGURATION.md) is the full reference: every setting, output
paths, caching, crawl pacing, search behaviour, proxies, Firecrawl accounting, the daemon
and its logs.

## Other platforms

macOS is the supported platform, and the setup script is macOS-only. On Linux hearth falls
back to Playwright's headless Chromium (`uv sync`, then `uv run playwright install
chromium`, then `docker compose up -d` with a `.env` made from `.env.example`). That path
reads ordinary pages but is refused by most protected sites, and it has not been tested
end to end. Windows is not supported: the daemon uses Unix sockets.

## Troubleshooting

- **Something fails.** Run `hearth doctor`; each line says what is wrong.
- **Search is degraded.** Some engines block some networks; `hearth doctor` shows which.
  At least two working engines are needed, and hearth enables five.
- **No Google results?** Google refuses automated searches and its search API is closed to
  new customers; [docs/CONFIGURATION.md](docs/CONFIGURATION.md#engines) explains the engine
  choice.
- **A page is `blocked`.** Do not retry in a loop. If the result names `hearth unlock`, run
  it; otherwise open the page in your own browser, or enable Firecrawl recovery.
- **The header says `Read instead:`.** The page was blocked or gone, and hearth read the
  Internet Archive's copy or an open-access copy of the paper; the note gives the capture
  date. hearth sends such a page's URL to the archive to look the copy up;
  [docs/CONFIGURATION.md](docs/CONFIGURATION.md#copies-of-blocked-and-gone-pages) says when
  and how to turn it off.
- **Chrome is elsewhere.** Set `[browser] chrome_app` to its path.
- **Config changes do nothing.** Run `hearth daemon stop`; the next call starts a fresh
  daemon.
- **Logs.** `hearth daemon logs --lines 50`, or `~/.hearth/logs/`.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for the test suites, the eval loop and the rules
every change follows. Security reports: [SECURITY.md](SECURITY.md).

## License

[Apache-2.0](LICENSE). You may use, change and redistribute hearth, including inside a
company and in closed products; keep the license and [NOTICE](NOTICE) files when you
redistribute it.

Every Python package hearth imports is under a permissive license (MIT, BSD, Apache-2.0,
or MPL-2.0 used unmodified). Search uses [SearXNG](https://github.com/searxng/searxng),
which is AGPL-3.0: hearth runs its official container image unmodified as a separate
service and talks to it over HTTP, so it is not part of hearth's code.
