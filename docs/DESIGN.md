# hearth — design

A local web reader for coding and research agents. It turns a URL into clean Markdown,
searches the web, and maps or crawls a site, from one small process on the user's own
machine. This document states what is in the design, what is out of it, and why, as the
design is today; a rule that came from a particular case names the case. Measurements are in
[BENCHMARKS.md](BENCHMARKS.md). Code comments cite subsections as `docs/DESIGN.md section N,
Title`, and `tests/unit/test_repo_rules.py` fails when a cited title stops being a heading.

## 1. Why build it

Reading failures in an agent setup with an MCP server in front of SearXNG, Redis and a
browser-based crawler fell into three groups:

- **Most failures were not bot protection.** They were content the tool could not parse
  (PDFs above all, plain text, JSON), pages returned before they had finished rendering,
  and errors that hid their cause. Many PDFs were reported as "blocked by anti-bot".
- **The failures were silent.** Searches that returned nothing were reported as success,
  a forum thread came back with a fraction of its words and no warning, and pages of
  hundreds of thousands of words were pushed into an agent's context whole.
- **Some sites served a wall.** Browser choice affected how often the reader reached the page
  (section 4, decision 3). Heuristic detection can miss a wall ([evaluation](evals/browser-recovery-2026-11-20.md)).

Three rules follow and run through every section below: route by content type, never
report a broken read as a successful one, and keep what an agent reads small and labelled.

## 2. What it is

One engine, three ways in.

```mermaid
flowchart LR
    A[Agent: MCP stdio] --> D
    C[CLI: hearth ...] --> D
    L[Python: Engine] --> E
    D[hearthd<br/>Unix socket daemon] --> E[Engine]
    E --> P[Policy<br/>deny · pace · SSRF guard]
    P --> K[(SQLite cache)]
    P --> R{Router}
    R -->|site has a public API| AD[Adapters]
    R -->|PDF · text · JSON · XML · Office| DI[Direct fetch]
    R -->|HTML| HF[HTTP first]
    HF -->|needs a browser| BR[Browser tier<br/>real Chrome, hidden]
    BR --> S[PageSnapshot<br/>DOM + layout + styles]
    S --> DT[Distill] --> MD[Markdown]
    S --> BL[Block detection]
    D --> SE[Search<br/>SearXNG]
    D --> CR[Map · Crawl · Library]
    classDef blue fill:#1565c0,color:#fff,stroke:#0d47a1
    classDef green fill:#2e7d32,color:#fff,stroke:#1b5e20
    classDef orange fill:#e65100,color:#fff,stroke:#bf360c
    classDef gray fill:#37474f,color:#fff,stroke:#263238
    class A,C,L gray
    class D,E,P,R blue
    class AD,DI,HF,BR,SE,CR green
    class S,DT,MD,BL orange
```

The central abstraction is the **PageSnapshot**: one capture of the rendered page holding
the DOM tree, each node's layout box and a few computed styles. Everything after it is a
pure function of that value: main-content selection, boilerplate removal, Markdown, block
detection, link extraction, metadata. Because it is a value it can be saved to disk, which
is what makes the eval loop fast: capture a page once, then iterate on extraction offline
in seconds.

## 3. Scope

**In**

- `scrape`: URL to Markdown for HTML (rendered, or read over plain HTTP when that gives
  the same text), PDF, Office files, plain text, JSON, XML and video pages (metadata and
  transcript).
- OCR of scanned PDF pages on the machine: with Apple's Vision framework on macOS, with an
  installed Tesseract on Linux.
- `batch_scrape`: several URLs in one call, optionally written to files.
- `search` and `batch_search`: web search through Keenable, with the engines of a local SearXNG behind it, and optional reads
  of the top results; `evidence`: search, read and quote for one question (section 10).
- `map`: a site's URLs from sitemaps, a Sphinx inventory and the start page's links.
- `crawl`: a bounded breadth-first crawl of one site into a directory of Markdown files.
- A local documentation library (`library_*`) and release notes for packages (`changes`).
- Site adapters that use a site's public API or data endpoint (section 6).
- The public distribution includes `offers` for travel, cars, products, jobs and US housing
  listings; the core runs without them (section 8, The offer kinds are optional).
- Per-host policy: deny rules, pacing, concurrency, the private-network guard (section 7).
- Fixed named egress routes for every fetch path.
- `unlock` (MCP) and `hearth unlock <url>`: a person passes a site's check once in an
  ordinary Chrome window; the cookies the site sets become a pass later reads carry.
- A browser-recovery retry after a detected bot check, on by default.
- Reads through the user's own signed-in browser, for origins the user grants
  (connected browser; MCP needs a separate opt-in).
- An optional browser-like HTTP transport for blocked typed-document URLs.
- Opt-in Firecrawl recovery of eligible blocked pages with a durable monthly credit cap.
- Content cache, structured logs, `doctor`, usage stats, and an eval kit.

**Out**

| Feature | Reason |
|---|---|
| Automatic login or unrestricted use of a personal session | The user connects an existing profile and grants origins. A single read may retry a login wall or a visitor check only for origins configured for that fallback. |
| LLM extraction, summaries, screenshots, click/type page actions | The calling agent already does these with its own tools. |
| A Firecrawl-compatible REST API | The agent-facing surface (budgets, paging, file output) is the product; another product's schema would tie it down. |
| OCR on Windows, or bundled with hearth | RapidOCR needs `opencv-python`, whose wheels carry LGPL FFmpeg, and Tesseract is a system package, which Windows does not have. Without an engine scanned pages come back without text, and the reply says so. |
| Speech-to-text for videos without captions | A video without captions has no transcript. |
| A second search backend | Paid APIs need keys and spend; the interface allows one, none is implemented. |

## 4. Decisions

Each row is a decision with the alternative it beat and the reason.

| # | Decision | Over | Why |
|---|---|---|---|
| 1 | Python 3.12 to 3.15, `uv`, `src/` layout | Node/TypeScript | The best libraries for the hard parts (Playwright, PDFium bindings). |
| 2 | One daemon on a Unix socket, thin MCP and CLI clients | An engine inside every MCP process | Several agent sessions run at once; one process shares browser capacity, cache and pacing. A socket with mode 0600 cannot be reached from the network or from a web page, unlike a localhost port. Python has no such sockets on Windows, so there it is a loopback port that refuses every request without a per-start token (section 9). |
| 3 | Real Google Chrome, headed and out of sight (on Linux on a private Xvfb screen); ordinary reads announce automation | Headless Chromium | On a set of 24 protected or script-heavy pages, headless Chrome was refused on 22 and headed Chrome read 16. The ordinary reader keeps `navigator.webdriver` true; only the recovery tier changes automation markers (section 5, Browser recovery). |
| 4 | Capture a `PageSnapshot` with CDP `DOMSnapshot.captureSnapshot` | Parsing `page.content()` HTML | The snapshot carries layout boxes and computed styles for every rendered node and covers shadow DOM and iframes. Layout is what separates content from page furniture on sites with no semantic class names. |
| 5 | Own distiller and Markdown emitter over the snapshot | trafilatura or readability plus an HTML-to-Markdown library | Article extractors are precision-first and drop forum comments and reference lists; selector lists miss utility-class sites. Owning both steps lets the eval drive quality. |
| 6 | Wait for the text to stop changing, then one bounded scroll pass | Fixed delays or `networkidle` | A fixed short delay returned a fraction of a forum thread; `networkidle` hangs on pages that never go quiet. The reader samples text length and watches numeric fields for rewrites (section 5, Settle). |
| 7 | Route by content type: PDFs, Office files and text never go through the HTML path | One browser path for everything | PDFs were the largest single class of failures in the setup hearth replaced. |
| 8 | Adapters for sites with a supported data endpoint | Scraping their HTML | Each returns the whole page as data, and several (Stack Overflow, npm, PyPI after a few visits) challenge an automated browser. Reddit refuses anonymous clients on every route, so its adapter uses the OAuth API with the user's own app credentials and reports `blocked` without them. |
| 9 | SQLite cache | Redis | No server to run. Page text and URLs last 24 h by default, files and published transcripts 7 d, search queries and results 15 min. Blocks, incomplete reads, substitute copies and site 404/410s last up to 10 min. Stock lasts up to 1 min, weather alerts 30 s, forecasts 5 min and other time-sensitive records 1 min, 5 min or 1 h. |
| 10 | Keenable first, over a pinned and curated SearXNG (section 10) | Direct engine scraping, paid search APIs | SearXNG is the only keyless multi-engine option. Its failure mode (engines dying silently) is handled by pinning the release, listing engines explicitly and reporting engine health on every search. |
| 11 | Output budgets with loud truncation and a saved copy (`save`, `-o`) | Returning the whole page | Tool results stay in an agent's context. Default budget 30,000 characters; a cut result says so at the top and bottom and gives the next `offset`. |
| 12 | A throwaway browser context per read, plus explicit passes | A persistent profile | No state leaks between sites, concurrency is safe, and eval runs are reproducible. A throwaway context forgets a passed check, so the cookies a site sets after a person passes its check (`hearth unlock`) are kept as a pass and added to that site's fresh contexts. The recovery browser can also retain its cookie store when `[browser_recovery] profile = "persistent"`. Evals never use passes. |
| 13 | PDFium (pypdfium2) for PDFs, with pypdf for inspecting conflicting font encodings | PyMuPDF, pure-Python page extraction | Permissive licence and fast. PyMuPDF is AGPL-3.0. PDFium returns characters, not lines, so hearth builds spans, lines and blocks itself (`engine/pdf/layout.py`) with thresholds measured against MuPDF's output; the PDF eval cases kept their recall and word counts across the move. |
| 14 | Eval captures outside the repository (`~/.hearth/evals`) | Committing snapshots | Snapshots are third-party content and tens of megabytes. Cases (URL plus short verbatim passages) are committed; captures are reproducible with one command. |
| 15 | Bounded parallel breadth-first crawl and one shared adaptive host scheduler | Serial crawls or a limiter per job | Workers overlap slow pages while host limits and cooldowns hold across jobs and sessions. Discovery order, page limits and numbered output stay deterministic. |
| 16 | Optional Firecrawl handoff after an eligible block | Escalating on every failure | A paid provider can attempt a page the local reader reports as blocked. Status, host policy, public-address checks and a durable budget constrain every call. |
| 17 | Fixed named routes through an authenticated local relay | A direct fallback or rotating exits | Bulk traffic can leave through a chosen endpoint. The relay handles authenticated SOCKS5, which Chromium cannot authenticate to itself, and applies per-destination pins to subresources. |
| 18 | Video pages read through yt-dlp: metadata, chapters and a timestamped transcript | Chrome and the page's caption track | YouTube returns empty caption bodies to DevTools-controlled Chrome, even for the player's own token-bearing request. A video page is useless to an agent without its transcript, so this tier is a scoped exception (`AGENTS.md`, rule 2): captions and metadata only, never media. |
| 19 | A blocked or gone page, or one whose server fails, is answered from an open copy of the same paper (by DOI) or the Internet Archive's copy of the same URL, labelled with what was read and when | Returning the failure; accepting any page that contains the walled page's quoted text | Identity by identifier: matching on quoted text picked the wrong page in most of the cases tried (a conference digest, a proceedings index, the paper a commentary was about). Section 5, Copies. |
| 20 | Scanned PDF pages read by Apple's Vision framework through PyObjC (MIT) on macOS, and by an installed Tesseract on Linux | Tesseract on macOS, RapidOCR, a compiled Swift helper | On eight synthetic scans (2026-11-18) Vision's accurate level read 99.4–100% of characters at 0.13–0.16 s a page, ahead of Tesseract 5.5 on both counts and far ahead of RapidOCR. It needs no model download, and PyObjC wheels need no compiler. Linux has no such framework, and every distribution packages Tesseract (2026-12-16). |
| 21 | Refuse requests to a hand-written list of ad and tracker hosts inside the reader's own request interception, on by default | Loading every request; a Chrome resolver flag; a published blocklist | Ad-heavy pages were the largest cause of slow and timed-out reads. Interception already sees every request, works on proxied routes, exempts the page itself and counts what it refused. Section 5, Ad hosts. |

### Crawl scheduling

`crawl.workers` defaults to 8. Workers fetch a breadth-first frontier concurrently; the
next frontier is discovered in parent order after the current one completes. Each page
reserves its discovery number before fetching, and pages of one level are written and
reported in that order, so which of two equal pages is written never depends on timing.
Failed pages keep their place, cancelling a job cancels and joins its workers, and never
more than the requested page limit is fetched.

The host scheduler (`policy/throttle.py`) is shared by every job and session:

| Signal | Effect |
|---|---|
| Start of bulk work on a host | 2 concurrent requests, 0.5 s between starts |
| Ten successes with a stable median latency | One more concurrent request and half the interval, up to 4 and 0.25 s |
| Median 50% above the previous window, HTTP 429 or 503, a timeout, a blocked result | Half the concurrency, twice the interval, up to 8 s |
| Ten minutes without a failure signal after a slowdown | Back to the start values; speed earned since is kept |
| `Retry-After` on a 429, an error or a redirect that names a wait | A pause shared across jobs, at most an hour; a 2xx never pauses |

Comparing medians keeps normal latency variation from slowing a host. The 8-second ceiling
is four doublings from the start, so a ten-page batch on a slowed host still starts its last
page inside the 120-second batch deadline; longer waits are a pause's job. Without the
ceiling and the reset, one slow afternoon left a data service minutes apart for the daemon's
life. Not failures: a refusal of HTTP first's own plain request (the site wants a browser;
section 10, Rank order at a host), no answer to it (some sites ignore a client that is no
browser; the render tells how the host is doing) and an API probe reaching its own short
limit. Robots `Crawl-delay` is a floor for bulk work only. The next start is timed from the network
handoff, so browser dispatch delays cannot compress the spacing. A request with no reply is
not waited for (section 7).

### Crawl scope

With no `include`, a crawl follows only links under the start URL's folder as it lands
after redirects; the start page always counts. The folder is `crawl.sitemaps.start_scope`, the
same rule `map` uses for "the asked directory":

| Start URL | Lands on | Scope |
|---|---|---|
| `/docs/intro.html` | itself | `/docs/` |
| `/docs` (no trailing slash) | itself | `/docs` and below, not `/docs-old` |
| `/latest/` on one host | `/docs/validation/latest/get-started/` on another | `/docs/validation/latest/` (the folder that ends like the asked one) |
| `/docs/` | `/manual/start/` | `/manual/start/` (no folder ends like `/docs/`) |

Any `include` replaces the default; `["/*"]` is the whole site. The reply says when
same-site links outside the folder were seen and not followed, so an agent is never
silently short. Library mirrors always pass an `include`.

**One text at two URLs.** Versioned docs serve one page under an alias and a number
(`/docs/prometheus/latest/` and `/3.16/`). A page whose words, link targets removed, repeat
a page already written in the crawl is listed with a warning (`same text as 012-....md; not
written again`) and no file, and its links are not followed. Pages under 50 words are never
compared.

**One page at two addresses.** The index names the page that was read: a read that ends at
another address is listed there, with the address the crawl asked for in `requested`
(`index.json`; the file name comes from the address read). Two addresses that end at one page list
it once, and a link to an address already read is not read again. A failed read keeps the
address that was asked for (`crawl/walk.py`).

**Routes of one document.** Links to two client-side routes of one script (`app.html#/north`,
`app.html#/south`) are two pages: each is read, listed under its route and counted against the
limit. A plain anchor is the document and is read once. Before 2026-12-19 every route link collapsed
into the document's own address and was dropped without a word.

### Map and sitemaps

`map` reads the start page's links alongside the site's sitemaps (`crawl/sitemaps.py`) and lists
URLs under the asked directory first. Steps 2 and 3 run only when the steps before found no
page under the asked directory other than the start page:

1. `Sitemap:` lines in robots.txt and `/sitemap.xml`; `/sitemap_index.xml` only when no
   sitemap answered. An index's children that share a word with the asked path are read
   first.
2. `sitemap.xml` in the asked path's directories, deepest first, at most three.
3. A Sphinx inventory, `objects.inv`, in the same directories. Sphinx writes one next to
   every site it builds and its `std:doc` entries name every page; docs.python.org's
   sitemap lists seven version home pages, its `/3/objects.inv` names over 500 pages in
   one request.

When all three find nothing under the path, the reply says the URLs come from the start
page's links. A link walk inside `map` was not built: the inventory or a sitemap covers
the sites that have one in one request, and a site with neither is what `crawl` is for.

A sitemap is read as a stream through at most two gzip layers (transfer encoding and a
gzip file) into a pull parser or a line reader; only `<loc>` values directly inside
`<url>` or `<sitemap>` are kept. Only sitemap requests ask for gzip; robots.txt and pages
get `identity`. A DTD or entity declaration, also one split across chunks, ends the read.

| Limit | Value | Why |
|---|---|---|
| Wire bytes, one sitemap | 50 MB | The protocol's largest uncompressed sitemap |
| Decompressed bytes, each gzip layer and the parsed text | 50 MB | The same; a gzip bomb stops here (`zlib` `max_length`) |
| URLs, one sitemap and the whole map | 50,000 | The protocol's largest sitemap; `map`'s largest `limit` |
| Time, one sitemap | 30 s | A slow sitemap must not take the others' time |
| Sitemap files a map reads, 404s included | 50 | Large documentation indexes name 17–26 |
| Time, all discovery | 45 s | The client gives a map call 130 s; the start page takes up to 30 |
| Sitemaps read at once | 2 | Host admission still decides; overlap helps when one is slow |
| Directories probed (steps 2 and 3) | 3 | The asked path's own and two parents |
| Sphinx inventory, decompressed | 16 MB | docs.python.org's is 1.4 MB |

A read that reaches a limit keeps what it read and lists it under "Discovery notes". Lists
over 100 URLs come back as a summary with a 50-URL sample, every URL written to
`~/.hearth/out/map-<host>-<hash>.txt` (or `save_to`). Discovery starts on the landed host
once Chrome has followed the start page's redirects and reached DOMContentLoaded, so
sitemaps are read while the page settles; starting before the page's first request was
dropped, because robots.txt then took the host's first slot ahead of the page.

### Commercial fallback

`[fallback.firecrawl]` has `enabled = false`, `credentials = "firecrawl-cli"` and
`monthly_credit_cap = 200`; MCP scrape and batch calls may override `enabled` with
`fallback`. Only `blocked` can trigger recovery; other failure statuses stay final. The
original and final URLs must pass host policy, permit retries and fallback, and resolve
entirely to public addresses, and admission is repeated after any wait.

Credentials are references: the Firecrawl CLI's credentials file, `env:NAME` or
`keychain:SERVICE`. Secret values never enter documents or logs. The client posts to
`/v2/scrape` with only `url`, `formats=["markdown"]`, `onlyMainContent=true`,
`storeInCache=false` and a PDF parser bound: no actions, no identity overrides, no proxy
choice (a live run failed with `proxy="basic"`, `parsers=[]` and `blockAds=false`). `api_url`
accepts trusted HTTPS endpoints and literal loopback HTTP for fixtures; redirects are refused.

A PDF is billed per parsed page: on 2026-12-08 a 29-page report cost 29 credits against a
one-credit reservation, so the monthly cap did not hold. Every
request therefore sends `parsers=[{"type": "pdf", "mode": "fast", "maxPages": N}, "image"]`
and reserves N credits. N is a tenth of the monthly cap (20 of 200) when the URL's path
ends in `.pdf`, otherwise 1, so a page that turns out to be a PDF costs one credit and
returns its first page. A PDF read that cannot fit N credits in what is left of the month is
refused before the request with the amount it needed. `fast` takes the text layer only: the
default parser had turned that report's charts into tables of values read off the images,
with nothing marking them as estimates. A scanned PDF therefore comes back empty. A PDF read
says how many pages it covered, and when Firecrawl reports the file's page count, how many
pages it has.

Accounting is durable and conservative: at most eight call starts a minute (a 7.5-second
floor) across processes; atomic SQLite reservations that survive cache clearing and settle
the reported `creditsUsed`, charged failures included; a balance read before each scrape, so
a charge that cannot be proven keeps its estimate on the cap; and a recheck of month and
allowance immediately before the request headers go out. Stats and doctor show used,
reserved and unresolved credits and credits per recovered read, storing no URLs. The daemon
identity includes the enabled state, cap, endpoint and credential reference.

A recovered read returns tier `fallback` with the header `via firecrawl (fallback, N
credits)`. Its cache key requires the opt-in. A free success can answer either preference with its original TTL.
Provider success is not proof of content: the returned title and Markdown pass through the
shared login, consent and challenge detector, and a detected wall keeps its status and
credit attribution but no Markdown. There is no retry. Missing credentials, accounting
failures and the cap keep the original block with a visible reason.

### Egress routes

`direct` is implicit and cannot be redefined. `[egress.NAME]` holds an HTTP, HTTPS or
SOCKS5 `proxy` URL without embedded credentials, plus an optional `keychain:SERVICE`
reference whose account is the proxy username. `[routing]` picks the route for `scrape`,
`batch`, `crawl` and `eval`, all `direct` by default. The policy hash includes these
settings, so daemons with different routing are never silently shared.

Chromium cannot authenticate to SOCKS5, so Chrome and HTTPX both use an authenticated
loopback HTTP/CONNECT relay owned by the engine. The relay resolves and guards the
destination, connects through the fixed upstream (verifying its peer, and TLS identity for
HTTPS proxies), passes CONNECT bytes unchanged, rejects ambiguous framing and strips proxy
credentials. A failed authentication, connection or route resolution sets
`egress_unavailable`; there is no direct escape.

Every destination uses the same selection (navigation, subresources, redirects, files,
adapters, robots, Firecrawl); SearXNG is outside this process. A proxied Chrome disables
non-proxied WebRTC UDP. Every document records the ordered routes used in
`diagnostics.egress` and on a `Network route:` line, which names the network exit, not the
reader; the status line names the reader (`Status: NOT_FOUND (error_page) · HTTP 200 · via
browser`). A read that worked and only went directly prints no such line, since that is the
default (section 8, Lean replies). Routing partitions cache entries. [CONFIGURATION.md](CONFIGURATION.md) shows the
Keychain setup.

## 5. The fetch ladder

`Engine.scrape(url, options)` always returns a `Document`; expected outcomes are values, not
exceptions. The ladder, inside one deadline:

1. **Policy:** normalise the URL, refuse private addresses, apply the host's rule (section 7).
2. **Cache,** unless `fresh`.
3. **Video** pages (YouTube, Vimeo, TED, Loom, Dailymotion, Twitch).
4. **Adapter** (section 6).
5. **Direct.** A URL that looks like a file is routed on content type and magic bytes (PDF,
   Office, delimited data, text); an extensionless `api.` URL gets a short cookie-free probe.
6. **Browser.** An automatic single scrape in any-site mode can try the connected
   profile first on an origin where it recently read through a public check. Otherwise
   use HTTP first for hosts that earned it, then Chrome to settle, capture a
   `PageSnapshot`, detect blocks, distill, emit Markdown. Downloads go to the file readers.
7. **Recovery** after a recognised check: the connected browser for listed sites, then the
   recovery browser. A thin recovery never replaces the wall; a rate limit stops escalation.
8. **Copies,** then the optional paid fallback (section 4, Commercial fallback).

Status is evidence, not a verdict: a full article served with HTTP 521 is `ok` with a
warning, and 404 or 410 with an empty body is still `not_found`. A service's JSON error is
shown with its status and up to 300 characters of its message; one that names an unknown
column gets a next step that lists the columns (`engine/table/column_errors.py`).

**Addresses.** A server is sent the bytes the page or the caller wrote (`text/links.py:clean_url`,
`text/urls.py`). Only tracking components (`utm_*`, `fbclid`, `gclid`, `mc_cid`, `mc_eid`) are
removed from the query as written; the rest is never parsed into fields and written back, so
`q=East%20Bay`, `q=East+Bay` and an invalid `q=%E9` reach the server unchanged and are cached
apart (2026-12-19: the rewrite sent `q=East+Bay` and `q=%EF%BF%BD`, and the replies were other
pages). A fragment is never sent, but one that starts `/` or `!` (`#/north`, `#!/south`) is a
client-side route: the page's script draws a different page for each, so the route belongs to the
address wherever a page is identified: the cache key, the results of a search and the copies an
`evidence` call drops, the links of a crawl or `map`, and the links a reply writes shorter. Any
other fragment (`#section`, `#page=2`) is a place in one page and is dropped there. A route
written as a bare word (`#north`) looks like an anchor and is not told apart. Host admission,
pacing, the egress bridge and table files deal in requests and files, so they ignore every
fragment.

**What the cache keeps.** Lifetimes are hearth's own (decision 9), not the response's. One response
rule is honoured: nothing of a reading that came from an HTTP response marked `Cache-Control:
no-store` is written to disk (RFC 9111 section 5.2.2.5): not the document, its retained input or a
data file's table source. It also replaces older stored copies of that page, since it is newer
than they are. A block, a site's 404 or 410 and a copy hold no page content and are remembered as
before. `private` does not stop storing, because the cache serves one person. `no-cache` and
`max-age=0` ask for a check before each reuse; hearth's check is its own lifetimes and `fresh`, so it
does not read them. A rendered page uses the main response headers on the browser snapshot.
An empty result still waiting for data at the deadline is returned with a warning and left
out of the cache. Pending data also disqualifies a capture from teaching host trust even
when the page shows no recognized empty-result wording.

**A page stays open for its next question.** An agent reads a page with one `query`, then another,
then an `offset`. For a `no-store` page each was a new load: one filing was loaded four times in
35 s, where a browser would have kept its tab open. So a whole, public reading (Chrome, plain HTTP
or a data file) that only `no-store` keeps out of the cache is held in memory
(`cache/open_pages.py`), for 5 minutes after the page was read, not extended by use, and at most 8
pages or 32 MiB, oldest first (`[cache] open_page_s`, `open_pages`, `open_pages_bytes`; 0 turns it
off). A page the cache would answer with for less, such as one with stock or prices (60 s), is held
for that long. Which reading answers which request is the cache's own rule. The reply says "Open
page · read 2 min ago", and `fresh=true` reloads it.

The hold belongs to the agent session that read the page: the MCP server's process, so one session
never sees another's. A read that names no session is neither held nor answered from the hold, and
asks the site as before: each CLI command is its own process, and a Windows connection does not say
which process opened it. Never held: a signed-in, paid, recovered, blocked or failed reading, one
still waiting for data, a page a stored pass's cookies would go to, and the reads of a crawl or an
eval. A copy is released when its time ends, on `fresh=true`, when the daemon stops and when a newer
reading of the same request from its session replaces it; a newer reading the cache keeps releases
every session's copy. It is never written to disk or logged. A row query about a held data file
writes it to the call's scratch file, as its first read did, and removes it when the call ends.

RFC 9111 section 5.2.2.5 says a cache must not store a `no-store` response, must drop it from
volatile memory as soon as it can, and must not use it to answer another request. Section 6 is about
applications that keep their own copies above HTTP: it finds reuse reasonable "for requests that
are directly related to the request that fetched it", and warns that reuse for unrelated requests
would surprise people. A follow-up from the same session is that related case: the same agent asking
again, minutes later, about the page it just read. As section 6 asks, the reuse is visible and under
the caller's control: the reply says "Open page", `fresh=true` reloads it, and `open_page_s = 0`
turns the hold off.

**One page, two recovery settings.** The cache keeps a read with browser recovery and one without
apart, because recovery changes what a block answers. A page that read ok and a site's 404 or 410 are
the same under both, so a newer one replaces the other setting's older copy, and a read with
recovery on uses the other setting's copy when it has none of its own (`cache/recovery.py`).
Blocks, recovered readings, copies and incomplete reads stay apart.

**A slow file.** Some servers send every connection at the same low speed; others divide one speed among
them. A PDF that still needs more than 4 s after its first 2 s gets a second connection
(`engine/direct/second_connection.py`), while the first goes on. It brings the file's end first, which a download
that is stopped needs anyway (see below), so on a server of the second kind a late file loses no pages. Then it
asks for the last half of what is still missing (`Range`), unless both together are not clearly faster than
the first was alone or cannot bring the file before the download must stop. A part that no longer helps is given
up. When to stop is decided from the first connection alone, never from what the second may still bring.
Parts are joined when the size and the version headers agree. A file without a validator gets one request,
for the last half, and is joined when the first 64 KiB of it, which both bring, are the same. Without a
validator, in a call that goes on with an earlier part, or under a limit too short to ask for the end, there
is no second request when it could cost a file that is just in time or pages of one that is late. The
second connection passes the same admission, pacing, route and peer checks, counts toward the two requests a
host gets at once and gives its place up when another read of that host waits for one.

**A file that did not arrive.** PDFium rejects the beginning of a PDF alone, also of a linearized file,
but opens it together with the end, where the table of objects is. So a PDF that will not be whole in time
stops downloading early enough to ask for its end (`Range`, 512 KiB or 1/50 of the file) and to
parse; a file that will be whole at the speed seen is never stopped (`engine/direct/arrival.py`, `unfinished.py`).
Plain HTTP and Chrome each send that request their own way, one after the other, with the admission,
pacing, route and peer checks of any request. The parser reads through a file object that fails and counts
each read of a missing byte (`engine/pdf/gap.py`). Reading ends at the first page that wanted one: that
page is not shown, nor any later one, because PDFium may have kept a font or an object it read short.
Three real files of 15-51 MB, cut at 20-80%, gave 9-89% of their pages, each with the text of the
whole file. Bookmarks that lie in the gap are not used, so some headings can be missing.

The reply says which pages were read (or searched, for a query), that the later ones had not arrived, and the
`first_page` to go on with (`pdf_unfinished`). It is not cached. What arrived stays in
memory for `cache.open_page_s`, at most 192 MiB together, and the next call asks only for the rest. Two answers are joined
only with a strong ETag or a settled Last-Modified (`If-Range`), the same size and the same
path; otherwise the download starts again. A `no-store` file is held for its own session only, and a
read that used a person's passed check does none of this. Without a validator, a `Content-Length` or ranges, or
when the part does not open (an encrypted file, a table outside the end), the timeout says the file
was still downloading, how much arrived, how long the whole file needs at that speed, and whether the longest
limit covers it (`reading/timing.py`, `Download`). A 20.6 MB file of 189 pages at 0.4 MB/s, 30 s limit (2026-12-26):
before, a timeout after 30.0 s; now pages 1-83 after 26 s and 84-189 after 28 s more. Crawls and evals read whole files.

**PDF.** Parsed in a subprocess, so the deadline can kill a hung parse. `engine/pdf/layout.py`
builds lines and blocks from positioned characters. Bookmarks and printed heading series supply the outline. Tables
require matching header and data positions; ambiguous tables keep their rows with an alignment note. A grid whose column rules are drawn the full height of the table is aligned even when justified text leaves wide gaps
inside a cell, and a row boxed alone at the top of a page joins the table above it, or is printed with the note.
Rows are never left as running text. A read
converts at most 300 pages (`PDF_PAGE_CAP`) from `first_page` and says where to continue; a
read with a `query` has no page cap, only the time limit, since an answer can be on any page.
A reply that read every page says "searched all N pages"; one stopped by the time limit says which
pages it searched and the `first_page` that reaches the rest. Each passage that does not open at
its page's own `<!-- page N -->` line starts with a `[page N]` line.
Parsing and OCR use the time left in the call. The early-stop estimate uses the slowest page’s parsing time, excluding OCR
(`pdf_time_limit`, not cached). A query's reply ranks all the text read after the parser has stopped
(0.6-0.9 s per million characters), so such a read also keeps 1.5 µs back for each character it holds:
with the fixed 0.5 s margin alone, a 148-152 page OCR reading outlasted the call and returned nothing
(2026-12-21). PDFs stop at 128 MiB, office files, books and RTF at 64 MiB, pictures at 32 MiB, other direct reads at 5 MiB. A long PDF is held about twice in the daemon
while it arrives (the pieces and the joined body) and once or twice in the parser: one file of 127 MB took
0.8-0.9 GiB at the peak across the processes, two at once about 1.2 GiB, and macOS keeps a few hundred MiB of
it for reuse (measured 2026-12-26). A body is gathered in pieces and joined once (`reading/timing.py`,
`Gathered`): a growing buffer left the daemon 125 MB larger after each such read.

**Several processes for a long file.** Laying a page out needs only that page and its bookmarks, and was 4.6-5.5 s of
the 5.8-6.0 s that 348 and 413 pages took (2026-12-24). For a file of 40 pages or more that is read whole, up to four
forked copies of the parser do that part (`engine/pdf/side_by_side.py`); the parser takes the pages in order and does
what depends on earlier pages: headings, tables that go on, the time limit. Waiting for a copy ends at the limit by
itself and does not count as parsing time when the parser judges whether another page fits. Layout took 1.5-1.9 s with
four copies; six were no faster. A scanned page, a page a copy cannot read and the pages of a copy that died are read by
the parser itself, so a fault shows as it did before. When font inspection fails, one parser stops recovering glyphs for
the rest of the file, so from that page on it reads alone. The system's alarm ends each copy shortly after the deadline,
also when the parser was killed. Not used on Windows (no fork), on fewer than three usable cores (a container's or
`taskset`'s share, not the machine's), for a named page of a scan, or for a reply that stops when it is full. On a
machine whose cores are all busy the gain shrinks towards none. A parser that starts while others run gets a smaller
share of the cores: ten long files begun together are 25 processes on twelve cores and 13 on four, not 50. Those already
running keep their copies.

**A full reply ends the parse.** A `scrape` with no query, section or save shows the document up to
`offset` + `max_chars`. Once the pages read hold that much, parsing goes on for 3 s (`_FULL_S`; a
page begun within it may take as long again) and stops with `pdf_reply_full`: the reply names the
pages read, the page count and the next `first_page`, and labels its character and word totals as
read. A file that ends within that time is read whole. The cache serves such a reading only to a
reply it covers; a read that takes more (a later offset, `outline`, `section`, `save`, a query,
`evidence`, CLI `--json`) parses again, from the kept download when there is one. On invented files
(2026-12-21, 12,000 characters) 60 scanned pages took 5.6 s for 18.2 s before, and 300 text pages
3.6 s for 4.4 s.

**Scanned pages (OCR).** A page with no text layer, or under 20 words over a large image, is
rendered at 200 dpi and read by Apple's Vision framework in the same subprocess
(`engine/pdf/ocr.py`), or on Linux by an installed Tesseract (`engine/pdf/tesseract.py`), with the warning `pdf_ocr` and a header line saying the text may
misread characters. An OCR timeout reports how many pages yielded text and where to resume.
macOS compiles
Vision's recognition model once for each process name and system build, one compilation at a
time for the whole machine: 30-50 s on the first page, 0.1-0.4 s a page afterwards
(2026-12-24; recognition on the CPU waits as long), and throws the result away when the disk
runs short. So a detached warm-up process, at low priority and one at a time, reads a page of
several paragraphs and exits: from `hearth setup`, at every start of the daemon and after a
timeout, with no timer. A recognition that finds a warm-up running (`hearth doctor`'s sample
line, a PDF worker) waits for it within its own time limit, because two processes asking at
once have the model built twice, one after the other; a warm-up that finds a recognition
running leaves the work to it. When a paragraph does not come back it logs the counts and tries once
more. On macOS a scan that times out says the Mac may be preparing text recognition. Pages
turned 90 degrees and ruled tables are not covered. `hearth doctor` has a `PDF OCR` line.

**A page as a picture** (2026-12-25). OCR loses a round stamp, a cover's lettering or the lines of a table, and
the reply was text only. `scrape` with `screenshots` therefore draws the asked page of any PDF: the one at `first_page`,
or with `offset` or `section` the one the text starts on; with a `query` the pages the query names and those of the
passages, scanned ones first. At most two, in colour, 1,568 px on the long side, JPEG under 1 MB
(`engine/pdf/picture.py`, a process of its own with 10 s or what is left of the call; a page that cannot be drawn costs
the reply only its picture). Over MCP they are image content after the text; the CLI writes files under
`~/.hearth/shots/`, but none for a `no-store` file. Nothing is sent unasked: a `scrape` or `batch_scrape` reply that
shows scanned pages names them and gives the call that shows the first (`output/document/scan_pages.py`), with
`max_chars=8000`, because Claude Code counts a reply that holds a picture against its output limit. `evidence` does not offer it yet.
The call downloads the file again; recognised pages are reused.

**Helpers for a long scan.** Threads did not speed recognition up, processes did (2026-12-24, 36 pages,
the same text: two took 43% fewer seconds a page, three 55%). A read that goes through a scan to its end starts up to
two helper processes (`engine/pdf/hands.py`) once four pages in a row needed recognition and at least 8 more
are to come; the machine's cores are shared with the other PDFs being read. The parser goes on recognising pages itself, takes
the results in the file's order and keeps every limit: the time, the named page first and the end of a full reply, which starts
no helper. A helper gets its first page only after its engine has answered a sample line, since a new process can wait long
for it. A page it cannot give, or had when it died, the parser reads; so is a page its engine
refused, which is told apart from a blank one, because a blank page takes Tesseract as long as a page of text. While
helpers run each Tesseract keeps to one thread. A machine, container or service with less than 4 GB of memory gets no helper. Helpers are fresh processes, because Apple's
frameworks are not safe in a copied one, and they end with the parser, also when it is killed.

**A named page of a scan** (2026-12-24). A query that names a page ("page 12", "p. 12", "the 3rd
page", "pages 3-5"), or a `first_page` above 1 with a query, has that page, the one after and the
one before recognised first (`reading/pdf_named.py`), and they alone answer when the named page
has any text; a blank or missing one sends the read on through the other pages in order within the
time limit. The query's words are not the test: on 12 of 17 replies the pages at the named position
held none of the question's words (a cover, a title page). A position
in the file can differ from the printed number: the file's page labels, and numbers that stand at
the edges of two of the pages read, send the read to the other position as well. The reply says
which positions were read and how to get the rest. Before, 20 questions that each named page 1
waited a median 23.8 s while up to 221 pages were recognised. Text pages are not affected.

Recognised pages are kept under the hash of the file's bytes (`cache/ocr_pages.py`, in the home's
`cache/ocr`) for a week, up to 100 MB, so a later call goes on from there; `hearth cache clear`
removes them. Pages of a download made by a signed-in browser or marked `no-store` are not kept,
also when a later question is answered from the bytes held for it.

**Other documents** are recognised by their bytes. An OpenDocument or EPUB package states its
kind in its `mimetype` member (or, for a repacked OpenDocument file, the manifest's root entry);
an old Excel file is an OLE compound file with a workbook stream (`engine/office/kinds.py`). ODT
and ODP read in the shape of Word and PowerPoint, XLS (`python-calamine`) and ODS as Excel sheets, on which
a row query and a save work too (`engine/office/sheets.py`). An EPUB is its spine's chapters
without the navigation file, at most 16 MB of XHTML. The ZIP ones keep the Office caps; an ODS
file's one large `content.xml` is exempt from the ratio, as worksheets are, and held at 64 MB.
No XML entity is expanded. A Jupyter notebook's cached reading is its JSON; each call shows it
as cells (`engine/office/notebook.py`) unless it asks for `mode=full` or a `$.` path.

**Old Word, PowerPoint and RTF** (2026-12-26). The stream names at an OLE file's root tell Word, PowerPoint,
Excel and an encrypted OOXML apart (`engine/office/cfb.py`, hearth's own reader, bounded at every offset).
Word is read through its piece table, with headings from the built-in heading styles, table rows from the cell
marks and field results without their instructions (`doc.py`, `doc_paragraphs.py`); page headers are left out.
PowerPoint is read from the latest saved objects, slide by slide with title, text and notes; a table's cells come
out as lines and master slides are left out (`ppt.py`). RTF keeps paragraphs, tables, outline headings and
footnotes, decoded by each font's code page (`rtf.py`). Word 6/95 and encrypted files are `unsupported` with
the reason.

**File size.** An office file, book or RTF, known by its media type or its address suffix, may be 64 MiB
(`size_cap`, both routes), since reports with pictures are 10 to 60 MB; XLSX and CSV still go to the table
reader past 5 MiB. The ZIP expansion caps are unchanged, and `mammoth` is told not to read picture bytes.
Made files of 39 MB peaked at 125 MB (DOCX) and 181 MB (PPTX) of process memory, from 82 MB after imports.

**Picture files** (2026-12-26). A PNG, JPEG, GIF, WebP or TIFF, known by its first bytes whatever the server calls
it, was refused as binary. It is now read (`engine/pdf/image_file.py`, a process of its own with the call's time,
30 s at most): the reply gives format, pixels and size in one line, then the text the scanned-page OCR recognises,
marked as recognised, or says that there is none or that this machine has no OCR. `scrape` shows the picture beside
the text over MCP, unasked, scaled to the PDF picture's limits (1,568 pixels, 1 MB); the CLI writes it under
`shots/`, unless the response is `no-store`. Batch, evidence and other reads get the text and a line naming
`scrape`. Upright by its EXIF tag, clear parts on white, an animation's first frame or a TIFF's first page. Over
64 million pixels, or damaged, it is `unsupported` (`unreadable_picture`) with the saved file. Up to 32 MiB is downloaded. The reading is not cached, because the cache would keep the text without
the picture. SVG stays XML, and pictures inside web pages stay as they are.

**Office files** are recognised by content type or by the parts inside the ZIP: Word through
mammoth, PowerPoint as `## Slide N` sections with speaker notes, Excel as one table per sheet
(200 rows, 30 columns). Data files have their own reader (section 8, Structured reads). A sheet
shows the results a workbook stored and never calculates a formula. A formula cell whose result the
file never stored (openpyxl and Apache POI write the formula and an empty result; Excel writes
both) keeps its place as `[no saved result: =B2-C2]`, and the reply counts those cells it shows
(`engine/office/formulas.py`). The mark does not start with `=`, so a spreadsheet opening a saved CSV
reads it as text, and it is not a number, so it cannot pass for a value. A sheet's heading counts
its declared rows and columns; when the table shows fewer, the blank trailing rows and columns are said.

### Failing fast

At the deadline a slow read returns what it has, or a timeout. The daemon records how long
the read actually took, including any cleanup the caller waited for.

#### One budget

A single page gets 30 s of reading by default. Waiting for a reader or host pauses that clock. The wall limit, including recovery, is 120 s from receipt. An explicit `timeout_s` sets both limits.
Recoveries run likeliest first: the user's browser for a listed site, the recovery browser
(the time left less its close and a copy's share, at most 40 s, not started under 10 s,
waiting at most 8 s for a check, `reader.RECOVERY_CHECK_S`), then a copy (not under
`[recovery] min_time_s`, 5 s). The copy is looked for while the recovery browser runs
(Copies, below). A skipped recovery is named ("Not tried in the time left: an
open or archived copy."). A slow close continues in the background. Within the same wall limit, a
focused CSV or XLSX read gives its scan a fresh budget after the download (`engine/table/read.py`).

#### Certain refusals

A 401, 403 or 429 whose headers (`cf-mitigated: challenge`, `x-datadome`) or markup name a
vendor is captured at once, without settling, and is the answer when the detector names the
refusal. No stored read showed the ordinary reader, which announces automation, clearing such
a challenge by waiting (`engine/ladder/refusal_exit.py`).

#### Pages that replace themselves

A reload or a second navigation ends the world the reader's script runs in. The replacement is
observed within the same deadline, at most twice (`engine/browser/replaced_page.py`): a check can
reload itself and then send the browser on (2026-12-26). After that, a certain refusal is
reported as above, and any other page is an error, `page_reloading`, not a network fault.

#### A refusal sent with HTTP 200

Some firewalls send their refusal as an ordinary page. A read answered with 200, 202 or no status is
`blocked` (`refusal_page`), and rescued as a 403 is, when it holds under 50 words, its title or first
line names a refusal, and it says nothing else: each sentence speaks to this visitor about the refusal,
says whom to tell, or is a reference number or a server's name (`engine/detect/refusal.py`). A manual
page about 403 errors, a dictionary entry and a forum question with that title say something else
and stay `ok`. A refusal worded another way, or with a menu or footer of its own around it, stays `ok`
too.

#### Check windows

A vendor's check can come up in the browser over a page answered with HTTP 200. The detector believes a
vendor's marker only on a page that shows under 350 units of text, and a shop's menu and footer show more.
So after the read (`engine/detect/check_window.py`) a shown element that carries such a marker, is `fixed` or
`absolute` and covers four fifths of the window makes the page `blocked` when under 350 words were read from
it; the second try, the copy and the next step follow as for any refusal. The window alone proves nothing: one
capture held all 1,076 words of its page under it, and such a page stays `ok` (2026-12-24).

#### Gateway errors

A 502 or 504 on a page someone asked for (`scrape`, one `batch` page; not a crawl, an eval, a glance or an
`evidence` read) is read once more, after 2 s or the pause the server stated in `Retry-After`, whichever is
longer (`engine/ladder/transient_retry.py`). Both reads are the whole ladder, so the second tries the plain request
and Chrome as the first did, under the host's ordinary pacing. No second read starts when the pause is over 10 s
or the wait plus 6 s does not fit the time left, when the host's rule allows one attempt, or for a 503 (a rate
signal, whose pause the host keeps); the failure is reported as it was. If the second read fails too, the first
failure is reported with a note that a second read was made. A second read still running 1 s before the
deadline is cut and the first failure is reported.

#### Still loading

A navigation unfinished 2.5 s before the deadline is captured as it stands (`engine/ladder/still_loading.py`).
With 50 or more units of main text it returns `incomplete: still loading when the time ran out`.
Incomplete public readings serve follow-ups for up to `ttl_blocked_s` (default 600 s, subject to shorter freshness limits); a thin one is not kept and is asked again.
`fresh` asks the site again. Without readable text, the timeout reports the observed response or the dominant host wait.

#### Early answers

A `scrape` with a `query` is answered as soon as the passage it would answer with stands on the page; most of a
render's time is spent waiting for a page to become still, and the passage is usually there before that. The whole
read runs in one task of the daemon (`daemon/early_reads.py`). While the page settles, a watcher beside the settling
(`engine/browser/early_reading.py`) looks at the shown text every 0.3 s. From the first settled text on, and only when
the text has changed, it captures and reads the page as for a reply and runs the reply's own passage selection. The
page is answered with when one passage holds at least 30% of the question's content words, holds text of its own
besides a heading, and is the same in two looks 0.3 s apart. A page that would be returned as `not_rendered`, or is on
its way to another document, is never answered with; its late text is waited for as in any read. A page that took
longer than 0.5 s to read is read once only. The rule was fixed first and then counted once, on 171 pages: 105 early
answers, 17.7% of the reply seconds without the three largest savings, and one answer whose passage changed
afterwards. Live, on 191 pages read twice with it and twice without (2026-12-24), 25 to 40% of the pages read in Chrome
were answered early, in 41 to 49% fewer seconds, and no early reply missed a fact that both reads without it showed.

The reply is the usual one, and its header says that the page was still loading when it was read. What it shows is
"all the text read so far", never the whole page, also where a short page is shown in full. It asks for no
second call. The read then goes on in the same task, inside its deadline and in its own tab and host place, and stores
the finished reading as any read does. The early reading is never stored.

- **Who may have the finished reading.** Nobody is handed it. A caller that asks for the same address with the same
  options waits until the running read ends and then looks in the cache, as after any other read, so a page the cache
  may not keep, or may not give to this caller, is read again: the finished reading of a `no-store` page answers only
  the agent session that read it. `fresh=true` reads anew. The wait counts against the caller's own time: a follow-up
  with a shorter timeout than the running read has left can time out while it waits.
- **What ends it.** Its deadline; the daemon's shutdown; another read that finds no free tab or no free place at the
  host, at once and the oldest first (`engine/ladder/finishing_reads.py`). Before the reply, a caller that leaves ends
  the read as before. A request nobody waits for (the plain request beside a slow browser read, a comparison behind a
  reply) waits its turn and ends no read.
- **What does not follow the reply.** When the page fails or turns out refused behind it, no recovery browser, copy,
  paid reader or person's Chrome is asked, and no failure is remembered for the address.
- **What waits for the finished page.** A read without a query or with `section`, `offset`, `images`, `screenshots`,
  `wait_for` or a saved file; JSON output; `batch_scrape` and `evidence`; files and PDFs; the person's own Chrome; an
  address that carries a login; a page read with a stored pass; a visitor check; a page that shows under
  500 characters; a travel page whose own data response completes the reading; and a reading marked incomplete, a
  paywall's preview or an ad-block notice, because another reader may still improve it.

`[early_answers] enabled = false` turns it off.

#### Concurrent cache misses

When ordinary anonymous scrapes miss the cache for the same address, options and route, the
first reads the page. Each follower waits within its own wall deadline, then checks the cache
and the pages held open again. It reads for itself if no reusable entry was stored or held for its
client. Cancelling one caller leaves the others running. Fresh reads, projections, screenshots, connected reads and reads with a saved
pass do not wait for another caller's result.

#### Two-minute memory

The daemon remembers a timeout after reaching the site, or a reset connection, for two minutes
per address, selector and route partition (`engine/ladder/recent_failures.py`, 512 entries). A repeat answers at once
with its age unless `fresh` or a longer `timeout_s`. In one batch or `evidence` call, a
certain refusal by a check wakes the host’s pending reads with that refusal; rate limits and bare 401s do not count.
A blocked batch page’s retries and queue waits end at its original wall-clock limit. A one-address batch observes an explicit timeout from the start.

#### Wording

A single page never requested says how long it queued and suggests a retry or batch. When the host wait dominated a read that reached the site, the headline says so
and suggests waiting or sending fewer requests at once. Otherwise the next step names the
observed response and, for a page still loading, how to give it more time.

#### Steps

`hearth scrape --json URL` includes browser stages in milliseconds under `diagnostics` and route steps lasting at least 1 ms in `meta.read_steps` (JSON text, seconds). Host pacing overlaps the routes.
`diagnostics.total_ms` and the log's `read_ms` count from daemon receipt through the cache commit and any requested save. A failure taking at least 10 s shows this total on its `Time:` line.
The log's `milliseconds` also includes preparing the reply. CLI startup, socket transfer and printing add to the caller's wait.

### Optional HTTP reading

`browser_http=true` (CLI `--browser-http`, `[browser_http] public_html`) tries an identified
HTTP GET before Chrome; the `browser-http` extra adds curl_cffi for a blocked typed-document
URL. Both are off by default: tests show they work, not that they help on live sites.
[BROWSER_HTTP.md](BROWSER_HTTP.md).

### Compressed bodies

Plain requests ask for `identity`. A gzip or deflate body sent anyway is decoded 64 KiB of
output at a time (`engine/direct/inflate.py`), so the reader's cap refuses a bomb with `size_limit`.
Other encodings are refused: zstandard's streaming decoder is unbounded, brotli has none.

### HTTP first

`[http_first] enabled = true` (the default) reads a page over plain HTTP when its host has
earned it (`engine/http_first/`). A browser read takes seconds and a plain response a fraction
of one, but nothing in one response separates a whole page from a shell; a host's record does.

**Which reads.** Ordinary HTML reads exclude files, adapters, copies, glances, crawls and evals. A window-only glance may try plain HTML for a quarter of the remaining time.
It uses a publication or update day that agrees with publisher markup and otherwise renders. Both paths require a host that permits retries,
no option that needs rendering, no pass, and `browser_http` omitted (`false` forces Chrome).

**Trust.** On an untrusted host the browser reading is the reply, and a background request
compares the plain reading with it. An agreement of 0.95 (`controller.EARN`) adds one to the
host's run; `agreements` (3) in a row make it trusted. Every `spot_check_every`-th (10) plain
read is checked in the browser, and under 0.9 (`KEEP`) the host loses trust. Agreement is the
smaller of recall and precision on four-word runs. The thresholds come from a calibration on
the eval's HTML cases (`evals/tools/http_first_calibrate.py`) and a replay over stored reads.
A plain request with no response (a timeout, a failed connection) or with a page over the size
limit compares nothing (`checks.unanswered`): the agreements so far stay. Counted as
disagreements, the timeouts of one busy minute kept a large encyclopedia and a filings site on
Chrome for the rest of a run (2026-12-21).

**Trusted host.** The plain request goes through `DirectClient` (admission, pacing, the
private-network guard, 4 MiB, no cookies) in `timeout_s` (5). It must be a 200 HTML answer on
the same host with no rate limit, challenge or refresh, extracting `ok` with 50 words. A host and its `www.`
twin are the same host here, in a comparison and in a rescue (`record.same_site_host`), the record stays under
the asked name, and any other subdomain or site is refused. An
unfilled value (`NaN`, `undefined`) or a shop template (`http_first/shell.py`) sends it to
Chrome and resets the host; any failure goes to Chrome as if HTTP was never tried. A host that
did not answer loses its trust, so its next reads do not wait too, and one agreeing comparison
restores it; a page over the size limit leaves the trust alone. The reply
says "Read over plain HTTP, not rendered in Chrome" (`meta.html_source="http_first"`). A host
refusing plain requests is skipped for ten minutes (`http_first/refusals.py`). The record is
a table in the cache database (`http_first_hosts`). The plain response is parsed with lxml
into a layout-free `PageSnapshot` and read by the same `from_snapshot`.

**Style sheets.** A plain response has no computed style, so a block that a linked sheet hides
was kept: on one large encyclopedia the hidden categories, a "retrieved from" footer and
coordinate downloads, which put its agreement with the browser below 0.95 so that the host never
earned plain HTTP. The plain read therefore applies the page's own style sheets: up to 4 same-host
screen sheets linked in the head (`extract.stylesheet_links`), each fetched once per daemon
by a background comparison, which no one waits for, through the same client, address rules and
pacing as the page (`http_first/sheets.py`); a read someone waits for applies only the sheets
already fetched, since a sheet shares the host's pacing with its pages and held the page behind
it (in a replay of 308 real tool calls, plain reads waited 17 s for pacing against 3 s). A sheet
gets at most 2 s, 1 MiB and a quarter of the time left, and no request when that is under half a
second. A sheet that fails (or is not CSS) only leaves its rules out and is not asked for again
for 5 minutes; the texts are kept in a table of 256. Rules with a single class and
`display: none` (and Bootstrap's `d-none` utilities) hide a node page-wide, not only inside table
cells, and a bare `screen` or `all` media query holds (`http_first/cell_variants.py`). A class that a compound rule can show (an open accordion's `.collapse.in`, a
script's mark such as `.js .x`) is not hidden, since the plain read cannot know the state; the
page's own `<style>` blocks get the 2-million-character budget first and linked sheets the rest.
Two MediaWiki classes are hidden without any sheet, since the platform's own styles always hide
them from a visitor who has not asked for them: `mw-hidden-cats-hidden` (maintenance categories)
and `printfooter` (the "Retrieved from" line). A first read of a wiki, which has no sheet yet,
otherwise reads them as the page's text. On 20
pages compared with their browser readings, those agreeing at 0.95 or more went from 14 to 17
(no page lost text it had);
comparisons by a daemon on 24 pages scored 0.968 or more.

#### Read from the first response

A first read of an untrusted host may still end early. When the response Chrome received for the page
(`browser/main_response.py`; no request of hearth's own) names a system that sends its whole text at once
(Javadoc, rustdoc, Docutils, Sphinx, or MediaWiki in Wikimedia's own `wmf` build) and holds no timeline,
chart, linked drawing or frame of its own (`http_first/whole_systems.py`), it is read like a plain response,
under the same checks. The reading is the reply and the tab is given up (`first_response.py`,
`meta.html_source="browser_response"`); any other page renders on, never held back. The comparison follows as
always, so the host can earn trust. The declaration is the markup's, never the address's: another wiki's own
scripts can fill values in. A page of these systems, or of any wiki, that does hold such a drawing or frame
is rendered on a trusted host too. Text that scripts fold away can be in the reading. Glances, `evidence` pages, crawls
and reads that need rendering do not take this path.

#### Rescue

`[http_rescue] after_s` (8; 0 off) answers a page Chrome cannot finish in time with its plain
reading (`http_first/rescue.py`). Timed-out pages often pass the plain checks, blocked pages
rarely, so only timeouts are rescued. When the browser read on an untrusted host has run
`after_s` (or 40% of its time), the page is also asked over plain HTTP. A batch page's
time stops while it waits for its host or a tab, so a page still in line is not asked. If Chrome then times
out, a passing plain reading is the reply (`http_rescue`, warning `browser_timeout`). At the read deadline, pending browser cleanup can finish after the reply; at the cleanup limit it is joined. A finished reading is the reply even when the deadline interrupts what follows it, such as a slow cache write.

### Browser recovery

After a detected check, the URL is retried once in a separate Chrome with automation markers
off. On by default for single reads and `scrape_top` after a held-out study
([2026-11-20](evals/browser-recovery-2026-11-20.md)); never in crawls, glances or `evidence`
reads. For ten minutes a failed recovery answers repeats of that address with the same selector. A sibling gets an ordinary read. Success clears the record and another refusal skips recovery. `fresh` retries once the server’s pause ends. A recovery that clears the check and then lands on the site's home or error page (`home_redirect`, `error_redirect`) replaces the check as the answer: the check no longer describes the address. [BROWSER_RECOVERY.md](BROWSER_RECOVERY.md) has the guards and configuration.

### Naming the person's own Chrome

Some sites refuse hearth's browser and open in the person's: of 60 shop questions Playwright read 12 with
its own browser and 44 through a person's Chrome (benchmark 3), and a new user never heard of
`hearth browser access on`. A single scrape, a batch and named `evidence` pages therefore end with one
line for the person (`connected_browser/offer.py`, `output/document/own_chrome.py`) when all of this holds:

- `after_check.refused_here`: `http_403`, `refusal_page`, `akamai`, HTTP 418, a check a person can pass, `not_rendered`, or
  an almost empty `ok` page (`engine/detect/held_back.py`: under 50 words, and titled as a refusal, without
  its loaded content, or with none of the three or more words its address names). Not a missing page, an
  outage, a rate limit, a login wall or a page that says why it is short.
- The person has not decided: no `[connected_any_site] enabled` in the settings either way, no listed site,
  no `allow_mcp` set (over MCP), no bridge staged. `hearth browser access off` writes `enabled = false`.
- The site is neither protected nor kept from Chrome or from retries by a host rule, and a Chrome data
  directory exists on macOS or Linux.
- The session has not heard of the site; a command names no session and hears again after 30 minutes. A
  reply names it once, whatever number of pages was refused.

The mark is added to the finished document, never cached. No tool turns this on, and the line tells the agent
to leave it to the person. What it promises holds: in any-site mode the same results are read through Chrome.

### Explicit connected browser

`--browser connected` reads one page through the user's own Chrome profile in an inactive tab
hearth opens and closes. Always: a grant and host admission per navigation, no form, the
account holder's details withheld before anything reads the page
(`connected_browser/identity.py`), nothing cached, a check in the tab given 8 s
(`checks.CHECK_CLEARS_S`), or 15 s after a click (`service.CLICK_CLEARS_S`). With
`[connected_browser] click_checks` on (the default), a Cloudflare check's checkbox is clicked
once in that tab with a trusted mouse event: the extension allows the challenges.cloudflare.com
frame for that read only, and the page the check leads to is captured. The extension reports a
click it made (`check_clicked`) when the read asked for it (`click_report`), so
`connected_browser/clicks.py` counts clicks, not requests for one. An address that answers with
a file hearth reads (PDF, office, data, text) is read too (`connected_browser/files.py`): when the
read asks (`files`), the extension takes the body at the response stage
(`Fetch.takeResponseBodyAsStream`), so Chrome neither shows nor downloads it, and sends it in
parts of 1 MB, at most 64 MB (5 MB for text). The direct reader reads it from memory. Its
`RawResource` is `private`: it refuses to be saved, no cache or picture may hold it, and the PDF
parser gets it through a pipe instead of a scratch folder. For an explicit read, an
opt-in in the extension lets the
person open the original URL in a separate normal tab after a same-origin Cloudflare
check persists. Only the person operates that tab. Closing it requests one new GET
in the reader tab with the usual grant, admission and pacing checks, still within
the original deadline. The extension never captures the person's tab. A second check
ends the read as blocked. Sites the user lists for a login or check fallback are tried with
the profile before the recovery browser, because the public readers fail there.

The Chrome Web Store has version 1.6.0 of the extension, which asks for all sites at run time.
The package built now (1.7.0, `connected_browser/package.py`)
is one file for every computer: the fixed native host `com.hearth.reader`, the store's ID
beside the folder install's (`protocol.STORE_EXTENSION_ID`), no
build number and so no self-update, and all sites as `host_permissions`, asked in Chrome's
install warning. The folder copy keeps them optional until any-site mode. Chrome refuses to remove
such a permission, so "Only sites I choose" is a flag in `chrome.storage.local`
(`sitesChosen`): while it is set the worker reports `all_hosts: false`, cancels a running
any-site read and admits only the person's own list. The folder copy in any-site mode uses the
same flag and forgets it when that mode ends. Any-site reads still need hearth's own setting too.

The worker tells the extension's window its situation (`extension/situation.js`); the window only
draws it. `connecting` is true from opening a native port until hearth's session message, so the
window does not say ready before hearth answered. `problem` is `missing` when Chrome started no
host (none registered under the name, or the registration does not list this extension), `silent`
when a host ran and ended without hearth's answer, `update_hearth`, `update_extension`, `idle`, or
`stuck` when a read's tab could not be closed. The window's `look` message connects at once unless
the person paused or an attempt or reconnect is under way, and answers when the host has, or after
3 s. Each finished read leaves `lastAttempt` (host, time, outcome) in `storage.session`. An outcome
`not_allowed` also keeps the refused `origin` (never a path), which after a redirect is not the one
asked for (then `asked` holds that one's host), when the worker knows it; `blocked` means hearth's
own protected list. A site that was never allowed is refused by the daemon before any tab opens. For
a read an agent or person asked for, the daemon then sends `not_allowed` with the origin, so the
window can name the site and offer to allow it. The badge
`!` means only that a check waits for the person. The store copy opens `popup.html?welcome` in a
tab after its first install.

Chrome reconnects by itself after a start of the daemon, but not at once. A page refused within
10 s of the start therefore waits for it (`connected_browser/arrival.py`), only while Chrome runs
with the extension staged, connects without a click and is not paused, and never past the read's
deadline less the time a connected read needs. The native host looks for the daemon every 2 s at
most. A local page read just after a start came through a real Chrome 5 of 5 times with that pause
and 2 of 5 with the earlier one of up to 15 s; Chrome was back before the refusal each time, so the
wait itself is tested only with a simulated Chrome. Nine public pages gained nothing (2026-12-24).

In any-site mode only, a successful connected retry after a public visitor check or
bare 403 teaches a preference for that exact origin. A connection keeps at most 256
preferences in memory for 30 minutes from the paired result. An eligible single auto
scrape can use that profile before public rendering. Current policy, extension grants,
pacing and automatic limits still apply. A failed preferred read drops the preference
and leaves the remaining budget for the public path. A rate limit stops the request.
A public refusal cached for one URL can trigger another connected read on a later call.
It cannot answer for another URL based on an earlier connected refusal.
[CONNECTED_BROWSER.md](CONNECTED_BROWSER.md) describes the controls.

### Copies

After the connected read and before the paid fallback (`engine/archive/`):

| Route | Runs when | Identity | Source |
|---|---|---|---|
| Open copy | `blocked` on a publisher URL carrying a DOI | The DOI, as OpenAlex records it | OpenAlex's open locations, arXiv first |
| Archived copy | `blocked`, `not_found`, a host that no longer resolves, a server that answers HTTP 5xx | The URL: its latest HTTP 200 capture | The Internet Archive |

Identity is never matched by quoted text: that picked the wrong page in most cases tried. The
copy is read through the ladder and labelled (`archived_copy` or `open_copy`, a `Read
instead:` line, the capture date or DOI). A blocked page, or one whose server fails, takes a capture at most 730 days old, except a verification widget or a verification-only screen, which ends the read.
On by default; never in crawls, evals or glances, and not for rate limits, login or consent
walls. A URL goes to OpenAlex or the archive only under the paid fallback's disclosure rule.
Common Crawl was evaluated and not built: its index failed or missed on every case tried.

While the recovery browser waits for a check, the copy is already looked for (`engine/archive/beside.py`).
The live page stays the answer whenever the recovery reads it, also with a copy in hand: 73 recoveries in
the logs that read the page took 11.1 s at the median (3.6 to 15.6 s), those that did not 11.5 s, so the seconds
name no moment to give up. A copy its HTML cannot answer waits for the recovery to end before Chrome
opens it. The search has its own clock, its two lookups have 8 s each instead of 5, and it is dropped when
the recovery ends with a page, a rate limit or another verdict, or when the host's rules changed meanwhile.
A search the archive's index or its copy did not answer (no connection, an error, too slow) says nothing about
a copy and is made again after the recovery, as if it had begun only then: without that, three copies of 12
pages were missed in a live run (2026-12-26). An index that names no capture is not asked again.
Of 12 refused pages traced on 2026-12-26, 11 waited 8 s for a check that did not pass and the copy then took
1.9 to 5.8 s more; one that had to be rendered ran into the read's deadline. The price: a page the recovery
does read has been named to the archive too.

An archived copy is opened by asking the archive for its HTML alone, over plain HTTP
(`HTTPFirst.stored_copy`, `meta.html_source="http_copy"`). The reading must pass the checks of HTTP
first; no record of agreeing readings is asked for or kept, because the archive's answer for one stored
page says nothing about the next. A reading that does not pass is rendered in Chrome, which then loads
no pictures, fonts or recordings and none of the ads and trackers stored with the page
(`text_only`, `AdBlock`). The reason: every request to the archive waits in its queue, 3.3 s at the
median by its own `server-timing` header against 1.0 s of work, and Chrome sent 55 requests for a copy at
the median, a quarter of the answers HTTP 503. On 35 copies opened both ways in turn, Chrome alone took
25.1 s at the median and gave no copy of 4; this way took 2.7 s (5.8 s when the archive had not just served
the page) and gave all 35 (2026-12-25). After about 200 requests in 90 s the archive refused every
connection for a minute or two, so a few rendered copies also cost the next ones.

The archive's availability API is asked first. When it names no copy, fails or has not answered
within a second, its index, the CDX server, is asked once beside it; the first to name a copy counts,
and each has 5 s, inside the same deadline. One after the other, with 10 s each, they held a refused
shop page without a copy 5.2 s where the API alone had held it 1.8 s (2026-12-25). Of 22 pages with a
copy, asked three times each, the API said "no copy" 6 times, said so again 2 and 5 s later, and
refused once; the index named the copy all 66 times (2026-12-25). The index gets one question at a
time, a second apart: of nine asked three at a time, six were refused with HTTP 429, and a pause the
archive asks for would also hold the copies, which come from the same host.

A page its own site answers with 404 or 410 does not hold up the pages read beside it. An
`evidence` call looks for no copy of it: of about 90 such pages one came back as one, no answer
rested on it, and each held its call 6 s at the median. A batch looks for one while another of its
pages is still being read; when
only such searches are left and a live page was read, it replies (`daemon/batch.py`,
`_CopySearches`). In 630 recorded batches 17 of 241 missing pages came back as a copy, 8 to 35 s
into the call, and no answer rested on one this rule gives up (2026-12-23). The reply says that
`scrape` of the address looks for a copy (`copy_not_awaited`); that note is not cached. A batch
with no live page, one written to files and a page read alone wait as before.

A page its site refuses for good (`blocked`, not a rate limit) holds an `evidence` call the same
way only while another of its pages is still being read: once only copy searches are left and a
page was read, the call replies without them (`read_set.py`, `_leave_copy_searches`). In 2,306
recorded `evidence` calls about 185 refused page reads brought 2 archived copies, both of one
page, and no answer held a figure found only in them (2026-12-23). The reply says `blocked` as it
did, and `scrape` of the address still looks for a copy. A batch waits for a blocked page's copy.

### Video tier

One admitted request per video; yt-dlp reads metadata and one caption track, never media,
preferring the creator's captions over automatic ones. Output: title, a facts line, the
description, chapters as sections, and transcript paragraphs that start with a linked
timestamp, with a `[mm:ss]` at least every 10 s. No captions is `ok` with `no_transcript`.
yt-dlp runs in a child process that imports only the standard library, the transcript parser and
yt-dlp (`video/worker.py`). Its first attempt has no JavaScript runtime and skips YouTube's HLS
and DASH manifests, which serve media addresses. An error, or a YouTube video with no track (some
captions are listed in those manifests alone), is asked once more with the full settings, whose
result or error counts; a rate limit or bot check is not asked again.

### Browser tier

Chrome is launched hidden (`open -g -j`) with a throwaway profile, `--enable-automation` and its balanced
HTTPS-first mode off, which otherwise blocked http addresses after upgrading them itself.
Pages are opened as background targets so Chrome never takes focus.
Playwright marks each script it runs as a person's gesture, after which Chrome lets the page open pop-ups for five
seconds, and on macOS a pop-up brings Chrome to the front. Readers therefore run their scripts through
`engine/browser/page_script.py`, which gives no gesture, so Chrome's own pop-up blocker refuses. Frames keep the screen's rate:
with `--disable-frame-rate-limit`, a page with one small animation drew about 18,000 a second and
took 3 processor cores for as long as it was open, against 0.2 (2026-12-21). A read that waits for
two frames after a scroll step also has a timer, for a window that gets no frames.

Linux cannot start an application hidden. There each Chrome gets a screen of its own in memory,
an Xvfb on a random number behind a random key (`system/virtual_display.py`), which exits with it.
The window never reaches the person's desktop, X11 or Wayland. Without Xvfb, Chrome runs
headless and `hearth doctor` names the package. hearth takes an installed Google Chrome, then the
distribution's Chromium, then Playwright's: Ubuntu's AppArmor rules allow the sandbox to the first
two only. `browser.sandbox = false` turns Chrome's sandbox off, for containers that refuse it; a
refusal is reported as `browser_sandbox` and never answered by dropping the sandbox silently.

Windows uses headless Chrome, then Edge, then Chromium. Chrome quits after `browser.idle_close_s` (120) idle; `browser.max_tabs` is 8.

### Ad hosts

`[ad_blocking] enabled = true` refuses requests to a hand-written list of 334 ad and tracker
hosts inside the reader's request interception (`engine/browser/ad_hosts.py`). Ad-heavy pages were
the largest cause of slow and timed-out reads. A resolver flag would miss proxied routes and
could neither exempt the page nor count. `ad_hosts.NEVER_LISTED` keeps CDNs, comments,
embeds, logins, consent managers, bot checks and paywall meters loading, so walls are still
seen. A thin page asking for its ads back is read once more with them (`engine/browser/ad_notice.py`).

### Unlock and passes

`hearth unlock <url>` opens an ordinary Chrome window for a person to pass a check, including
a slider or puzzle (`verification_widget`). Hearth does not drive this window (`unlock/plain_window.py`).
On Linux it opens on the desktop named in the environment or, when the daemon was started without
one, by the person's systemd (`system/desktop.py`).
The cookies the site sets are stored in `$HEARTH_HOME/passes.json` (mode 0600) and added
to that site's fresh contexts on the direct route until the check cookie expires; a read that
meets the check again removes the pass. Values never reach a document, the cache or a log.

An agent opens the same window with the `unlock` tool (`daemon/unlock_tool.py`,
`unlock/agent.py`). On 2026-12-10 agents met Cloudflare checks on three sites, were told to ask
the user to run `hearth unlock`, and reported the pages blocked; the same unlock, run by hand,
read all three. The tool reads the page fresh with the ordinary reader alone (no recovery, no
paid fallback) and opens the window only for a check hearth detected that a person can pass:
the passable kinds, a consent wall, or an archived copy of such a check. A misjudged page stays
the person's own `hearth unlock`. The daemon opens the window, posts a notification with a sound
(`unlock.notify`), and keeps the window for up to `unlock.timeout_s` (600 s) while the agent's
calls come and go: a call waits about 75 s (110 s in all, inside the client's 130 s), then
says the window is still open and asks for another call with the same URL. Once the window ends
the daemon stores the pass, reads the page again and returns it, or says what happened: closed
before the site set a cookie, nobody passed in time, or the reader met the check again, in which
case the pass is removed and the reply tells the agent not to call `unlock` again. One window at
a time per home: a call for another site, or a terminal `hearth unlock` in progress, is refused.
The daemon does not exit idle while the window is open.

### Settle

An empty result remains provisional while a data GET from the main frame is pending, including
a request to another origin allowed by policy. On an otherwise quiet page, a request
to another origin alone holds the read for up to 2.5 seconds. An empty result still waiting
for data carries an incomplete warning. A plain response showing an empty result beside an executable script needs a
browser check. Matching empty results in that case cannot teach Hearth to trust plain HTML.
In main-content mode, a progress indicator in an aside or other page margin stops holding up the
read once the body outside the margins has 500 readable characters. A busy main region, a
short body and a request for the full page keep their wait.

Sample text length every 100 ms by default (250 ms during a check). Once loaded or after 2.5 s,
three samples within 1% suffice for quiet text, or two around a scroll. A rewriting number keeps the read pending. If the counter remains unresolved, the reader marks it and names it in a warning.
Skeletons, loading placeholders (the word for "loading" in 13 languages, alone or after the site's name), spinners and an empty live list keep sampling for up to 8 s. So does a page that shows little text and whose own short line asks the reader to wait ("please wait", "wait a few seconds", and the same words in Ukrainian and Russian; `engine/extract/wait_notice.py`) or names what is being loaded ("Loading table data...", but not "Loading comments...", a widget below the text): a law page that draws "the text is being formatted, wait a few seconds" first was read as that notice. An interstitial is
waited for up to 15 s unless it is a certain refusal. A proof-of-work check page (Anubis, Cerberus) counts as one: a short page carrying a product's markers (`detect/check_page.py`) with no field, button or canvas to act on clears by itself, and the read waits as a person's browser does. One that asks for a click is not waited for. Then one scroll pass: at most 12 steps
and 4 s, two frames a step. Growth or a data request can add a 600 ms quiet wait. A POST without a body to another site (a tracker's) holds nothing. The reply warns when the last step added readable content, the step or time cap stopped the pass short of a growing page’s end, or a list is still loading. It counts observed items when possible. A glance (deep search, `evidence`)
cuts the waits to 2 s, skips the scroll and is not cached. Skipping the scroll on static-looking
pages was measured and not built: it lost content.

A full reading that ends `not_rendered` is looked at once more in the same tab
(`engine/browser/late_text.py`). Text can be still and the load event past while the page's own
request for its text is open: one page came back empty in four of ten reads, its text 0.3 s late, and
shops whose first document has no text and replaces itself were left at the end of the 2.5 s grace.
While the main frame has a data, script or document request open, or one was answered in the last
1.5 s, the reader waits for other text, then settles and captures again. The wait ends after 4 s in
all (`settle.max_s` once a new document is on its way) and before the deadline's reserve. A reading
of fewer than 50 words waits once, as long, for data the page has asked its own site for. hearth
requests nothing itself, so a refusal is not repeated. The page's own first document does not count
as an answer, so an empty page that asked for nothing is returned as before. One whose script or
data was just answered is held up to 1.5 s longer, and one whose request never ends about 4 s.
A glance does not wait.

The same holds for a reading that kept only the frame of a page: fewer than 50 words and less than
a quarter of what the page shows. One statistics page drew its frame in 3 s and its table 4 s later
and was read as 7 words (2026-12-26); caught earlier still it showed almost nothing, and its hidden
help texts were read. Both are read again once the shown text grew by 500 characters while the page
was busy, for up to `settle.max_s`; a short page whose words were all kept is not waited for.
The growth is measured from what the page showed just before the capture, because text can come
while the reading is made. The time a grown frame takes to be read again is not counted as waiting
(up to `settle.max_s` more): one such reading took 6.5 of the 8 s, and the table came 2.1 s after
the rest. When such a page or an empty one shows its text while a data request to its own site
is open, the reader waits up to 4 s for that data before it reads: a map page was read with its table and
without the panels and the list below it (746 of 1,036 words, 2026-12-26).

Things a page draws in pieces are put together right after the capture, on both browser routes.
A grid with frozen columns keeps them in a list of rows of their own: rows with the same
`aria-rowindex` are joined, their cells in the order of `aria-colindex`, and only when every row
then has the same columns (`engine/snapshot/split_grid.py`). CodeMirror 5 draws each line as a
`<pre>` of its own: the lines become one (`engine/snapshot/editor_lines.py`). Python reads such a
page, as it does one with restored rows. So it does a page with a word on a button: one followed at
once by a comma or a full stop, or the last of a list after a comma, becomes text
(`engine/snapshot/word_buttons.py`), as a journal's name and the authors of a paper do. The place on
the page decides it, on one line and no farther apart than a space.

A page that shows a CAPTCHA vendor's checkbox (reCAPTCHA, hCaptcha, Turnstile frames) and not one
word outside that frame is reported as `blocked` (`verification_widget`), not as a short `ok`
(`engine/detect/check_window.py`): one shop's own check page was read as 5 words (2026-12-25). Any
word of the page's own keeps it `ok`. hearth does not tick the box.

A full reading that ends `consent_wall` gets the same second look: the window's own text is still
and the page loaded while the page behind it is empty, and one forum's thread came 1-2 s after the
reading (2026-12-25). Here the reader waits until the page is quiet, not for the first change of
text, which can be the page's empty frame; after the 4 s it reads once more what the page holds.
Nothing is clicked. A page that holds nothing but the window stays `consent_wall`; it costs up to
about 4 s more while its requests are busy. Any authored text outside headers, menus and footers,
even a few lines, is the reading.

After the scroll pass, prose still at opacity 0 is given a second chance
(`engine/browser/unrevealed.py`). Many sites hold each block of an article invisible and fade it in
once, when an observer reports it in part of the window; the pass moves a whole window at a time and
can outrun that, and whole sections were then left out as hidden text. Each such block in the text's
flow (80 characters or more, not laid over the page, not in a button, menu or dialog) is brought into
view for up to 0.5 s, 3 s in all, two blocks without an answer ending it. Only what the page then
shows is read: text it keeps invisible stays out. Pages with no such text when the pass starts are not
looked at again.

Text behind a click on an item's name is read after the first capture (`engine/browser/closed_items.py`,
`open_items.py`). Many reference generators hide the text of each function until its row is clicked and
say so nowhere in the markup. Items are looked for in the capture by shape: three or more built alike,
each with a visible name of its own and a hidden block of its own text right after it, outside menus,
links and forms, and not already read as a panel. That shape also fits layout variants, hover cards and
text planted for an agent, so it is never enough. The names are clicked, two first and the rest only if
one of these opened, with at most 400 clicks and 3 s; what is then on the screen is read from a second
capture, and a block that stays hidden stays out. Where a page shows one item at a time, each is held open
after it has stayed open for two frames. A click cannot send anything or lead away: from the first one until
the tab closes, navigations are cancelled, `window.open`, `alert`, `confirm`, `prompt`, `print`, `showModal`,
form sending and `sendBeacon` do nothing, and every request but GET and HEAD is refused
(`BrowserFetch.reads_only`). The clicks are the last thing the tab is asked for, on the elements the capture
named; a page that opened a WebSocket or whose table gave more rows is not clicked. The first capture stands when the page moved, answered with a dialog or no longer
shows every word it had shown, short control labels aside, or when
the second capture takes three times as long as the first; half of the time left stays for the reading. A socket held by a page's Web Worker is not seen, so a click there could still send a message on it. Items
inside a shadow root are not clicked, only named. This is not a page action for the caller (section 3):
nothing is chosen or typed. A page read with a kept sign-in or check, or in the reader's own Chrome, is
never clicked; there `closed_items_unread` names the items. Where time ran out the line starts with `incomplete:`, so that
the reading is not kept as the whole page. The same line reports
three or more equal buttons that only say "show" or "expand", whose text the page has not loaded.

On a Mac, Hearth's own DevTools sessions use a second connection to its Chrome
(`engine/snapshot/direct_line.py`). Playwright's passes every message through its Node.js driver and
hands them to Python one at a time: six heavy pages made 52,000 messages, and an answer the page gave
within 4 ms was known 88 ms later on average. The second connection also has Chrome hold every new
tab, so pop-ups are closed before they ask for anything, and Playwright's own pause of each request,
which the proxy's password needs, no longer goes through Python. No read waits for the connection to
open. When it breaks, or answers nothing for about 5 s, its tabs are closed and their reads start once
more through Playwright. A read that ends does not wait for the connection to let its session go.
Headless, on Linux and on Windows Chrome is started over a pipe and has no port, and a person's own
Chrome is never reached this way: there everything goes through Playwright.

### PageSnapshot

`DOMSnapshot.captureSnapshot` with computed `display, visibility, opacity, position,
font-size, font-weight, white-space` and DOM rects, decoded into frozen `Node(tag, attrs,
text, rect, styles, children, shadow_root, frame_url, input_value)`; `rect` is `None` for a
node with no layout box. It records URL, status, headers, title and capture time, and is
stored as zstd JSON. The reply is read from Playwright's implementation object
(`engine/snapshot/cdp_reply.py`): the public method rebuilt it on the event loop and stalled the daemon.

What a control holds now outranks the markup that set its default. Where the reply carries the `inputChecked` and `optionSelected` columns (Chrome always sends them, empty when nothing is checked), a checkbox or radio is checked, and an option selected, only if the column says so, in every document and frame: a script may have cleared a box the page loaded checked. A snapshot with no such column, such as markup read over plain HTTP, keeps the attributes. An input with no live reading keeps its `value` attribute; one read as empty is empty. `open` and `hidden` are reflected attributes, so the snapshot already holds the live ones.

### Distill

`PageSnapshot` to `ContentTree`; `mode="full"` skips steps 3 to 7.
1. Keep the text of table cells and of disclosure buttons that hold a heading or link. Keep the visible `<time>` elements of a button, or a button whose whole text is one full date, outside date pickers and calendars (`engine/extract/button_dates.py`): a post's timestamp is often a button. A `<button>` that holds an entry of a list is read as a block (`engine/extract/content_buttons.py`): its shown text makes a heading and a further line, or three lines of 60 characters together (a button that shows a state or is one choice of several, such as a filter, a tab or a plan, needs the three lines), it opens no panel or menu (`aria-expanded`, `aria-haspopup`), and it stands outside code, pickers, feedback forms, navigation, menus, dialogs and consent panels. Drop other controls.
2. Keep labelled panels in document order. An empty tab can use uniquely matching served component data. Name unread content tabs with their supplied addresses; omit disabled steps and switches between views of the same result.
   A table whose other rows are hidden behind a visible disclosure control keeps those rows (`engine/snapshot/collapsed_tables.py`): the control is `aria-expanded="false"`, a button or link, in the table's caption or first visible row, with no `aria-controls` that points outside the table, and every other row is hidden. The control's own label ("show") is dropped so it is not glued to the caption; a control that is the caption keeps its words. Tables inside navigation, menus, dialogs, consent panels and navigation boxes stay closed, and hidden rows with no such control stay hidden. A rendered read had lost these rows, and the same page read over plain HTTP, without the site's script, had them. A folded panel is also taken from the box right after a control with `aria-expanded="false"` that names none (`collapsed_panels.py`): it has no box, or no height and text that is hidden or faded out. A list of links there is a menu and stays out. A heading's link or button with `data-toggle="collapse"` (or `data-bs-toggle`) and no ARIA state names its panel by `data-target` or `href`; the panel is read when that names exactly one closed element that is not a navigation bar.
3. Score blocks for boilerplate: landmarks, fixed position, geometry, link density, hints. An aside that holds the main region is a wrapper left open, not a sidebar; one right under the title of the main region that lists the versions a thing runs on is a part of the page, and any other there can be a promotion or a cookie banner. A box inside a heading is never placed at an edge, and the bottom of the page is the lowest edge of what holds the box: a page that scrolls inside a container is only as tall as the window by its own account. A table of links at the edge of the page is a side menu only when the page draws text beside it, and one whose first row names two or more columns is never a top or bottom bar (`engine/extract/edge_tables.py`): on a page without a stylesheet every table is as narrow as its text, and a catalogue of 220 linked rows was read as 11 words. A box in the page's flow that holds at least nine tenths of its text is the page, whatever its name says. Three or more equal columns side by side that run past the right edge, one of them at least half a screen high, are a board, and its columns at the edges are not side matter.
4. On articles, remove other-story lists and menus (`engine/extract/story_lists.py`; not on archive pages, nor lists twelve times longer than the text beside them, nor priced items or names shorter than a headline, nor a table whose first row names two or more columns, nor the block around it, nor a list between two paragraphs of seven words or more without links, the first ending in a colon, when fewer than three of its links have five words); everywhere,
   side lists of same-site titles (`engine/extract/side_lists.py`).
5. Remove appended pages (`engine/extract/appended_pages.py`); choose a main container only if it
   holds 55% of the text; a main region that is a grid of cards also keeps the prose blocks outside it (`engine/extract/outside_main.py`). A reference page that marks no main region keeps the head before the chosen block: the block that holds the qualified name of what it documents (`Basin.Alder`, outside a link, at least half of the last part of the address), then what describes it up to the next heading: blocks without links and forms, or with code. Ordinary titles do not count: among 187 lines that a rule for any title added to 61 ordinary pages, about one in seven was furniture, and a logo or a related story could be taken for the title. Recall over precision: losing comments is worse than a stray link.
6. Remove publisher controls outside the story, pre-title menus and empty search forms around titled prose, and trailing footer link blocks. Short document navigation follows the text. Inside the main text, drop link lists named as a menu (not one with prices, beside running text, or holding half the page) and small boxes named as a footer, a share row or the signature of a post or message (not `sig-name`, `member-signature`: documentation names functions so) (`engine/extract/page_controls.py`). A reference names an entry after its method or parameter, and that name says nothing about what the box is for (`engine/extract/article_body.py`). So here, for menus and for the hints of step 3, a word of a class or id does not count when the text writes it as a call, `share(depth)` (`site_names`). A parameter without a signature ("share boolean") still goes.
7. On an article, remove what follows its body (`engine/extract/article_tail.py`). The body is the container the page names (`itemprop=articleBody`, a class such as `post-body`), else the page's one `<article>` with text when it holds the headline and two thirds of the running text: an infinite-scroll template keeps an empty `<article>` after the story for the next one, and the site's modules sit behind it. Comments, notes and paywall text after the body stay. Then drop blocks of off-site links that advertise: two or more links that leave the site, each marked `rel=sponsored` or carrying this page's own address in the link address (a click-through network), with at most eight other words, after at least 300 characters of running text (`engine/extract/promoted_links.py`). Drop later exact copies of a block of 8 words or more, keeping code, tables, headings, a line or list under another heading, a line in two different items of a list, and a line that stands three or more times side by side (`engine/extract/repeated_blocks.py`). Detection counts the dropped copies: a page is judged by all it showed.
8. Warn below a quarter of visible text retained (`distill_low_confidence`), counting the text without the blanks around it (`engine/extract/page_share.py`: a plain HTTP reading has no layout, so the indentation between tags used to count as shown text), unless 300 characters of running text were kept and at least 60% of what was dropped is link text: a short story among menus and lists of other stories is whole, and what went is not prose. A page whose dropped text is prose keeps the warning. Empty and title-only text reads are `not_rendered`; unfilled value fields are marked incomplete.
9. A reading that detection passed as `ok` is read again with the page's `<noscript>` text, else with text a script would reveal (opacity 0, `visibility:hidden`, a streamed segment's hidden holder), and kept only if it has 60 words and five times as many: eight times when the first reading has over 20 words, and then a third of the added words must be paragraphs of 15 words or more (`engine/extract/hidden_text.py`). Detection runs on the new text as well. The reply says `hidden_text`. `display:none` is never revealed; a page whose hidden text is not many times its visible text keeps it out. A plain HTTP reading of hidden text still goes to the browser.

### Markdown

ATX headings, ordered lists numbered as HTML numbers them (`engine/extract/list_numbers.py`), absolute links without tracking parameters (a `scrape` or `batch_scrape` reply writes some of them shorter, section 8, Links in replies), code with its whitespace and no
gutters, GFM tables with their captions and cell boundaries, marked mathematical scripts and references, plain typographic text, TeX equations and `Diagram text:` lines from labelled
SVGs and alternative text for images, with distinct hover titles for figures. Spaces go between touching inline items
(`engine/extract/inline_text.py`). Unread content images have a count and bounded address/alt list; `images=true` includes inline images.

An `<ol>` counts from `start` (from its item count, downward, with `reversed`), and each `<li value>` resets the count. A list that Markdown would number the same way, from its first number up by one, is a Markdown list. Any other (a countdown, a skipped number, `type="a"` or Roman) is a bullet list whose items begin with the page's own label, `- 3\. Cedar`, because a renderer numbers a list from its first item and would otherwise show 3, 4, 5.

A formula a page leaves as raw TeX (`\(..\)`, `\[..\]`, `$$..$$`, a `\begin{..}` equation, or `$..$` whose inside is
clearly TeX) is written as `$..$` or a `$$` block with the inside untouched (`engine/extract/markdown_tex.py`); a price
stays text. MathML without TeX of its own is written as TeX (`engine/extract/mathml_tex.py`), and one element it does
not know keeps the plain reading of the whole formula. A formula drawn with no text or
MathML of its own (an `mjx-container`) is read from the hidden `<math>` beside it, at the drawing's place
(`engine/extract/drawn_math.py`).

A JSON document or markup source of 2,000 characters or more in one visible text node, outside code, is one line that
says what it was, its length and that mode full keeps it (`engine/extract/data_dumps.py`). A page that is only that
document keeps it.

A visible `<time>` whose text shows no year ("Nov 9", "3d", "2 hours ago") is followed by the day its
`datetime` states, as written and in the page's own zone: `Nov 9 (2026-11-09)`
(`engine/extract/time_dates.py`). Not added when the text has its year, is a clock or a day number,
when `datetime` is a duration, a clock or no day, inside code, or a second time for one element.

### The page read in Rust

`rust/core` is a port of the steps from a parsed page to its `Document`: tree, distill, Markdown, tables, facts,
products and places. It is on by default (`[reading] core = "rust"`); `core = "python"` keeps Python. The daemon
uses the library that hearth's own wheel for the system holds beside `engine/core.py`, the only module that calls it.
One package means that the library always fits the Python code beside it. An installation from source and the wheel for
any system hold none. Then, or when the library does not load or its interface number does not fit, Python reads every
page and the daemon log says so once. Each Python from 3.12 to 3.15 has its own version of Unicode's letter tables; the library
has those of 3.13, and its read was compared with each. It refuses a Python whose tables were not compared. A limit in
`requires-python` would not keep such a Python out: uv ignores upper limits there.

Python stays the reference. Rust answers for a whole page or not at all: a page it does not know (a control character,
a tree changed after its capture, a product page of the connected browser, a page with a hook) goes to Python from the
start. A fault, or a reply that is no document, does the same and is logged without text of the page. `hearth stats`
counts what became of the pages. `"compare"` reads each page both ways, answers with Python's and counts the fields
that differ; it is for measuring. The call holds no interpreter lock, so other requests go on beside a long page.

A change of the Python read needs the same change in `rust/core`; `rust/README.md` has the rules and the checks.

### Repository homepages

A GitHub homepage is read from the page's own embedded data (`engine/adapters/github_repo.py`), not
the 60-an-hour API: facts, the README, then the top-level names. Folders read the same way
(`engine/adapters/github_tree.py`); `/blob/` is the adapter's.

### Product pages

A product page starts with the shop's own facts. A schema.org `Product` must describe the
main item; a conflicting displayed price shows both (`product_price_mismatch`); nothing is
added up and no cheapest seller is picked. Without declared data, one amount in the item's
own block is printed as written (`engine/extract/product/text_price.py`). Shopping reads cache 60 s.

#### The reader's own place

On catalog shop pages (`shops.toml`) the store or ZIP the shop chose for the reader is
replaced before reading ("[the reader's own store is withheld]"; `engine/extract/place/own.py`),
because a reply travels into an agent's context. A redirect to the site's home or own error
page is `not_found` (`home_redirect`, `error_redirect`). So is an address whose path names a DOI
when it ends on a front page (one path segment at most, any host) that nowhere carries that DOI
in its text, metadata or links: a publisher's old platform sent such addresses to a journal's
front page and the read came back `ok` (`engine/detect/landing.py`). A deeper page, or one that
prints or links the DOI, stays a reading.

### Place pages

A page whose schema.org data describes a business or civic place starts with its facts:
name, address, phone, hours, closures quoted first (`engine/extract/place/facts.py`). No real name
and address or phone, no block. An unsearched store locator says so (`empty_search_app`).

### Job posting pages

A single posting starts with its facts, each line from a named source, nothing estimated
(`engine/extract/posting/facts.py`); an expired posting says so. A board front page that lists more
jobs than were read says so (`board_list_not_read`).

### Dates

`published_time` and `modified_time` come from JSON-LD, then meta tags, then microdata
(`engine/extract/page_dates.py`). Zoneless times are never assumed UTC. `Last-Modified` stays apart
(`http_last_modified`): site rebuilds send it for every page. Headers, evidence and search use the same dates in both modes, including the rendered title’s byline, the document’s own labelled fields and version-matched release notes. A copy can state a date in the reply. Search excludes copies when checking a date window.

### Block detection

| Status | Kinds | Told |
|---|---|---|
| `blocked` | `cloudflare_challenge`, `datadome`, `perimeterx`, `akamai`, `waf_generic`, `verification_widget`, `region_restricted`, `refusal_page`, `http_401`, `http_403`, `http_429` | Needs a human-operated browser (`region_restricted`: the site refuses the region; use another source) |
| `login_wall` | — | Needs an account |
| `consent_wall` | — | Needs a consent choice |
| `not_found` | `http_404`, `http_410`, `error_page`, `home_redirect`, `error_redirect` | Gone |
| `unsupported` | `pdf_no_text_layer`, `pdf_encrypted`, `binary`, `unreadable_picture` | Saved file path |
| `error` | `dns`, `tls`, `refused`, `timeout`, `empty_body`, `error_page`, `not_rendered`, `invalid_pdf`, `parser_killed`, `pdf_page_range`, `script_error`, `browser_refused`, `policy_refused` | The error in one line |
| `ok` + warnings | `thin_content`, `document_link`, `still_loading`, `possible_paywall`, `pdf_partial`, `pdf_reply_full`, `pdf_ocr`, `archived_copy`, `open_copy`, `own_place_withheld:N`, `http_202_no_content`, `http_204_no_content` | Content, warning on top; the reply prints `PREVIEW ONLY` in place of `ok` for `possible_paywall` |

A short page (under 1,000 units) whose visible body, outside navigation, header, footer and
sidebars, holds one element whose whole label asks the reader to log in to read more ("Log in to
read more", "Sign in to continue reading") is a preview: `ok` with `possible_paywall`, like a
subscription preview. A masthead "Log in" or "Log in to comment" is not (`engine/detect/login_teaser.py`).

A 503 that names a wait is `blocked (rate_limited)`; its reply says "service unavailable" and
names the wait, not a "rate limit". A 204, or a 202 that carries no body, is `ok` with an empty
text and an `http_204_no_content` or `http_202_no_content` warning: the server answered, with nothing to
read. A 200 with no body stays `error (empty_body)`. An error kind comes from the error's own code,
such as Chrome's `net::ERR_TIMED_OUT` or `ERR_CONNECTION_RESET`, never from words in the address.
A car, home or job read that ends on a 429 reports `refused` with "wait, then read again", not "open
this page in your browser"; a 407 is hearth's own proxy asking for credentials, so it is `error` and
names the proxy settings, never a publisher's refusal.

A wall's body is empty. `waf_generic` also covers a page that is only a visitor check: a short page with
a product's markers and wording (Anubis, Cerberus), or one with a check sentence as title or heading,
almost no text and a wait or reload (`detect/check_page.py`), or one that asks for a ticked box to prevent
automated visits under the site's own name. A marker alone never decides, so a site
that loads a check script and serves its content stays `ok`. A rendered page whose only sentences say it
needs JavaScript or a supported browser is `error` (`not_rendered`, `detect/script_required.py`). A 401 page with no sign-in form or scheme is `blocked` (`http_401`).
An error screen drawn by scripts over a 2xx page is answered from the served HTML
(`engine/direct/served_html.py`). Blocks and a site's own 404 cache 10 minutes. This public
cache does not suppress an eligible new connected attempt. A passable check
names `unlock(url="<url>")` on an MCP connection that lists the tool, and `hearth unlock
'<url>'` elsewhere (the advice is stored once and spelled for the caller,
`tools/caller.py`). An evidence reply's advice line names that step for the first unread
result behind such a check and lists the others; a page the call named gets the step instead
of a scrape retry, which would meet the check again. The cache key holds a hash of the reader's source.

A page under 400 words whose own text links a file with its size in the label ("Download (4.9 MB)", `engine/extract/document_link.py`) is read as the landing page it is: the reply carries `document_link` and the link's address, and says the document itself is behind it. The address often has no file ending (`/bitstreams/<id>/content`), so a label that states a size is the mark, not `.pdf` or the word "download". The page is still `ok`; the link is for the agent's next read.

A page under 100 words that still shows a short line asking the reader to wait is reported `still_loading` in place of `thin_content`: the reply says the text is not there yet and names the fresh read, where `thin_content` would send the agent looking for a login.

## 6. Adapters

An adapter is `match(url) -> bool` plus `fetch(ctx, url, options) -> Document`. It reads a
site's supported endpoint and builds the page from data, because that endpoint returns the
whole page and the HTML often challenges an automated browser (decision 8). Shop pages are
not adapters: they use the HTML reader (section 5, Product pages).
[src/hearth/engine/adapters/README.md](../src/hearth/engine/adapters/README.md) lists every
route, field and limit.

Public Google Docs, Sheets, Slides and Drive files (`adapters/google_files.py`) are not rendered:
the page draws its text where no reader sees it. The copied address is turned into the export
address Google serves without sign-in (`format=md`, `format=csv&gid=` or `format=xlsx`,
`export/pptx`, `uc?export=download`), fetched by the direct reader under the same admission,
pacing, private-network guard and size caps, and read by the reader of its format. No cookie is
sent. A sign-in redirect is `login_wall`, a 404 `not_found`, a confirm page `download_confirm`;
no other reader or copy is tried. `open?id=` costs one extra request, to learn the kind from its
redirect. Google marks exports `no-store`, so they are not written to the disk cache.

| Site | Endpoint | Output |
|---|---|---|
| Hacker News items | Algolia `items/<id>` | Story and full comment tree |
| Stack Exchange questions | API 2.3 with bodies (300 requests a day without a key) | Question, answers by score, accepted answer marked |
| GitHub | raw content for files; REST API for READMEs, issues and pull requests; homepages and folders are rendered pages (section 5) | File as fenced code, a Markdown file as itself; issue or pull request as a thread |
| Hugging Face model and dataset cards | Hub API, then the card's raw README | Kind, task, library, licence, gate, languages, base model, datasets, size, papers, tags; the README |
| npm packages | Registry `/<name>/latest`, README through jsDelivr | Version, date, licence, repository, weekly downloads, README |
| PyPI projects | JSON API `pypi/<name>/json` | Version, Requires-Python, first upload, licence, repository, weekly downloads, description |
| Preprints | arXiv Atom record, LaTeXML HTML or requested PDF, OpenAlex citations and journal editions. bioRxiv and medRxiv landing pages and the publisher's revision and publication records. | Version and publication details, abstract, and for arXiv, citing works and full text with equations and references |
| Reddit threads | OAuth API with an application-only token from `[adapters.reddit]` | Post and comment tree |
| Research records | OpenAlex, arXiv search, European Patent Office, SEC submissions and ownership filings, Open Library | Dated records naming the index, edition or filing |
| PubChem records | PUG View; PUG REST turns a compound's name into its CID | The record's sections with values, units and sources; a table whose rows PUG View leaves out is named |
| NCBI gene, ClinVar, SNP, nucleotide and protein records | E-utilities: document summary, or the GenBank or GenPept flat file | The record's fields, or the flat file by parts |
| Official public records | NWS, NHTSA, CPSC, DailyMed, PubMed, ClinicalTrials.gov, EDGAR, Treasury, BLS, Federal Register, Nasdaq, openFDA, USGS, ECB, the Fed | A dated, identified record with selected fields and the publisher's data URL |

**Endpoint failure.** When an endpoint fails for a reason about the endpoint rather than the
page (any status but 404 or 410, a timeout, a network error, an unparsable payload), the
router tries the other readers within the remaining deadline. A successful page read reports an endpoint failure only for a requested API path it cannot supply.
If the page also cannot be read, hearth reports the endpoint failure with `site_api_unavailable`.
A GitHub quota refusal names the credential setting and any failed lookup. A
404 or 410 from the endpoint is the site's answer: `not_found`, no second read.

**Cool-down.** An endpoint that says it is out of quota is not asked again for a while
(`engine/adapters/cooldown.py`). Per endpoint host, per daemon: started by HTTP 429, a 403
with `x-ratelimit-remaining: 0` or `retry-after`, a Stack Exchange `throttle_violation`, an
adapter's "quota exhausted", or three timeouts in a row from one host. It lasts as long as
the server says, at most an hour, otherwise ten minutes; a `Retry-After` of 0 or a date in the past
cools it for one second. While it lasts, adapter requests to
that host fail at once with the remembered failure, so the ladder reads the page instead of
spending the deadline on a refused API. The key is the endpoint host, not the page host:
`raw.githubusercontent.com` keeps working while `api.github.com` cools down. A 404 never
starts one. `changes` and the copy routes share it.

**A used-up limit.** When the failure is a quota or rate limit (the same answers that start a
cool-down, 403/429; not a timeout or an outage) and the adapter can tell from a page's HTML that
it is whole (`engine/adapters/plain_pages.py`), the page is asked once over plain HTTP, paced
like any request, whether or not its host has earned HTTP first. A response that passes the
HTTP-first checks and is whole is the reply; its header says it was read over plain HTTP.
Anything else goes to the browser. Only GitHub issues have such a test, made before anything is
extracted: the page's embedded data holds every comment the page counts and none is hidden
(minimised), the markup draws each of them (its `issuecomment-` anchor) and the issue's own text,
and an unknown layout does not pass. Other timeline events may be left to load where the comment
count settles it, because the API reading has only the issue and its comments too.
Pull requests go to the browser. The API is asked again when the cool-down ends.

**README HTML.** READMEs open with raw HTML (centred logos, badge rows). Every README or
project description returned as Markdown passes through one pure function,
`adapters/readme_html.py`: HTML blocks are found by CommonMark's rules and emitted by the page
reader's own emitter, inline tags become Markdown, code is never touched, and badges and logos
inside links or headings go when images are off. No visible word is lost.

**A registry's API address reads as its page.** `pypi.org/pypi/<name>/json` and
`registry.npmjs.org/<name>` (and `/latest`) return the adapter's reading with `Latest
version:` on its first lines, because read as a file the version sat far past the first
output window. Single and batch queries can read fields from the underlying version record, including cached reads. PyPI's endpoint is read under a 32 MiB
cap (`PYPI_MAX_BYTES`): a project document lists every file of every release.

**Hugging Face.** The card's licence and paper tags sit in buttons the reader drops, so the
API's data is used; the page is read instead when the API does not serve the repository.

**arXiv requests.** The record, the text and the OpenAlex lookup go to three services and run side by side; a refused record
ends the other two, and one that is cooling down starts none. When the read's time runs out, only the arXiv host it was
waiting for counts as having timed out; OpenAlex has a limit of its own. A pinned version and the unversioned identifier go into
one `id_list`: arXiv returns both records, one when the pinned version is the newest, and only the newest when the version does
not exist, which stays an error (checked 2026-12-24). Two calls had to lie 3 s apart.

**arXiv.** The PDF loses math, structure and captions, so the HTML edition is read first; a
`/pdf/` link reads the PDF. LaTeXML's repeated title and author blocks are removed, display
equations become `$$` blocks with `\tag{n}`. Citations are optional: an OpenAlex failure
leaves them out. Semantic Scholar's anonymous pool refused every request when tried.

**Reddit.** Without credentials Reddit pages are `blocked`, with a next step naming the keys.

**Official readers** take over the main view of a matching record; a missing record (404 or
410) leaves the ordinary page eligible. A 429 starts the endpoint cool-down. An anonymous SEC,
NWS or Open Library refusal names `[official_sources] contact`. Forecasts cache at most five
minutes and active alerts thirty seconds. For periodic SEC filings, search reads the issuer
directory and recent submissions (section 10, Primary records in search). The Federal Register
reads the document's HTML body in a second request to the same host and caches the combined
Markdown; `save` writes it whole.

### Publisher records for evidence

Some questions have a publisher record that answers in one read, where the general tools take
several calls and passage cutting loses the field asked for. Section 10 (Publisher records
named by the question) decides when they are read; these are the views
(`adapters/public_records.py` for addresses, `adapters/public_views.py`, `public_lists.py`,
`public_now.py`, `study_rows.py` for readings). Each keeps the publisher's own labels and
values, names a field the record lacks, and computes nothing it does not mark as computed:

- **Finance** (`hearth/answers/records/finance_records.py`): Nasdaq's quote API behind its quote page, its
  earnings calendar sorted by market cap with the record's own date and row count, and the SEC
  issuer insider report with each owner's relationship. Quotes cache a minute, calendars and
  insider reports an hour. Symbols come only from the question's words or the SEC ticker record.
- **Health:** openFDA drug labels (the label of record, its twelve question sections, exempt
  from the field cap), enforcement reports and shortages; an openFDA search that matches
  nothing (HTTP 404, "No matches found!") is read as the answer, not a broken request.
  PubMed searches list each PMID's date, journal, title and DOI. ClinicalTrials.gov searches
  accept the registry's distance filter and give phase, sponsor, status, update and the
  nearest site.
- **Now:** USGS earthquake queries, ECB reference rates (the reciprocal and cross rates marked
  as computed, with the ECB's note that it is not a trading quote), a league scoreboard (UTC
  and Eastern times), the Freddie Mac survey file, the Fed's target range and the FOMC
  calendar, cached for a minute to an hour.
- **Lists:** Federal Register document searches, GitHub's latest release and repository
  search, OpenAlex author records with citations beside the h-index.

### US car sources

The `hearth.offers.cars` registry holds fixed provider families: retail inventory, classifieds,
enthusiast and salvage auctions, official records, history report menus, value guides and
manufacturer terms. Providers build and validate public addresses and project documents into
claims that name their publisher, locator and read time. A VIN joins offers only when its check
digit passes; auction appearances keep their own IDs; ratings, asks, bids, sales and guide
estimates are separate fields. Car research runs in an original-public scope: a fresh browser
context, no cache reuse, no passes, connected reads, recovery, copies or paid reads, and a read
ends at a refusal. Section 8 (US car research) has the tool.

## 7. Policy

Every request passes host admission (`policy/gate.py`, `policy/throttle.py`): deny rules, pacing,
concurrency, the private-network guard. Host caps and pacing apply to page navigations and
direct fetches. A browser page's subresources take no scheduler slot (they load as part of
the page, as in a person's browser) but every one still passes `gate.allows()`, deny rules
included.

```toml
# ~/.hearth/config.toml
[[policy]]
host = "example-forum.com"        # matches the host and its subdomains
deny_subdomains = ["api", "trpc"]
min_interval_s = 10
max_concurrency = 1
retry_on_block = false
fallback = false
egress = "direct"
note = "Use the dedicated tool for this site."
```

**Two layers.** Every process also loads a machine policy, `~/.config/hearth/policy.toml`
(or `HEARTH_POLICY_FILE`, which must exist), whatever `HEARTH_HOME` is. It holds only
`[[policy]]` tables. The most specific home rule is combined with every matching machine
rule: a deny in either layer wins, the longest interval and lowest concurrency win, and
`retry_on_block = false` or `fallback = false` in either wins; a home rule can never relax a
machine restriction. Matching machine egress pins take precedence over the home pin and the
job default, and two different matching machine pins fail closed. A pin changes the
transport, never the admission rules. Both files must be regular files under 64 KiB;
symlinks are refused, and an invalid file stops startup with its path and field, never its
values. Every admission rechecks the files' stamps and reloads a change, keeping active
requests and pacing state. Site-specific rules are user configuration, not repository
defaults.

**Defaults.** One second between navigations plus up to 0.5 s of jitter and two concurrent
requests for single reads; crawl and batch use the adaptive scheduler (section 4, Crawl
scheduling), and explicit defaults and host rules are hard caps on it. Pacing state lives in
the daemon, so it holds across sessions. Single reads wait inside the page deadline,
`evidence` inside the call's wall time, batch pages until the batch deadline or a confirmed block’s page limit, crawl pages in
their own budget. A request marked urgent (an `evidence` call's plain request beside a
render) goes first in its host's queue; concurrency and spacing still apply.

**A request with no reply.** Until a request is handed to the network, no other starts at
its host; until it ends, it holds one of the host's places. After `silent_after_s`
(`[policy_defaults]`, 1 s; 0 turns this off) without response headers, it stops holding
other starts and its place is lent to the next request. At most as many places are lent as
the host allows at once, so a host that never answers has at most twice that many requests
open. Late headers take the place back: the host is then above its limit until a request
ends. A host capped by configuration (`max_concurrency` in a rule, or an explicit
`default_max_concurrency`) lends no places; only the wait for the handoff ends. Spacing
between starts and every pause stay. In 270 recorded plain requests (2026-12-21) headers
took 0.17 s at the median and 1.06 s at p95; one stalled request had held a host for its
whole 5 s while four other pages were cancelled unread.

**Rate limits.** One rule, `policy/throttle.asks_to_wait`, says whether a response asks the client
to wait: a 429; an error status with `Retry-After`; a 403 or 503 whose quota headers
(`X-RateLimit-Remaining`, `RateLimit-Remaining`) say nothing remains; or a redirect with a positive
`Retry-After`. Every reader (plain HTTP, native HTTP, Chrome, the visitor-check recovery browser,
the detector) uses it. A positive `Retry-After` on HTTP 429 pauses the hostname for the stated
time, at most an hour; on another status it pauses the responding address. The host then waits 2, 4, 8, 16
and 32 seconds after one to five distinct paused addresses (2 s exceeds the default interval
plus jitter), never past the latest reset; a 2xx clears it. A 2xx carrying `Retry-After` asks for
no wait (RFC 9110 defines it on 503 and redirects, RFC 6585 on 429; Reddit sends `retry-after: 0`
on every page and redirect), as does an empty quota on a 2xx: it only says the next request may be
refused. A redirect asks for a wait only when it names a positive delay, and plain and native HTTP
follow it after that wait: the redirect's target is paused, so the next request waits inside its
deadline, or returns `blocked (rate_limited)` when the wait outlasts the read. Chrome follows redirects
itself and cannot wait first: a car read's single anonymous attempt stops at such a redirect, and any
other browser read pauses the redirecting address. In the visitor-check recovery browser only the final
main response can ask for a wait; a step the redirects passed does not. At most
4,096 paused addresses are kept; past that the wait falls on the hostname, so pressure never
causes an early retry. When a pause reaches past the time a request has left, the request
returns `blocked (rate_limited)` at once, naming who asked to wait, the UTC reset and the
seconds left, and sends nothing. A cached document can still answer during a pause.

**Private-network guard.** After DNS resolution, loopback, RFC 1918, link-local and metadata
addresses are refused unless `allow_private_hosts` is set. For every public browser read, the
local relay connects to an admitted IP, including on redirects and subresources. An
answer is reused for 5 s (a page load checks the same few hosts hundreds of times; Chrome
caches its own answers longer); failed lookups are not. The paid fallback's public-address
check applies even when private hosts are allowed. `file://` is CLI-only
(`--allow-local`), never through MCP. A crawl respects robots.txt; a single `scrape` is a
user-directed read and does not.

**Connection attempts.** Direct HTTP requests (the plain client and every other direct reader)
connect to an admitted address (`egress/guarded.py`), trying first the address that last
connected for the host, then the rest with IPv6 and IPv4 alternating (RFC 8305). Every attempt
but the last may take 2 s to connect (the request's own connect limit if shorter), and a
connect timeout counts as a refusal: the next address is tried. The memory is a
least-recently-used table of 256 hosts (`egress/good_addresses.py`); it forgets a host whose
remembered address fails. Before this, addresses were tried one after another, IPv6 first, with
no limit of their own: a host whose IPv6 did not answer cost the OS connect timeout (about 75 s
on macOS), and under the default 30 s read the `ConnectTimeout` ended the read before IPv4 was
tried. On one such host a read that took 79.8 s (under the default 30 s it ended in an error)
took 3.3 s, and 1.0 s on the next read, with identical Markdown. Chrome's connections through the
relay already stagger the families (`egress/addresses.py`).

### Daemon identity

Health includes a SHA-256 hash of the effective policy (machine rules, home and environment
rules after precedence, all defaults). Clients compare it when they reuse a daemon and on
every request before side effects. An MCP session records its Python build before the handshake.
An update during process startup, before that first identity is recorded, can escape detection.

- A settings field added later to a hashed section is left out of the hash while it holds its
  default (`config._LATER_FIELDS`, guarded by a test), and a field whose default changed is
  hashed as its old default while unset (`_LEGACY_DEFAULTS`: `[browser_recovery] enabled`).
  Clients that omit those fields must still recognize the same daemon.
- The daemon decides who may stop it (`daemon/stopping.py`): the user (`hearth daemon
  stop`), the daemon's own staleness, or a client running the daemon's own code with another
  fingerprint or after the daemon outlived its login session (section 9). Other stop requests
  get 409. An older client never starts or stops the daemon itself. A child running the
  installed code brings it up and returns the fingerprint (`daemon/stale.py`).

A test pins the health fields because clients reject unknown fields. When health is slow,
the client waits up to 12 s and leaves the busy daemon running.

### Access features and their evidence

What hearth does past an ordinary read, its default, and what supports it:

| Feature | Default | Evidence and limits |
|---|---|---|
| Stop after a rate limit | On | HTTP 429, `Retry-After` (including 0) on an error status, or an empty quota on a 403 or 503, ends escalation; native HTTP and connected redirects also stop at response headers when `Retry-After` names a positive wait. A 2xx with `Retry-After` is read (`policy/throttle.asks_to_wait`). |
| Browser recovery after a detected check | On for single reads | A held-out comparison credited gains on one kind of check; see [BROWSER_RECOVERY.md](BROWSER_RECOVERY.md). Interactive checks stay blocked. |
| Kept recovery cookies (`profile = "persistent"`) | Off | Local tests prove reuse; a live clearance gain is unmeasured. |
| Public HTML over identified HTTP | Off | Works through CLI and MCP; no verified new recovery of a blocked page ([study](evals/public-html-http.md)). |
| Browser-like HTTP/TLS (`browser-http` extra) | Off | Functional tests pass; a small public pilot found no gain ([pilot](evals/browser-http-2026-11-17.md)). |
| Signed-in browser reads and login fallback | Off; MCP needs `allow_mcp` | Verified on local fixtures and a stock Django login; external account and subscription coverage is untested. |
| `unlock` and `hearth unlock` passes | Per use | A person passes the check. An agent's call opens the window and notifies the person. |
| Open and archived copies | On | Always labelled and dated; the open-copy route has not yet answered a live paper. |
| Paid Firecrawl recovery | Off | Monthly credit cap; stats and doctor show credits per recovered read. A real-world cost per recovery on blocked pages needs paired reads with recorded charges. |

The Reddit adapter's OAuth path has not been verified against the live API.

## 8. Interfaces

The CLI and the MCP server are thin: they send the arguments and the caller's working
directory to the daemon, which applies the tool's input model, reads or writes files and
returns the finished reply; the CLI prints it and exits by the daemon's failure flag.
Local-only commands (an allowed `file://` read) run locally. A dotted host followed by a
path (`host.example/page`) defaults to HTTPS; a dotted name without a path (`notes.md`) is
left alone, because it is a file name and a registrable domain at once.

### MCP tools

| Tool | Arguments | Returns |
|---|---|---|
| `scrape` | `url`, `max_chars=30000`, `offset`, `mode="main"`, `fresh`, `fallback`, `browser_recovery`, `browser_http`, `browser="auto"`, `timeout_s`, `section`, `query`, `images`, `screenshots`, `first_page=1` | Bounded header (URL, title, status, provenance, dates, warnings), then Markdown, records or an XML preview (Structured reads). `query` selects passages (4,600 characters initially), values or rows, from the text after `offset` when one is given; `section` one section; `browser="public"` disables the configured fallbacks, `"connected"` selects the user's browser. `screenshots` adds up to two pages of a PDF as image content after the text; for a web page it saves files and lists their paths |
| `offers` | `kind`, `destination`, `max_price`, `sort`, `limit` (10 for listings, 5 otherwise), hotel `distance_m`, car and home `radius_mi`, home `beds`, `baths`, `features`, and the kind-specific fields below | Dated travel quotes and calendars, US car listings, checks, comparisons and model records, US homes, one product's store prices, job postings. The reply names its sources, observations and gaps. |
| `evidence` | `question`, `max_chars=4000` (1,000–30,000), `pages=5` (1–5), `wait_s` (default 6 s after search, 30 s for named URLs), `time_range`, `site`, `lang`, `urls` (up to five; skips the search) | Citable passages and snippets from several sources, strongest first, within one limit (section 10) |
| `search` | `query`, `max_results=10`, `time_range`, `site`, `lang`, `categories`, `scrape_top=0`, `max_chars_each=6000`, `deep`, `fallback` | Numbered results with title, URL, snippet and dates, then engine health; `scrape_top` adds passages from the top results |
| `batch_search` | `queries` (1–10), shared search options, `max_chars=18000` (10,000–60,000) | One section per query, the whole reply bounded to `max_chars` (Reply size). Both search tools return an error when the backend answered no request for any query (unreachable, or every response failed). |
| `batch_scrape` | `urls` (1–100), `max_chars_each=8000` (at most 30,000), `query`, `fallback`, `fresh` | One outcome per URL, bounded to 60,000 characters |
| `save` | `path`, `url` or `urls`; with `url`: `query`, `section`, `mode`, `browser`, `browser_http`, `timeout_s`, `first_page`; `fresh`, `fallback` | Writes one new file (rows as CSV with `query` and a `.csv` path), or for `urls` a folder of whole pages and an index (Read-only marks) |
| `outline` | `url`, `mode`, `fresh`, `section`, `first_page`, `timeout_s` (up to 120 s) | Numbered headings with token sizes; past 80 sections only the upper levels with counts |
| `map` | `url`, `search`, `limit=500`, `save_to` | Counts, discovery notes, up to 100 URLs inline, the rest in a file (section 4, Map and sitemaps) |
| `crawl`, `crawl_status` | `url`, `out_dir`, `limit=25`, `max_depth=2`, `include`, `exclude`; `job_id` | Index of written files, or a job id after 100 s, with the scope line |
| `changes` | `target`, `since`, `max_chars=6000` (1,500–30,000) | Releases since a date with their notes (Package changes) |
| `library_add`, `library_search`, `library_list`, `library_sync` | see Docs library | Mirrors and ranked sections |
| `unlock` | `url` | Opens the page in an ordinary Chrome window for the user to pass its check, then the page (8,000 characters, paging through `scrape`), or that the window is still waiting (section 5, Unlock and passes) |

A batch fails (CLI exit 1) only when no URL was read. An unexpected error in one page's read,
file write or layout becomes that page's entry, naming the error's type and never its text; the log
adds where it was raised. Lone surrogates, which no reply or file can encode, are replaced by U+FFFD.
A batch reply that does not fit gives
each page in order an equal part of the room left and says that `save(urls, path)` writes them whole.
A long page is read like a file: `outline` costs a few hundred tokens, then `section` (number,
title, `A > B` breadcrumb, prefix) returns one section from the cached reading. Headings in code fences are ignored.
A query beyond the ordinary PDF window or into a native JSON record uses the cached input. Paging hints carry the original view.

#### Tool definitions are kept lean

A session pays for every tool definition on every turn, so the listing keeps what a model
needs to form a valid call and what a validator checks (`tools/schema.py`): no `title`
annotations, no `default: null` or `anyOf [type, null]`, no `default: false`, no `type`
beside a string `enum`. A description sentence goes when the same listing or the reply that
needs it already says it. Annotations carry only what differs from the MCP defaults. The signed-in browser's instructions appear only when
`connected_browser.allow_mcp` is on. `evals/tools/tool_calls.py` checks that a model still
writes valid first calls from the listing; [BENCHMARKS.md](BENCHMARKS.md) has the cost of
each set. `tools/list` asks the daemon (150 ms) and falls back to the packaged declarations;
calls pass the argument object through, so an added optional argument works before a host
refreshes its catalog, and a reply notes once when the catalog changed.

#### Reply size

Claude Code writes a tool reply over 50,000 characters or 25,000 tokens to a file and shows the
agent its path, unless the tool declares `anthropic/maxResultSizeChars`. hearth bounds a batch at
60,000 characters and a page at the caller's `max_chars`, so on 2026-12-21 a batch of 56,833
characters came back as an error naming a file, and the agent asked again. The tools whose
replies can pass the client's limit (`scrape`, `batch_scrape`, `search`, `batch_search`,
`evidence`, `changes`, `library_search`) declare 64,000 (`tools/registration.LONG_REPLY`): their
own bound with its headers. A page asked for at a greater length still goes to a file. The field is
read by the client and is not part of what the model sees.

Other programs, and other settings of the same one, cut sooner. In a session reviewed on 2026-12-26
one kept about 20,000 characters of a reply: it cut 14 of 26 search replies and 28 of 99 queries were
nowhere in what the agent got. `batch_search` therefore answers in 18,000 characters unless
`max_chars` asks for more (`search/batch_output.py`). A batch that fits is printed whole. Otherwise
the queries share the room equally, and what one leaves goes to those after it. A shortened section
keeps its heading, engine health, the first results with whole addresses and the first page passage
(cut to the sentences that match the query), then takes more passages, results, page text and
longer quotes while they fit. One line names what was left out, and the reply's first line says how
to get it: `search` with that query alone, whose reply this bound does not touch, or `max_chars`. On
invented results (10 per query, `deep`, `scrape_top=2`, 4,000 characters each), the first 20,000
characters held 2 of 5 and 4 of 10 queries before, and all of them after. Text in scripts with about
one token per character can still pass a limit counted in tokens.

#### Quoted words in a text reply

Engines answer a quoted search with pages that hold only some of its words. In a real session 365
of 504 results under quoted searches did not show them, and the model called the results
irrelevant. So the text replies of `search` and `batch_search` list first the results that show
every quoted phrase, in the order they had, then one line saying that those below do not show the
words and that their pages may still hold them (`search/quoted_order.py`). A phrase counts when
the title, address, engine quote, page passage or read page holds it, matched as for ranking. A
result under the line keeps its title, whole address, date facts and about 160 characters of the
quote, and no passage; page text already read stays. In a shortened `batch_search` section it gets
the room the others leave. Nothing is dropped, and nothing changes without quoted words or when
every result or none shows them. A "No result contains" warning made from the listings alone is
left out of the text when a read page holds the words. The JSON reply is as before.

#### Work done once per reply

A batch over its bound renders each page about twenty times while it shares the room, and every
rendering selects from the page more than once. While one reply is built, a result that depends on
the page and the query alone (its blocks, word counts, ranks, shortened links) is computed once
and reused (`reply_memo.py`). It holds at most a fixed number of characters' worth and is dropped
with the reply, so a `no-store` page leaves nothing in the daemon. On 2026-12-21 a recorded batch
of 24 long articles with a query took 319 s of processor time to build and takes 19 to 30 s with
this and cheaper scans, depending on the machine's load. The reply is the same apart from the
random tokens around page text. Peak memory while it is built went from 120 MB to about 350 MB.

The first sizing pass measures pages without the `In context:` line the reply then prints, so a
nearly full batch with a query overflows the bound and is sized a second time. Correcting the
measurement would change which text each page shows, so it is left as it is.

#### Read-only marks

A client runs the calls of one model message side by side only when each tool says it only
reads. On 2026-12-21 Claude Code ran three 3-second calls in 9.0 s without
`readOnlyHint: true` and in 3.3 s with it; Codex applies the same rule
(`supports_parallel_tool_calls || annotations.read_only_hint`). 14 of 21 recorded groups of
hearth calls included `scrape`. So writing a copy of a read is a tool of its own, `save`, and
`scrape` and `batch_scrape` take no output path. `save` runs their handlers, so the path rules
and the writes are the ones `-o` uses.

| Tools | Mark | What they write |
|---|---|---|
| `scrape`, `batch_scrape`, `outline`, `search`, `batch_search`, `evidence`, `changes`, `crawl_status`, `library_search`, `library_list`, `offers` | `readOnlyHint: true` | Only hearth's own folder: the cache and its records, kept PDF bytes, screenshots when asked, and the library's housekeeping |
| `save`, `map`, `crawl` | `destructiveHint: false` | New files; an existing file is never replaced over MCP |
| `library_add`, `library_sync`, `unlock` | none | Replace or remove mirrors; open a window and notify the user |

Only fields that differ from the MCP defaults are sent. The mark says nothing about the web:
`scrape` with `browser="connected"` still loads a page in the user's Chrome, and a fallback can
still spend provider credits. A client with an older listing may still send `save_to` or
`out_dir`: the call is refused with the `save(...)` call to make, and nothing is read or
written. Calls that arrive together keep each host's pacing, which the daemon holds. Library
commands take a lock, because two of them could delete the same old mirror at once.

#### Agents see little before they choose a tool

An agent with web tools of its own has to pick hearth before it has read a definition. What
its model is shown by default, on 2026-12-14:

| Agent | Shown before a tool is looked up |
|---|---|
| Claude Code | Tool names and the server's instructions; a tool marked `anthropic/alwaysLoad` in full |
| Codex | The server's instructions, inside its tool search |
| Antigravity | Tool names; a tool its config marks `eager` in full |

So the advice on when to read a page here opens the server instructions, and the first
sentence of `scrape` says what it reads. Both name no client's tools. `scrape` alone carries
the `alwaysLoad` mark, which other clients ignore. On 36 questions outside benchmark 3,
Claude Code called hearth on 36 instead of 24, at a mean cost of $0.037 instead of $0.045 and
a median of 17 s instead of 22 s; correct answers did not change measurably (26 and 25). On 18
of them Codex called hearth on 10 instead of 3 (14 and 13 correct).

#### Tool sets

| Set | Tools |
|---|---|
| `core` (default) | `evidence`, `scrape`, `search`, `changes`, `batch_scrape`, `unlock`, `save` |
| `small` | `evidence`, `scrape`, `search`, `changes`, `save` |
| `research` | `core` and `batch_search` |
| `all` | all seventeen, `outline`, `map`, `crawl`, `crawl_status`, the library tools and `offers` included |

The default is lean because the listing is paid on every turn, and on public questions the
small sets answered as well as `all` at about half the input tokens. `offers` is the largest
definition and is listed only in `all`; `hearth offers` on the command line is unaffected.
`unlock` is in `core` and `research` because a blocked reply names it (section 5, Unlock and
passes); `small` leaves it out and its replies name `hearth unlock` instead. A
known tool outside a connection's set returns a one-line error naming the command that
reconnects with all tools, and a tool has one definition in every set. Selection: `--tools`,
then `HEARTH_MCP__TOOLS`, then `[mcp] tools`, then `core`; setup writes no `--tools`, and
`hearth doctor` prints each registration's set. Each registration is a separate stdio server
with a fixed catalog, as the MCP specification requires.

### Passages for a question

`query` turns a long page into the passages that answer it. The rule every part keeps: a
focused reply holds the thing asked for, or says plainly that the page does not have it.

**The page's start** (`output/document/opening.py`). The asked fact often stands in a page's first lines in other words than the question. So a `scrape` with `query` and no `max_chars`, `offset`, `section` or `full` shows a page whose main text has at most 12,000 characters whole, in its own order. A longer page shows up to its first 3,500 characters under `Start of the page:`, cut at the end of a line (inside a long first paragraph, of a sentence or word) and never inside a table row or a code block, then the passages with their own budget; a passage line the opening shows is not repeated. Data files, JSON and XML, site API records, video transcripts, replies from a named field or table lookup, `batch_scrape`, `search` and `evidence` are unchanged. Measured 2026-12-24, scans left out: the reply held the fact on 5 and 7 more of 170 practice pages and on 2 and 0 more of 104 new pages, in no more time, and the replies are longer.

**The page a query names** (`output/document/named_page.py`). "On page 72, what was the total" says where the answer stands. In the same reads (`query`, no `max_chars`, `offset`, `section` or `full`) that page of a file follows the passages whole, up to 8,000 characters and no more than the reply's limit leaves, under a label that says it is counted by position in the file; a range is shown from its first page as far as it fits. Passages of that page and the opening leave out what it shows; passages of other pages keep every line, because a row or a short value both pages hold is a fact of each. Measured 2026-12-24 on 177 stored readings: one more fact, none lost, 15 replies longer.

- **Compact answers first.** A table row the question identifies by its label, columns or
  caption (a code or number in the label wins), with its headers, units and continuation
  rows. Tied labels keep a fitting table. Current questions keep the state and up to three newest entries per matching log, with a count and retrieval hint for older updates, or the newest rows of a dated table
  (`answers/passages/latest_rows.py`, `answers/passages/row_dates.py`); a row keyed by a name, code or number
  unique in its column (`answers/passages/row_keys.py`); a table named by its subject
  (`answers/passages/subjects.py`); a list question's first rows; card grids as compact records;
  list items with their values (`answers/passages/value_items.py`); a value with the line that dates
  it (`answers/passages/stamps.py`). An ordinary word alone cannot identify a row. A question naming several row keys (versions, dates, codes, amounts, or names in a key column) gets every row it names before any other row, however little the row says, and the reply names the ones that did not fit (`answers/passages/table_named_rows.py`, `answers/passages/table_named_reply.py`). The whole key must be written: "1.1" is not "1.11"; a two-part version with no row of its own names its family ("2.14" for 2.14.0 and 2.14.1); an excluded key or a compared amount names nothing. A question for the row after or before a named one gets the rows on both sides in the table's order, across tables that share their columns. A key written like the table's keys with no row is said to have none. A version or a decimal is one word, not its digit groups. A row whose value cells are empty (an infobox's "Population (2018 census)") brings the rows it labels, the bullet rows beneath it or, where a row name repeats under two labels, the rows up to the next one, and a chosen row brings its label row (`answers/passages/label_rows.py`). A named entity and a populated column can identify a missing answer even when the heading adds units or notes.
- **Ranking otherwise.** An exact option name identifies its entry. A complete section number and title identify the section and its children. A question matching the page’s own question gives its attributed accepted response priority. Each fitting group leaves the remaining budget for other matches. A named record leads with its fields. If a fitting passage about that record supplies missing question words, the one covering the most follows. Download labels and how-to headings can also identify a section.
  Words that only name the page are left out first: its own address, and its title of three or more words where the question gives it as the source ("In the paper 'TITLE', which ...", "TITLE: ...", "... on ADDRESS?"). An address with a fragment, another page's name and a title that is the subject stay (`answers/passages/own_name.py`).
  Otherwise words and quoted phrases rank passages, with common words weighing less, a nearby
  heading adding a little and early position a bounded bonus. The next passage earns most from terms still missing, a new
  section is preferred, and a highest-ranked passage in a section with a code example brings the whole section when it fits. Related short blocks (a label and its list, a run of short
  numeric lines, a printed paragraph split across PDF lines) compete as one. Large tables
  compete row by row under their headings. In scripts without spaces a word matches inside a
  run of letters, including Hangul compounds. Japanese, Chinese and Korean questions rank shared runs of two or more letters by length and section frequency. A run occurring in most sections cannot rank a passage alone. A named section keeps its answer, unless it lacks text the question quotes: then both are shown and the next best passages fill the room. Text the question quotes (two or more words, at least 12 characters, printed in at most three places) is placed before every other passage, with written-out escapes and icon characters ignored (`answers/passages/quoted.py`). A bare subject keeps its lead. A question naming the page subject (including Chinese name variants) or sharing only common runs also keeps its defining lead and first labelled fact box. A measurement stated in the defining lead or in a matching field of the opening fact box takes precedence over incidental mentions. On German pages a noun prefix of at least five letters can match an inflection or compound (`answers/passages/spelling.py`).
  A query that names a date or a year by its noun ("first flight date", "founded year",
  "year of the merger") asks for one as "when" does: among passages that already match, one
  holding such a value ranks higher (`answers/passages/wanted.py`, shared with evidence). A
  section heading that names two or more asked words its text never repeats speaks for the
  section's first paragraph. Reference and link sections (see also, external links, further
  reading, numbered references and footnotes) do not fill the room left: they are quoted when
  the question asks for them, when an entry holds a word the page's text lacks or matches more
  than any passage of it, and when nothing else matches (`answers/passages/back_matter.py`).
- **Pages with facts.** Product reads within budget can return the requested fields, including stated selector values, and a named table together with its matching FAQ answer.
  Longer product reads and focused place or job reads lead with the page's facts (section 5).
  Hours questions keep the hours, closure notices and address together (`answers/passages/hours.py`).
- **Absent means absent.** The reply names missing terms after checking ordinary forms
  (abbreviations, plurals, grouped or decimal numbers), printed identifiers, version components, and the same script and compound matches used in selection. On fitting pages,
  a heading holding most named terms (or question words if fewer than two are named) matches. When
  every term of a short question is absent, the reply says "Nothing matched the query"
  and shows a page map or the opening. A default single-page miss gets up to 1,500 characters.
  An explicit `max_chars`, a batch page, a page attached to a search result, or full mode uses
  the room supplied for that page. A fitting page can be returned whole. The continuation after
  an opening resumes at the first unread source character. A map reopens the page or requested
  section at offset zero (`answers/passages/unmatched.py`).
- **Outside the main text.** A byline, a side column or a footer can hold the answer, and the main
  text leaves them out. A `scrape` with a `query` keeps those lines beside the document
  (`engine/document/outside_text.py`: the loaded page read once more in full, less the main text;
  no second load). Its reply adds up to four of them that share two words with the question, three
  for a line of links alone, in 1,200 characters of their own after the main passages and under a
  label that says where they stand (`output/document/outside.py`). They never take a main
  passage's room or exceed `max_chars`, and a cookie notice answers only a question about cookies.
  A field ("**Budget** $25,000,000", "Height: 9 m") needs only its label in the question when the main text lacks
  that word. When such lines are shown, the first line says that nothing in the *main text* matched and that they follow.
  Only a query pays for it: the second reading adds 97% to the processor time of a page read
  (45 captured pages, Rust read, 2026-12-24: 65 ms a page on average, 585 ms on the slowest). A
  page's capture is not kept, so a page cached by a read without a query has no such lines.
  A page whose main text and outside text make at most 12,000 characters is short: with no size set, the reply
  brings all of the outside text. On 177 stored readings (2026-12-24) that held 2 more facts, on 31 longer replies;
  as many random lines would have held about as many, since almost nothing is left out.
- **A label above its value.** "Color:" on one line and "Navy" on the next share no word but the
  label's with a question. Up to three such pairs whose label the question names follow the
  passages (`answers/passages/label_above.py`).
- **The reply** keeps headings with selected passages and definition-list terms with their descriptions. Reference signatures are named sections. A question naming one can return its description and examples.
  A query that returns the whole reading says why and gives its word count. A partial read counts the visible words delivered, using the reader’s word counter, up to the page total (or the section’s own visible-word total). Skip markers, `[page N]` lines and repeated context headings add no words. Block positions, the skip markers and the page total count the same units (`word_count`, as `content_units`: tokens with a letter or digit, each CJK character one; table pipes, rules, bullets and page comments are none), so the markers and the words shown add up to the page total less the words before the first passage and after the last, which carry no marker. It keeps fitting table notes and shows repeated sections once within `max_chars` (`answers/passages/repeats.py`),
  counts other matching sections, gives up to four selectors, and offers a whole-page save for an incomplete view. The word-count line names the character budget when a ranked match could not fit. A reply that would show only headings and short label lines (a date heading and "Weekend Chart") continues with the first content of their section, or with a table past the next heading when a caption line announces it, its first rows under their column headings, up to 2,000 characters in all (`answers/passages/following.py`). A matching line longer than the room normally shows its start.
  If an exact name appears once farther along the line, the reply shows the original text
  around it and gives absolute character offsets. Repeated names keep the original behavior.
  A page that fits the budget
  comes back whole unless a compact answer, a named section or clearly stronger matches in a multi-section prose guide take precedence. A focused guide reports how many other sections match. Whole reads protect
  answers a lexical match does not reach. A default single-page question starts with 4,600 characters of passages.
  For pages that fit the ordinary budget, selection first checks whether that reading already
  identifies a short answer. A longer reading can use 8,500 characters. The reply gives the
  source offset to read the passage in context, or the start page for a searched PDF window.
  Explicit limits and full mode use the caller’s page budget.

  **Budget measurements.** On 135 stored public default-size questions, 4,600/8,500 retained
  every expected answer string. Reducing only the starting budget to 4,000 lost answers on
  three questions, and 3,200 lost nine. Reducing only the wider budget to 6,500 lost nine.
  Using 4,600 for both tiers lost fourteen. These are tested settings on this corpus.
  The rules below are listed in evaluation order. “Needed” counts widened questions where
  explicitly requesting 4,600 characters missed at least one expected string.

  | Widening condition | Action | Widened / needed |
  |---|---|---:|
  | Update entries were omitted or the page has an accepted-answer heading | Include room for the thread or update sequence. | 3 / 3 |
  | No block covers half the question’s terms, but the excerpt collectively does | Rank with 8,500 characters so distributed evidence can fit. | 8 / 2 |
  | Neither a block nor the excerpt covers half | Search at the ordinary ceiling, then keep up to 8,500 characters of relevant source blocks. Every added paragraph has a positive word score. | 7 / 4 |
  | A match exceeded the budget, another matching section remains, and the best block covers at most two thirds of terms | Allow competing sections to contribute. | 12 / 5 |
  | The question asks multiple parts (an “and” followed by a question word, “both”, “versus”, or “changes”) and no block covers all terms | Leave room for a second answer. | 6 / 1 |

  In total 36 of 135 questions widened (26.7%), and 15 needed more than an explicitly fixed
  4,600. The reviewed rules widened 49, including 17 budget-limited and 9 word-triggered
  questions. Requiring a competing section and removing bare “why” preserved all 216 public
  focused-read checks. Script queries retain their character-run ranking.
  A release number at the start can identify a changelog section. A mathematical variable can
  match a printed subscript or a spaced numeric assignment. A page-title request reads the title
  in the document header. A cached copy states its age, and a "latest" question
  on a copy over a day old names the caller’s refresh option. `offset` with `query` chooses the
  passages from the text after that offset (a position inside a table starts at its row and
  repeats the header lines), says so, and prints every offset it gives counting from the page
  start; it used to be refused. `section` narrows before ranking. When it names a title the
  page uses for several sections, the first is read and the reply lists the others with their
  selectors (`output/document/section_twins.py`); it used to be silent.
  `evals/tools/focused_reads.py` checks stored replies offline.

  **Rows under a matching note** (`answers/passages/table_under_note.py`). The rows of a PDF table
  that could not be aligned hold names and numbers, never the question's words, so the best match
  was its title and note alone. When the best passage stands under a numbered table title, the
  table's rows come with it, in at most half the reply. A row whose whole label the question
  writes also joins the rows shown from its table while it fits (`tables.py`).

  **A table with its caption** (`answers/passages/table_captions.py`). A numbered caption and the
  tables under it compete as one passage, also when a PDF table lost its layout and reads as one
  paragraph of mostly numbers, which holds none of the question's words. A paragraph that points to
  "Table N" directly above Table N's caption joins them, in at most half the reply.

  **Whole lists** (`answers/passages/complete_rows.py`). A question that counts, ranks or
  compares ("rivers longer than 500 km", "stations opened") cannot be answered from the rows a
  word match picked: one row missing changes the answer, and the reply said only "N words
  skipped", never that rows were left out. When the selection shows part of such a table
  (or tables that share their column names, one per year, which are one list) and the whole
  list fits the budget with its prose columns left out, the list is shown whole: every row, the
  column that names a row, the label column, the columns the question names and every short
  column, then `[All N rows shown; columns left out: ...]`. It never fires when the question asks for some rows (a count such as "top 10", or "latest", or one date), shares no
  word with the heading, caption or column names, when the table is a grid of long cells, or when
  fitting the list would leave only its names, or drop one of the columns that differ only by a
  number ("2023" beside "2021": one year alone reads as the whole answer). Then each table of the
  list that fits is shown by itself. A table whose own heading of three words or more the question
  writes out is shown whole, also when a row is named, and brings the table of the same columns
  that holds a row the question writes. Nor does it when the question names a row (a word
  that is no heading or column but is a short cell value, or a number beside a word for the rows,
  as in "holding 10") and does not ask about the set ("how many", "all", "most"). A list whose
  headings hold two of the question's words may take its room from the other blocks, though never
  the rows of a list the words fit as well, and not at all when another fits better; in such a
  list only the name and label columns name a row, so a word of a description cell does not. A box
  of two columns takes room only for a question about the set. When the list is not shown whole
  and the question writes a value that repeats down one of its columns (a category or a year), all
  the rows carrying it are shown, as `[All N rows with X shown; ...]`: any of two values of one
  column, both of values from two. Rows of the list that are left out are counted as omitted. A
  list that cannot be shown either way keeps the selection as it was. A cell of a shown list is written as its text (`[Name](https://host/page)` is `Name`, a
  picture is dropped); widths are still counted with the link marks, because that is where the
  long-cell test was tuned and a list of dates and places stays a grid when its links are
  written as text. The list is read from the source table lines. The row parser keeps four
  lines under a row; it used to drop a longer run of lines with an empty first cell without a
  mark, in a focused read and in the omitted-rows count. Such a run now continues as further
  rows under the same label, so what does not fit is counted in "N table rows omitted" and the
  reply names `save`.

  Measured on 2026-12-18 with the final code, against main as it stood that day, each run on a copy
  of one stored cache and no network unless said.

  - 43 calls from 11 cases (9 scored, on their decisive calls): the answer was present in 2 of 9
    on main and in 5 of 9 with this change; none lost it. Gained: `9d5b346b1a:1` (a table cut to
    its opening rows), `ff122a53d1:0` (a batch read of 23,688 characters holding 44 of 81 rows,
    now 9,269 holding all 81) and `b9d6a33038:4` (a title used by three sections now lists the
    other two). The median reply of the 43 grew from 4,149 to 5,029 characters.
  - 119 cached controls: answer present 74 in the recorded run of main, 73 in a run of main made
    at the same time, 73 with this change; the one difference is a call whose stored copy had
    expired and whose re-read failed to resolve the host in both builds (`b2f7cbd143:1`), so
    against the same-time run no answer was lost or gained. Median reply 3,459 characters in the
    recorded run, 3,453 in the new run of main, 3,309 with this change (-4.3% and -4.2%); 9 of
    119 replies differ from the new run of main.
  - 8 controls with no stored copy, read live and alternating the builds: answer present 2 and 2,
    median 378 and 379 characters. One consent-gated page was read four times (a consent
    wall once, 1,228 words once and 1,090 words twice), so its length is not a clean comparison
    of the builds; the answer was present in all four reads.
  - The bar set beforehand was +3 answers on the 9 scored cases. The count reported was +2 (the
    two answers recovered from rows, `9d5b346b1a:1` and `ff122a53d1:0`); the anchor of
    `b9d6a33038:4`, which lists the other sections of a repeated title, also passes in the final
    replay and is not in that +2. The bar was not met on the +2; the owner decided to ship it.

  Two live runs of the base build differ in 33 of 150 replies. A first version lost two
  controls: it kept no column of names when the first column was a rank, and it left a grid of
  long cells as a column of names only. Both are fixed, each with a test. Writing links as text
  re-opened the second (the link marks had been counted in the width of a cell); a test pins it.

### Links in replies

Over 124 real `scrape` replies 37% of the characters were link addresses: 8% were links back to the page itself (footnote marks such as `[\[38\]](https://host/page#cite_note-38)`) and 12% were the page's own `https://host` before every link. On link-heavy reference pages addresses were 45 to 60% of the text, and a reply with a query has 4,600 characters. So the inline text of a `scrape` or `batch_scrape` reply (with or without `query` or `section`) writes links shorter, and only there:

- A link to the page itself keeps its label and loses its address (`[38]`); a link to another client-side route of the same document (`#/south` on `#/north`) is another page and keeps it. A link to the page's own origin, the one in `final_url`, is written from the root (`[Kyiv](/wiki/Kyiv)`). Links to other hosts, schemes and ports stay as they are, and so do images (`images=true` lists them with full addresses), anything inside a code span or fenced code, and a link whose label is empty or would start a heading or list once its brackets were gone.
- When at least one address was shortened the header says it once: `Links starting with / are on https://host; links to this page show only their text.`
- The stored document, the cache, `save` and `-o` files, JSON output, `outline`, `map`, crawls, the library, records, data files, `search` and `evidence` keep absolute links (section 5), except the footnote marks below.
- Quoted passages drop the address of a footnote mark, in `evidence`, in `search`'s page passages and in any read with a `query`, the command line's included: a link that shows only a number, a letter or "note 3", in square brackets or not, and leads to a place (`#...`) in the same page is written as that mark (`[23]`; a label without brackets gets them where it would join the text before it, so `400.[1]` never reads `400.1`). Such addresses were 1.7 to 3.6% of all `evidence` text and no recorded agent followed one. A mark that leads to another page, an in-page link with words, code and the notes' own text stay, and this rule leaves a read without a query as it was. The passages are ranked and cut on the stored text; the room they fill is measured as shown, so what the addresses took holds more text, and offsets still count the stored page.
- `max_chars` and the 4,600 and 8,500 character budgets count the characters shown. Without a query a page ends where its shown text fills `max_chars`, never inside a shortened link. `offset`, the printed range ("Characters 2,093-10,468 of 41,739") and the total always count the stored document, so continuing from a printed offset misses and repeats nothing. With a query the budget (4,600, or 8,500 when the rules above widen it) is decided on the stored text exactly as before, and the passages are ranked on the stored text, so ranking sees the words it always saw. If the page has shortened links, the selection is then repeated with room grown by the page's own ratio of stored to shown characters, and kept when it shows more than the first one and no more than the budget (at most three more selections, `output/link_text.py`). Where the passages already fit, as on most documentation pages, the content is the same and the reply is shorter. "In context" offsets point into the stored page.
- A root-relative address passed back to `scrape` fails with `unsupported_scheme` and advice to add the host (`https://HOST/wiki/Page`); the host is the one named in the reply's header.

The rules are in `output/link_text.py`; they reuse the matcher of `strip_links` (`output/sections.py`).

### Lean replies

The same facts in fewer characters. All of it changes one reply's text only, after the text was
chosen and cut: the stored document, the cache, saved files, JSON output and every printed offset
and total are as before.

- **Tables** (MCP replies; a person at the command line gets them as before). A Markdown table is
  written as `|a|b|` over `|-|-|`: no cell padding, no alignment colons, one hyphen a column. No
  cell's text changes. Only a header with a rule line of its own width under it, and the rows that
  follow, count as a table, outside fenced code and indented less than four spaces; a boxed diagram
  or a column layout in plain text keeps its spaces (`output/lean_tables.py`).
- **The route line.** `Network route:` is left out of a successful read that went only `direct`.
  Every other line of hearth's own stays. The address in a `Next:` line is what the next call needs,
  so it stays whole, and so do warnings, status, cache age, what was left out and how to get it, and
  the markers around page text.
- **Measured.** On hearth's 120 readable stored eval pages the table rule took 0.6% of the characters
  of first replies (31 pages), the route line 0.1%. Replayed over the recorded hard questions on
  2026-12-22 and counted with a Qwen3 tokenizer (two recordings, not the agent's own model), the
  table rule took 1.3 to 1.7% of the input tokens. No model was asked, so this is an estimate.
- **Link addresses all stay.** Leaving out the addresses that share no word with what the session
  asked took another 2.7 to 3.5%, mostly in a few long sessions, and hid 21 links the eval cases
  require.
- **Text shown before is not replaced by a pointer across calls.** The daemon cannot tell whether an
  earlier reply is still in the agent's context: the client compacts or clears a conversation
  without telling an MCP server. Repeated passages are still folded within one reply (above).

### Structured reads

**JSON and XML** (`answers/data/reply.py`, `answers/data/json_records.py`, `answers/data/json_facts.py`, `answers/data/json_rows.py`,
`answers/data/json_object.py`, `answers/data/xml_lists.py`). A reply shows the records, not a shape with one sample. The records are the
top-level array or the one array of objects holding most of the document, under envelopes at
any depth (`results`, `message.items`, `features`, a `[metadata, records]` pair); an object
with many fields or a title-like field is a record itself. One line per record in source
order with its position, under a header naming `N of M records shown`, the source's stated
totals and its paging controls. A total keeps the qualifier beside it: `hits.total` with
`relation: "gte"` reads "at least 10,000 (hits.total.value; relation gte)"; `approximate`,
`estimated`, `lower_bound`, `accuracy`, `exact` and `exhaustive` fields and names such as
`estimatedTotalHits` are read the same way, and any qualifier is printed literally. "in all" is said only
for one total; several numbers (`count` and `total`) are named by path as "several counts", and a number equal to the records
shown while the source offers a next page is not given as the total. The record's name leads, then what it is about, then the
other fields as `key: value`, nested ones by path; lists show three items and a count. Epoch
times in time-named fields are shown as ISO UTC and the header says which. Fields present in
most records win the room; fields empty everywhere or left out are named, nothing is dropped
silently. A question naming fields fills the requested columns across rows before adding
optional columns. Its offset continues the same view. A full record name in the question can
select a record beyond the first page even without quotes. A selection answers in one reply
and explains when it cannot use an offset. A question that picks records
(an identifier, a quoted value, a glob, a date window, `newest`, a `$` path such as
`$.results[0]`) gets the selection reply. A key in brackets may stand in double or single quotes. A resolved path such as `info.requires_dist` returns its value before sibling arrays are considered. One large object is
shown as labelled leaves by path within 3,000 characters. Every other list in the answer is
named with its path and length (`Other lists: $.items (40 records), $.tags (3 values)`), and a
small list of records is shown under its own header when it fits the room left; a later page of the
first list only names them. An empty list is said in words ("The source answered with an empty list
($.results): no record matched this request.") only when the document is a result envelope: a
total, paging controls, links or a search echo beside it, nothing that describes a thing, and no
other content. An empty list under a records name in a record (`{"title": ..., "notes": []}`) or
beside other content (`{"product": {...}, "history": {"entries": []}}`) is one field of that
document: it is shown as an object and the empty child is named ("$.notes is an empty list.").
XML lists (Atom entries, RSS items) use the same rows. **SDMX-JSON** data messages
(`answers/data/sdmx_json.py`) are one row per observation with the varying dimensions' labels, period,
value and unit, and what is the same in every row said once. `offset` counts records
(`Next records: offset=25`); `save` to a `.json`, `.xml`, `.atom` or `.rss` path writes the exact
body received. A site adapter's own view is not JSON content and reads as it is.

**Filtering workbook rows.** Once a sheet has a header and the question fixes values
in named columns, the reader checks those cells first. It can skip decoding the other
values in a rejected row only when all cell addresses agree with their positions.
It still tracks shared formulas, row counts and the deadline. Every sheet infers its own
columns. Sparse rows and uncertain keys go through the full decoder.

**Data files.** CSV, TSV, XLSX, zipped and gzipped data addresses are tables
(`engine/table/delimited.py`, `engine/table/text.py`, `engine/table/header.py`, `engine/table/archive.py`, `engine/table/rows.py`,
`engine/table/bind.py`, `engine/table/keyed_rows.py`). A text body is a table when most of its first 200 records
share one width under `,`, tab, `;` or `|` (2 when the server calls it CSV, 3 otherwise, so a
log is not a table). The media types that name CSV or TSV are one list (`DECLARED_TYPES`) for both
routes: a download, which may be far over the 5 MiB inline cap, and a body read inline. An address that does not
say what it serves (a portal's `.../items/ID/csv`) is recognised by the response: a CSV or TSV media type, or a
generic one with a `.csv`, `.tsv` or `.xlsx` name in `Content-Disposition` or in the final address. Over 5 MiB,
the page read stops (at the headers, when the length is declared) and the file goes to the table reader
(`DataFile`, `engine/direct/client.py`), by plain HTTP and from Chrome alike; smaller files are read as before. A TSV is
what its media type, its attachment name, its address (`.tsv`, `.tsv.gz`) or its zip member says;
it is read by its tabs when most of the sample splits into one width at them, so commas inside
its fields ("Doe, Jane") do not make the comma its separator. Any other file is sniffed.
`header=absent` on a CSV media type (RFC 4180, section 3) says the first record is data: the
columns are then named "Column 1", "Column 2" and so on, in a scan, a preview and a save alike.
Otherwise the header is the first of the top 64 rows filling half the widest row,
so a title block above it is skipped. A row right below it that only labels blank or spanned
header cells, fills every cell of a span it touches with distinct labels (text, or a year) and
leaves cells the rows after it fill is a second header row: "Population Estimate (as of July 1)"
over 2020 to 2023 names four columns "Population Estimate (as of July 1) 2023" and so on, with no
group label the year alone. A data row with blank first cells is not one. A read with a question streams the whole file to a
private temporary file (up to 96 MiB; a declared length over that is refused with
`size_limit` before any byte is read) and a subprocess scans every record within the deadline:

- Rows are ranked by how many of the question's words their labels hold. A question in parts
  (commas, "and", "or") keeps every key it names, and a name no row holds is said ("No row
  names: Fresno."). Lowercase function words are ignored, as is question phrasing; file-order requests show matches in source order.
- A column name followed by a value binds it ("RTE 205 CNTY QZ" is the rows whose RTE is 205
  and CNTY is QZ); bindings on one column are alternatives, on different columns all hold. The
  value may follow a link word ("Rank is 50", "Rank = 50", "Rank: 50"), or come before a column
  with no value after it when a link joins them ("50 in column Rank", "50 in the Rank column";
  a word needs "in column"). A bare number right before a column name ("50 Rank", "48 49 50
  Rank", "50th Rank") binds only when the reading without it found no row, so a question that
  already finds its rows ("2020 Population") keeps its answer.
- A comparison the question states is never relaxed into a match: a link ("Rank is 50"), or a
  number right after a numeric column ("RTE 999", "ID 9007199254740993"; numbers compare
  exactly, `084` equals `84`). When no row holds it the reply is "Rows: 0 matched" with "No row
  has RTE 999.", and when each condition has rows but none has all of them, "No row satisfies
  both City Denver and State MA." The looser readings are kept, each said: a word after a
  column ("TOT_TRK_AADT QZ", "Area harvested") and a year after a column that does not date
  its rows ("Production 2020") are read as row words when no row holds them as the column's
  value, and a value no row holds at all is said ("No row has Production 2020; its words were
  read as row values."). A save carries the same sentences after its row count, so a relaxed
  reading is never counted as a match without them.
- A year the question asks for selects its column (also one a two-row header labels), and asked columns come first; a row too
  wide for 12 columns comes as `column: value` lines; a long table shows its value column with the series unit when declared.
- A year, month, day or range the question writes also selects the rows whose date cell lies in it (`2023` finds
  `2023-05-01`, `2023-02 to 2023-05` four months), said as "Matched by date: 2023 in month."; a column of plain years
  decides before a date column, and `2023.0` is 2023 while `20230` and `0.2023` are not. An asked year no matched row is
  dated by is said ("No matched row is dated 2020.").
- A sheet whose title the question writes out (two words or more, or one beside "sheet" or "tab") is searched alone, said
  as "Only sheet X, as asked; 9 not searched."; when it holds no match, every sheet is searched.
- When no measure is named, the matched rows carry the file's values: other columns join up to 12, numbers first, a column
  per year from the latest, and the rest are named after "Columns not shown:". More than 12 asked columns are all shown
  when they fit. Either may cost a reply that is already cut some of its rows, never one that held them all. Group rows
  above a header whose labels repeat ("Number", "Percent") join its names.
- At most 12 rows and 12 columns (more when the question names more) within the smaller of `max_chars` and 2,400 characters by
  default; a larger `max_chars` shows more rows (up to 1,000), and `offset` continues the
  consecutive matches even for CSV or XLSX discovered by content. Query a column name alone to page its rows. For workbooks and data-file URLs, `save` writes all rows or every match (up to
  20,000), as CSV for a `.csv` path or Markdown tables otherwise, and says "PARTIAL" with the
  reason when a limit stopped it. A CSV or TSV read inline at an address with no data-file name
  is saved the same way, never as the page text with front matter. A save counts the formula cells
  written as `[no saved result: ...]` marks.
  A CSV holds each cell as the source wrote it (a pipe, a run
  of spaces and a newline are data; only a text cell a spreadsheet would run as a formula is
  prefixed with an apostrophe), a matched row is saved whole even when the reply drew it as
  year lines, and a count cut short by a stopped scan reads "at least".
- A zip's largest data member is scanned as it inflates; a whole read over the 5 MiB inline cap
  answers with the file's size, its columns and first rows and how to query it. A size refusal
  is always `size_limit`, never a network error.
- At most two table lookups download and scan at once per daemon; batch, `scrape_top` and
  `evidence` use their query for tables too, and projections stay out of the page caches.

### Output

Web content in a tool result is delimited and labelled as untrusted. Paging states truncation
at the top and bottom with the next `offset`. Paths given to `save`, `map` (`save_to`) and `crawl` (`out_dir`) must resolve inside the
working directory, the system temp directories, `~/.hearth/out` or roots added in config. An
index longer than 30 pages comes back as counts, failures and the path of the full `index.md`.

### The offer kinds are optional

The priced-offer kinds (`offers/cars/`, `offers/homes/`, `offers/jobs/`, `offers/products/`, `offers/availability/`, `offers/__init__.py`,
`offers/cli_cars.py`, `offers/cli_offers.py`, `daemon/offer_*.py`, `offers/availability/types.py`) sit
behind one seam. The rest of `src/hearth`, the core, imports none of them, and
`tests/unit/test_import_layers.py` fails on such an import. `registry.py` imports `hearth.offers`
by name and keeps what its `register()` returns: the `offers` tool and its dispatch, the
`hearth offers` command group, and three page hooks of a browser read. A
`ModuleNotFoundError` naming that module or an offer package means the kinds are absent; any
other error propagates. Without them `all` lists sixteen tools, an `offers` call answers "The
priced-offer tools (offers) are not installed in this hearth.", and `hearth doctor` says so.

### Live offers

`search` and `scrape` serve ordinary research, and when a topic is hard to research that way
the fix belongs in the general reader. A topic earns a kind inside `offers` only when live
inventory sits behind sites' search forms and the answer needs offers joined across sites.
One flat schema keeps every kind's arguments and validates by `kind`: nested inputs would
make existing callers rewrite requests, and a conditional schema per kind would repeat
shared fields.

| Kind | Selectors and return |
|---|---|
| `flight`, `calendar`, `hotel`, `rental`, `car_rental`, `train` | `destination` and ISO `start`; dated fares, daily lows (up to 31 days), rooms, homes, rental quotes, London–Paris fares |
| `car_sale` | Make, model, trim, years, miles, price bounds, place, `limit` (at most 20); listings, `sort=value` against the expected ask |
| `car_check` | One listing, one VIN, or the car's attributes and ask; a combined report or one `topic` |
| `car_compare` | Two to five listings or VINs against one set of comparables |
| `car_model` | Model records by `topic`: value, depreciation, cost, problems, recalls, complaints, investigations, safety, economy, MSRP, incentives |
| `home_rent`, `home_sale`, `home_check` | Place, beds, baths, features, price bounds; listings, recent sales, or one home's position among comparables |
| `product` | `model` (or `query` for a kind of product); one product's offers across stores |
| `job` | `query` as a title, `employer`, place, pay floor; postings across job sites and the employer's board |

The offer kinds read public pages and site data with paid fallback off. They never log in,
book, add to a cart or submit forms. Requests are paced per host and back off on rate limits.
Car, housing, job and public product reads share a bounded pool per call (`daemon/offer_reads.PublicReads`);
travel builds dated public requests. A row cites its source and read time. Contacts (agents, landlords, recruiters, sellers) are
never kept. Add a kind in `offers/__init__.py`, map it in its daemon module and test it through
`server.call_tool`. [USAGE.md](USAGE.md#travel-availability) shows calls.

### Travel availability

A result counts only when the source's own final URL, active search controls or completed
search state establish the request, and each card is checked before sorting and limiting.
Flight cards from KAYAK are verified against the page's completed response (passenger, dated
segments, price); Google Flights answers when KAYAK has no matching card. Hotels come from
Booking.com's search state tied to rendered cards; a named-hotel comparison follows the
official site's booking engine when it is supported. For flight and calendar lookups, a rate limit pauses the source for ten minutes. An unfinished list or timeout
pauses that search for ten minutes. [Panel](evals/availability-2026-11-23.md) ·
[Round 3](evals/availability-round3.md).

### US car research

Car kinds read the provider families of section 6 (US car sources). A call shares eight reads
across providers, two hosts at once and two spaced reads a host; a refusal ends that
publisher's queue, is remembered ten minutes, and three in a row hold the publisher for 24
hours (`car-refusals.json`). A model named with a variant word (Hybrid, PHEV, EV) reads the
base model's pages first and keeps variant rows (`offers.cars.marketplaces.alternate.model_search`). A VIN joins a
car's offers across platforms. Fair price fits advertised cash asks by model year, mileage
and trim, needs 25 exact-mileage cars over a 20,000-mile span, reports its typical error, and
names where its comparables came from. Depreciation takes one year or up to 11; NHTSA records
up to 12 model years a call. Auction sold comparables use confirmed sales only.

### Product offers

`offers/products/` answers what one product costs at several stores
(`offers.products.service.research(query, read) -> ProductReport`, kind `product`). Store search
pages (Walmart, Best Buy, Target, Newegg, B&H, Bing Shopping's organic grid) are read once,
again with a second wording only when none showed the product. Identity decides every row: a
stated model number must agree, otherwise the title must hold every word of the make and
model; accessories, bundles, parts, other tiers ("Pro", "Max") and carrier-locked phones are
counted and left out. Store prices require the requested variant and condition. Unstated condition counts as new only for the store’s own stock and is labelled. Unresolved ranges and withdrawn offers are excluded.
Matching offers with an unverified condition or seller appear with aggregator leads, outside store-price statistics. A lower aggregator price is shown separately, and an offer far below its variant's median
is flagged. Pickup and store stock are left out: each page answers them for a store it chose
itself. A kind of product (`query`) names the cheapest three distinct products, never one. A store whose search refuses the public reader can be read once through
the user's connected browser only when its origin is in `[connected_offers_search]`, off by
default, because such a search lands in that account's history.

### Job postings

`offers/jobs/` answers job searches (`offers.jobs.service.research(query, read) -> JobReport`, kind `job`).
With `employer` it reads the employer's board feed (Greenhouse, Ashby, Lever, SmartRecruiters,
tried in that order, up to 24 MB as JSON), and it reads job sites (Indeed's first page,
SimplyHired, Built In, USAJOBS, Remote OK). LinkedIn is never asked. Every query word must be
in a title after spellings and short forms are folded alike; a close match is marked and
listed after. Pay is kept only as a posting states it, a ceiling apart from its range, and
for shown rows without pay the posting itself is read (at most 8 reads). Listings join by
number, or by employer, title and place; a site listing missing from a fully read board is
left out, and closed postings are dropped and counted. Each source line says how many
postings it states against how many were read (`offers/jobs/lines.py`).

### US housing listings

`home_rent` and `home_sale` read Redfin, Zillow, Trulia, HotPads, Zumper and Rent. (and, for
recent sales in one region, its MLS's public site), at most ten reads a call. A walled page
gives no rows, and a page that lands on another place is a miss, named in the source line. A
listing's place is checked by its own ZIP, distance or the site's own neighbourhood data. The
same unit on two sites is one home with two offers (street, unit and ZIP agree); a building's
starting price ("from") is never a unit's rent. `home_compare` is not built: comparables for
several homes in different places pass the per-call read cap.

### CLI

`hearth scrape | outline | search | evidence | batch-search | batch-scrape | changes | map |
crawl | crawl-status | mcp | setup | doctor | stats | reads | unlock | passes | eval | daemon | library
| cache | browser | recovery | offers`. `passes` has no MCP tool. The `unlock` tool opens the
window for an agent; `hearth unlock` opens it for a person who asked, for any page. `outline`, `evidence`, `batch-scrape`, `map`, `crawl` and `changes` accept `--no-fallback --browser public` to exclude paid and signed-in reads.

### Library

`hearth.engine.Engine` is an async context manager; `await engine.scrape(url,
hearth.ScrapeOptions())` reads in-process, without the daemon.

### Docs library

Documentation an agent consults repeatedly is mirrored as Markdown files in
`$HEARTH_HOME/library`, where the agent's own Grep and Read tools work and `library_search`
ranks sections (`library/`). Every add or refresh writes a new generation, and older ones are
pruned only once a newer one completes, so a failed refresh never removes live docs. A folder
URL mirrors the folder, a page URL its named siblings. `index.db` is SQLite FTS5 over each
heading's text (headings 4:1); a hit gives the heading path, `file:first-last` and the URL. `library.max_bytes` (2 GiB) evicts whole
mirrors least recently searched first. `library_sync` mirrors a project's direct dependencies
at their locked versions (`uv.lock`, `requirements*.txt`, `package-lock.json`, `Cargo.lock`,
`go.mod`). `AGENTS.md` in the library lists what is mirrored; agent configuration is never
edited.

### Package changes

`changes` answers "what was released since my training cutoff, and what did the project say"
from the registry, the project’s GitHub releases and changelogs they link within the repository
(`engine/changes/`, `changes/`). Targets are `pypi:<name>`, `npm:<name>`,
`github:<owner>/<repo>` or their page URLs; a bare name is refused, because the same name
exists in several registries. A runtime named alone (`python`, `node`, `go`, `rust`,
`postgresql`, `kubernetes`, `php`, `ruby`) gets its release record (section 10, Publisher
records named by the question). Without `since` the reply gives the current and previous versions with dates,
the source and the call for notes. Versions are ordered within a line. Other lines released the same day are named separately.
Registry versions are joined to GitHub releases and linked changelogs. A capped listing allows four priority tag reads and marks unread notes.
Yanked versions are omitted. A final can carry missing migration notes labelled with their pre-release of origin. Fitting `max_chars` ranks newest,
major, minor and patch releases, keeps breaking/migration sections under parent headings, and
collapses left-out runs. Only `pypi.org`, `registry.npmjs.org`, `api.github.com` and `raw.githubusercontent.com` are asked.

## 9. Daemon

- `hearthd` serves FastAPI over the shared `~/.hearth/run/hearthd.sock` (mode 0600). A home too
  deep for a Unix socket path keeps only the socket in a user-owned `/tmp/hearth-<uid>/`.
- On Windows the daemon binds a random port of `127.0.0.1` exclusively and publishes the port and a
  256-bit token in `run/hearthd.endpoint`. Requests without the token get 401 before routing. A
  client trusts the file only while a daemon holds the home lock, and the daemon marks it closing
  before it drains. Windows locks are not inherited, so the starter keeps the startup lock until the
  daemon answers. The daemon is started through a helper that exits, because Claude Code ends the
  process tree below a stdio server. `_HEARTH_LOOPBACK=1` runs this form on macOS and Linux.
- A starter takes the home lock and passes it to the detached daemon through exit. It waits up to
  45 s for `/v1/health`, which carries the code version, build and policy identity (section 7,
  Daemon identity); a daemon that exits is reported at once. It drains on socket loss or after 30
  idle minutes, never while a crawl runs or an unlock window is open.
- A daemon that outlives its macOS login session cannot launch Chrome: on 2026-12-08, after a
  login-session restart, every launch failed with `kLSNoExecutableErr` (-10827) until the daemon
  was replaced by hand. The daemon compares its audit session with the live GUI sessions in the
  system configuration store and reports the result in an `X-Hearth-Login-Session` header on
  `/v1/health` (checked at most every 2 s; `daemon/login_session.py`). A client that makes the
  same check for itself and finds its own session live replaces such a daemon before it sends
  the request, as it would after an update. A client in an ended session keeps the daemon,
  because a daemon it started would inherit that session. When `pgrep` cannot list processes
  there, the daemon finds its browsers through psutil so that it can still stop cleanly.
- `/v1/reply/tools/{name}` returns finished text and the CLI failure flag. `/v1/reply/catalog/{tool_set}`
  returns definitions. The raw routes, models and health reply stay compatible. A legacy MCP peer can get
  one restart reminder from a raw scrape, batch or batch-search reply.
- Stdio tries to hold packaged declarations and shop layouts before initialize. The initialized notification or first list or call starts a worker.
  It retries the data even if registration fails, warning once on failure. Once optional tools resolve, it loads the daemon client
  (lifecycle, wire models and HTTP transport). The CLI registers its commands earlier. All lists wait for discovery.
  Calls wait for the full load, including batch recovery, only if discovery succeeds. On an unchanged build, a code failure warns and calls import on demand.
  A whole client follows updates. An incomplete client with a changed build drains its stdio replies and exits on a call. Lists can use held definitions.
- On macOS and Linux `hearth mcp` answers a session's opening requests (`initialize` or
  `server/discover`, `subscriptions/listen` and the lists) from `mcp-opening.json` in the home while
  the server imports, and SIGINT ends it at once. An answer is used only for the same request,
  arguments, `HEARTH_*` variables, `config.toml`, machine policy and Python, and while no loaded
  module, the packaged declarations, the installed packages or a checkout's HEAD have changed. The server
  still gets every line; a reply that differs from the one sent replaces it and announces a changed
  list. A daemon's list that differs from the packaged one is not stored.
- The daemon build ID covers Python files. Browser reads use the current ad-host list,
  and search checks the ranker file's version before ranking.
- Pages are decoded and turned into text in worker threads, which share Python's interpreter lock
  with the event loop. The daemon lets a thread keep it for 0.2 ms, not Python's 5 ms, while the
  loop waits: beside four pages a 280 KB local download took 797 ms at the median with the default
  and 48 ms with 0.2 ms, with as many pages done (2026-12-21).
- Health answers outside the browser lease. Leases are counted on the event loop apart from
  the Chrome lock, which covers only launches, context setup and teardown; under heavy local
  load (`tests/support/daemon_load.py`) health had waited on that lock past the client's
  one-second limit.
- Pages share the browser tab pool. Within a batch a host gets one pending first navigation.
  Standalone reads and prepared deep searches share a limit per host. They take a place
  before opening a tab, leaving one for a different host when the pool has more than one.
  The host gate controls dispatch. Timeout replies show reader wait, host wait and time in transfers or navigation.
- `/v1/batch` has 120 seconds from receipt, queueing included; each page keeps its own read
  budget. At the deadline unfinished reads are cancelled, finished documents kept, and each
  outstanding URL marked timed out or unstarted (an unstarted page that shared its host with
  the batch says so). Clients that ask for `application/x-ndjson` receive indexed documents as
  they finish; a client whose transfer ends early keeps what it received and names what it
  did not.
- `/v1/evidence` and `/v1/evidence-read` share one wall-clock deadline and reserve 0.25 s for the reply. They cancel searches and reads on disconnect (section 10, Evidence for a question), as does a streamed batch.
  Other requests can finish after the caller leaves. A retry can use the committed reading.
- SQLite commits readings and retained inputs before the reply (lifetimes in section 4). The 30 s timer at startup or after a write usually removes expired rows within a minute, then checks capacity.
  Maintenance yields to writers, zeroes deleted content and truncates old WAL frames once readers release them.
  The database, WAL, SHM and both locks are 0600. `hearth cache clear` removes readings, retained inputs, table sources and searches.
- On shutdown the daemon records its browser identities before closing the engine and
  verifies executable, profile and process identity before signalling anything. Orphaned
  Chrome instances of a dead daemon are found by their profile marker and reaped.
- `logs/hearthd.jsonl` records request metadata, read steps and Hearth diagnostic messages (10 MB, three backups, mode 0600). Messages keep up to 128 characters of exception classes, Chromium network error codes, internal labels, counts and URL origins. Tracebacks give classes and up to 16 frame locations. Each request row includes `in_flight` at arrival. The middleware records `http_status` for error responses and `ended` when a handler raises or is cancelled. Batches count returned unread pages by cause in `page_kinds`.
- `logs/reads/reads-YYYY-MM-DD.jsonl` records each page's hosts, UTC start, duration, tier, status, block, cache hit, words and egress. Searches record their result count and status.
  Each row includes the surface, command and socket peer's process chain. `hearth reads` groups the records. The daemon retains 90 UTC dates with mode 0600 (see SECURITY.md).
- `hearth stats` reads the log: page reads split into read, refused by the site and failed (by status), scrapes that ended before a read, batch pages, searches and evidence calls, by tier and by the hosts with a failed or refused read.
  `hearth doctor` checks Chrome, the daemon, the cache, a fresh read of `https://example.com`,
  PDF OCR, HTTP first and one search; `--verbose` adds policy, routing and each engine,
  `--quick` lists engines without a query.

## 10. Search

### Engines and fusion

- Keenable (`search/keenable.py`, `search/primary.py`) is asked first and alone by every search that
  names no engine and no category but `general`, including each one `evidence`, `batch_search`,
  deep and comparison searches make. On by default, the owner's decision of 2026-12-27: on 60 harder
  questions its first five results showed the answer 59 times, the four engines together 44 (55 with
  its previews cut to their length), at a median of 0.38 s against about 1.3 s; in that run
  DuckDuckGo failed 60 of 60, Yahoo 36 and Naver 9. `disabled_engines = ["keenable"]` is the whole
  off switch: nothing is sent, and SearXNG's settings and the search are as before.
  Alone, its order is kept: no ranker and no quoted-phrase or period reordering. The other engines
  are asked too when it fails, has no answer 1.2 s after the start (it is still waited for, as a
  straggler once the others have rows), gives fewer than 3 usable results, or none holds half of the
  query's topic words. Their answer alone keeps the learned order; with Keenable's rows it is merged
  by the fusion formula. The reply says why, in a warning, which also keeps it out of the cache.
  A 429 rests it until `Retry-After`; a spent monthly budget rests it 6 h, then one search probes;
  other failures rest it as they do any engine (`search/resting.py`). Its requests take five slots
  of their own, not SearXNG's paced starts. hearth calls the API itself: SearXNG's `json_engine`
  formats the query into a JSON body without escaping it, and a key would have to be written into
  the settings file.
- Keenable's previews are long because they save page reads: on 60 questions the answer stood in the
  first result's preview 38 times at 250 characters, 49 at 600, 56 at 2,000, and in the first three
  48, 57 and 59. `search/previews.py` strips markup and control characters on arrival and cuts, last,
  to 2,000 characters for the first three results shown and 400 for the rest, at a sentence or word
  end with a mark. Ranking and checks read the longer text. `batch_search` keeps its reply limit and
  lengthens each query's first preview before the others.
- The other engines: SearXNG's JSON API. On macOS and Linux it is a child process of the
  daemon (`daemon/searxng.py`): setup installs the pinned commit in an environment of its own, and it
  stays a separate, unmodified AGPL program reached over HTTP. An httpx transport starts it with
  the first request (under a second, about 85 MB, so nothing starts for a session that only reads), sends each
  request to that start's own port, restarts it after a crash or a changed `disabled_engines`, and
  gives up after three failures in five minutes. `daemon/searxng_main.py` runs inside SearXNG's
  Python: it ends the process when the daemon's pipe closes, so a killed daemon leaves no orphan, and first limits
  it with the macOS sandbox or, on Linux, Landlock and seccomp (SECURITY.md has the limits; a
  system without them runs it unlimited and doctor warns). hearth writes the settings to, and trusts,
  only `search/program-control`, which the process can read and not write. Each start gets a new
  folder to write in, and the last one is removed unread. That folder also marks
  the choice: once it exists, search never goes to the default address, even if the program is incomplete. SearXNG's error output names queries, so only its last 4,000 characters are kept, in memory.
  On Windows (SearXNG imports `pwd`), for a home whose setup made a container, and at an address the
  person set, the backend is `search.searxng_url`; the packaged compose file pins the same
  release by a dated tag. The engine list is curated
  (`src/hearth/setup/data/searxng/settings.yml`, whose comments hold the measurement behind
  each engine). A query with CJK characters goes to `search.cjk_engines` when that is set.
- Hearth asks each engine for its list separately and resolves `categories` locally. With `--site`
  it combines the operator query with the original query filtered to the site. The two are asked
  together when the last answer of every engine asked was normal and no other query is running or
  queued (`asking.Asking.both`, `backend.SearxngBackend.takes_both`); otherwise the second follows
  the first and goes only to engines that did not refuse it. Asked together, what an engine answers
  to the second is dropped when its first answer was a refusal, so the listing is the one asking in
  turn would give. Why: in turn, a `site` search waited for two rounds (2026-12-21, one recorded
  call: 2.58 s, the first round done at 1.45 s). The cost: an engine's first refusal is met by two
  requests instead of one, and a search that arrives just after finds both starts used.
  CLI JSON includes each engine's best rank per page. When both forms return on-site listings, their best positions enter the fusion formula.
  With `--site` or an unquoted inline `site:` restriction, the content filter uses the
  excerpt covering the most distinct query words. An inline quoted search retains its
  original title and excerpt for phrase matching.
- A site restriction (`--site` or an unquoted inline `site:HOST`) that leaves no result after the
  host and content-word filters gets one more search (`search/client.py`, `parsing.host_form`): the
  query with each `site:HOST` operator replaced by the host written as a plain word (quoted phrases,
  `-site:` exclusions and tokens that are not hosts stay), asked of every engine that did not refuse
  an earlier form, with the same time window and without either early cutoff of the next paragraph
  (the engine that lists the host can be the slow one): it waits for every engine within the
  search's engine time (below). "Quoted" means any pair phrase matching reads: straight, curly,
  guillemet and CJK quotes, and a curly single-quoted phrase of two or more words; a `site:`
  inside one is text, so `Cobalt “how site:example.org works”` is one search, not a restriction.
  The host filter still keeps only that host's pages. The reply says the second search ran, and
  when it found a page, that the page came from it. When it found nothing, the reply says whether
  it listed nothing, failed (health names each engine's failure) or never began, and the last two
  say the empty listing is not a finding (`search/asking.py`).
  One retry per search; a search with any matching page on the host is not retried. An engine's
  health counts every form it was asked (`forms.form_health`). Why: engines read `site:` in their own
  way. On 2026-12-19, SearXNG as packaged, `site:zakon.rada.gov.ua` with Ukrainian words: Yahoo
  ignored the operator (10 of 10 rows off-site; on `site:docs.python.org` 8 of 10 off-site), Yandex answered
  nothing (0 rows in 5 probes on zakon.rada.gov.ua and rada.gov.ua, language `all` or `uk`, against
  6 of 6 on-site for docs.python.org), Naver listed one on-host row that shares no query word, and
  DuckDuckGo Web was sent plain words. Every row was off-site or shared no query word, and the host filter dropped
  them correctly; the filter was not the cause. Seven reported searches, same hour, before and
  after: one gained a page (reyestr.court.gov.ua, 0 to 1); five stayed empty (the host as a plain
  word returned no on-host row that shares a query word; for a one-word query alone, 0 of 4 engines
  listed the host); one varied from run to run on both builds (1, 1 before; 0, 0, 1 after). Eight
  other `site:` searches and four plain ones returned the same counts except one (7 and 6) and the
  same first three hosts except one third host, none with a second search (engine variance).
  Hearth cannot find a page that none of the four default engines lists; an engine that
  honours `site:` for the host (Google is refused with HTTP 403; one Brave probe returned no
  on-site row) would be the remaining lever.
- A search does not wait for a stalled engine: one with no answer `search.straggler_wait_s`
  (2.5 s) after the start is given up once more than half the engines have answered with a
  usable row: one credited to that engine (fusion drops the rest) and, for a site-scoped search,
  on the host (the filter drops the rest). An engine that returned only other engines' or
  other sites' rows has not answered, and cannot be what cancels the engine whose page is valid.
  Its health line gives the elapsed wait and identifies Hearth's cutoff. On a plain,
  unscoped, non-deep default search, results from DuckDuckGo Web, Yandex and Yahoo shorten the
  cutoff to 0.30 s after the third answer, at least 1.35 s from the start. Four answers including
  DuckDuckGo Web and Yandex shorten it to 0.20 s after the fourth; only usable answers count.
  Both rules keep the earlier cutoff. If every engine finishes first, the search returns
  immediately.
- A search has `search.timeout_s` (15 s) of engine time, counted for each form from the moment it
  has a slot and its start, never from the call's arrival: a query that waited behind the other
  nine of a batch still has all of it when it begins. A second form (the other `--site` form, the
  host retry) runs in the time the earlier forms left, and ends when it is used up; the engines
  that have not answered are reported as stopped waiting. Two `--site` forms asked together each
  have the whole of it, and both are charged. Every form after the first also stops at
  the call's own limit (`FORMS_LIMIT_S`, 100 s, inside the batch's 110 s). A form still queued at
  either limit never ran: its engines are reported as not started in the health line
  ("one search form incomplete: not started: ...") and, for the host retry, in a warning. It is
  never an empty answer. Ten `site:` queries in one batch start twenty forms in 36 s.
- Fusion: a page's rank in one engine is its 1-based place after that engine's own
  duplicates; `score = len(ranks) * sum(1 / rank)`; ties break on the best rank, then engine
  order, then URL.
- Results are normalised and de-duplicated by canonical URL, which keeps a client-side route
  (`#/north`, `#!/south`) and drops a plain anchor (section 5, Addresses). Two engines that list two
  routes of one document give two results, each with its own title, quote, ranks and address;
  aliases, translations with `--site` and `evidence` copies compare routes the same way. For one
  page the quote is the one that holds the most of the query's quoted phrases, then covers most
  query words, then is longest, and a listing that holds a quoted phrase gives its own title with
  it; otherwise the title is the first engine's that has one. With an exact address both describe
  that page, so the pair is safe. (2026-12-19: one engine listed `app.html#/north` for March 12 and
  another `app.html#/south` for April 19; the merged result had the north title, the south quote
  and the bare address. Another engine's longer excerpt replaced the only one that held a quoted
  phrase, and the search then warned that no result had it.) A result attributed to an engine
  that was not asked is dropped (SearXNG answers an unknown engine name with its defaults). An
  engine's crawl-age prefix and recorded trailing “more” markers are removed from its snippet.
  Matching listings and publisher aliases share a slot, as do locale variants with `--site`. Listings of
  one script under different queries are different pages: only tracking parameters (`utm_*`, click
  identifiers) leave a page as it was, and any other (`?year=2024`) may select what is shown, so a
  bare address never takes a sibling's quote or address (2026-12-19: three years of one report were
  listed, and the bare address, the 2025 page, was returned with the 2024 quote and the 2023 page was
  dropped). A site restriction
  requires a host and content-word match; a time window checks up to `deep_results` pages and lists first the results whose publication and update dates all lie wholly inside its inclusive UTC bounds, then the rest in rank order with a line distinguishing an unconfirmed page date, an unfinished or omitted read, and a failed read (an engine's own date is named there, never trusted); it shows both dates when they disagree and drops a result only when every page date lies outside the bounds, whatever engine returned it; engines that cannot filter by date are asked without the window (the health line says so) and hearth checks the page dates itself, in rank order (12 replayed searches: 64 of 96 shown on topic against 16 on main).
- SearXNG's DuckDuckGo engine fails on every query with search syntax (quotes, `site:`,
  `word:`), which a large share of real agent queries use; that engine alone gets the plain
  words and its health line says `ok (asked for the plain words)`, a note, not a warning.
- Warn on zero pages or failure of every requested engine with measured coverage for the script. A failed, suspended, timed-out or cut-off request also warrants a warning
  when fewer distinct pages than requested return, or exactly one engine contributed on-topic pages and another missed its request. Cache healthy, warning-free engine listings for 15 minutes. A hit reads requested pages under current policy. A listing belongs to the service that answered it: its key holds a digest of `search.searxng_url`, so pointing hearth at another service starts from an empty cache.
- An engine that refuses without saying so rests (`search/resting.py`). DuckDuckGo sent HTTP 202
  with `{}` to every query on 2026-12-26; SearXNG called it a parsing error or an ordinary empty
  list and never paused the engine. Three refusals in a row, or empty lists where two other
  engines found pages for the same plain words, give it 5 minutes, doubled up to an hour after
  each failed try. Hearth does not change how it asks to get past a refusal.
- At most two searches are in flight per daemon, and a bucket of two starts refills every
  `search.min_interval_s` (2 s). Batch search has a 110-second deadline.
- `scrape_top=N` reads the first N results and passes `fallback` as `scrape` takes it.
- An engine the ranker was trained with but the search did not ask (Swisscows, removed after
  it refused every search) is ranked as one that failed (`ranker.unasked`).

### Order

A small learned model (`search/ranker.py`, weights in `search/ranker.json`) reorders the fused
results, and `max_results` cuts after it: 200 gradient-boosted trees of at most 23 leaves,
evaluated in pure Python (`search/trees.py`: all trees at once, as bits of one number, with the
sums a walk down each tree gives), so hearth carries no numerical dependency. Per
result it reads (`search/features.py`) each engine's reciprocal rank and whether it answered,
how many engines listed the page, the formula's score and place, how the query's words are
covered by title, snippet and URL (and BM25 over this search's results), the kind of site,
URL depth and length, results per host, and the shape of the query. It orders only searches
that asked the default general engines (or all but one) and got at least two answers; any
other search keeps the formula's order, as does a hearth whose model file is missing, and
`hearth doctor --verbose` says which order default searches get.

The trainer (`evals/ranking/train.py`) uses the public `evals/ranking/queries.jsonl` and
a separate query set outside the repository. A hash of each ID (`pool.held_out`) reserves
a third of the separate set for testing. The model file holds thresholds and leaf values
only, with no query text or URL. The trainer refuses
to write a model unless hearth's evaluator reproduces the trained scores and order. LightGBM,
XGBoost and CatBoost tuned the same way reached the same level, so LightGBM's settings were
taken (`PARAMS`): its trees need no converter and are the smallest. A neural reranker over
titles and snippets did worse than the formula, and a small language model reading the pages
added almost nothing at tens of seconds a query, so no model runs at search time.

After ranking, dated results can exchange places when a query names a year, a date or
"latest"; results with only an engine dateline or no date keep theirs. "Compare A, B and C ..." runs one search per item and
alternates the lists (`search/comparison.py`).

### Language and scripts

- **Language.** An explicit `lang` goes to every engine. Otherwise ASCII uses the engine default and non-ASCII uses `all`,
  except that DuckDuckGo Web receives a locale through Accept-Language when the letters support one.
  Ukrainian requires ї, є or ґ, or both і and и. Russian requires two distinct letters from ы, э, ё and ъ. Conflicting letters, Belarusian ў and lone ъ or і leave the locale undecided.
  Greek, Hebrew, Hangul, Kana (including words with ー) and Arabic text containing ة also supply a locale. Han alone and Urdu- or Persian-specific letters do not.
  An empty general engine suggests setting `lang` only when these rules recognize a locale and the caller left it unset.
  Yahoo uses a recognized language to filter results and a region to select a regional host. Under the English default
  it returned pages about one word of a multilingual query. Its `all` setting leaves the language unfiltered.
  Yandex sends `lang` for ten codes. Swisscows maps the code to a locale.
- **Words in every script** (`text/words.py`). A word is letters, digits and marks in any
  script; scripts written without spaces give overlapping character pairs; Latin, Greek and
  Cyrillic lose accents and case. An all-ASCII query keeps the ASCII pattern for itself and
  everything it is matched with, so the ranker sees the features it was trained on.
- **Off-topic engines** (`search/topic.py`). An engine qualifies when any one of its listings shares a topic word with the query. One shared word is not enough beside an engine that answered the whole question: with three or more topic words, all from scripts written with spaces, an engine that lists five or more pages, none holding more than half of them and all together at most two thirds, is off-topic when another engine lists two or more pages that hold at least 70%. On 2026-12-26 Yahoo answered many questions with pages about their first word alone.
  If no engine qualifies, all lists stay.
  Stems use up to five letters of a topic word (at least four NFD base letters or a character pair). Transliterated URL words count.
  When another list qualifies, a page unique to an unsupported list stays only if that page
  contains all the quoted phrases, up to two distinct pages per such engine. This keeps an exact short name such as "Go GC" eligible for
  a deep read without admitting unrelated pages from the same engine.
  Complete quoted phrases, folded across punctuation in the title, snippet or URL, precede partial matches. Curly single quotes require a multiword phrase bounded by whole words. Both tiers keep their existing order. A reply with no complete match names the quoted phrases in a warning.

### Deep search

For a date filter alone, stop waiting for lower-ranked pages once enough pages are
confirmed in range and every higher-ranked read has finished. A quoted phrase, a deep
search or a request to read the top pages can still change the order or fill a gap.
Those paths keep their normal wait.

When a full read replaces a glance with different text, dates or a different destination,
the attached page supplies the date check and page passage. If it drops out of the time
window, the next eligible listing can fill its place. One round of replacement reads may use
the remainder of `deep_timeout_s` measured from the first attachment, with paid fallback off.
If the limit is reached, the reply notes skipped full reads and keeps the listing as checked.

`deep=true` reads the first `search.deep_results` (10) results: cache first, then the ladder
under host policy, with the paid fallback refused and no copies (a copy would send every
blocked result of every deep search to an archive). Each read is a glance (section 5, Settle),
asked over plain HTTP first as an `evidence` page is: Chrome starts when that brings no passing
reading within `[evidence] render_after_s`, and a passing plain reading answers at once. With a
`time_range` every page is rendered, because some dates stand only in the render.
A plain request that fails takes a second start at its host, and a single read's starts are 1.0 to
1.5 s apart. So when several results share a host, they are asked over plain HTTP only where the
host's last plain reading passed the checks or, with none since the service started, where the
host is trusted. Each is asked after the one before it has passed; from the first that fails, and
on any other host, they are rendered at once. Without this rule, two of five script-drawn pages of one host were read in 10 s instead of
all five in 7.1 s (2026-12-24). In two recorded runs of 85 questions (2026-12-23) deep searches
had read 247 of 250 pages through Chrome and took 7.1 and 9.0 s at the median, where `evidence`
took 2.2 and 1.9 s.
All reads share `search.deep_timeout_s` (10 s, at most 15 so ten deep searches fit a batch),
two searches read at a time. The model then orders every result again with page evidence for
the pages read (readable, length, query coverage, quoted phrases, code blocks); it was trained
with nothing read, some read and all read, so a page not read is expected. A timeout, rate
limit, failed site API or unavailable route counts as not read. When at least three reads and
half of those that came back fail, the cause is the machine, not the pages: those reads are
not used and the reply warns. Each read result carries `Page: read, 1,840 words`, `Page:
nearly empty, 12 words` or `Page: unreadable, blocked (...)`, its best passage (`Page
passage:`, 1,200 characters) and its dates, in the snippet field (`search/snippet_parts.py`).

### Primary records in search

Search and evidence can list an SEC filing first when the query leads with an exact issuer
name or ticker and names one reporting period: an explicit 10-K, 20-F, 40-F or 10-Q with any
subject, or without a form a quarter or full year with a financial subject. Fiscal labels are
counted back from the issuer's fiscal year-end, seven days either side for 52/53-week years;
a label the calendar leaves open can be confirmed with one XBRL request (Assets), and anything
ambiguous leaves the engines' order. The lookup runs beside the engines with a four-second
deadline and at most 2.5 s of waiting after them; search syntax or a filter keeps the
original reply.

### Evidence for a question

Page quotations belong to the publisher that supplied the reading. When a redirect changes
the page, its address appears above the requested address. Two listings landing on the same
publisher cannot establish independent agreement. A search snippet keeps its listed address.

`evidence` searches once after removing recognized citation and answer-format clauses. A publisher named there is preferred among returned listings; each page is searched for the question’s subject when its own title or front matter supplies the citation. It drops listings that are copies of an earlier one (`search/result_copies.py`:
the same address but for a referral parameter, plain anchor, scheme, trailing slash, the `.md`
twin of a page without a file extension or an index file; `?ref=main`, `?amp=`, a client-side
route (`#/north`) and a value written with other bytes (`q=East%20Bay` and `q=East+Bay`) stay
distinct, and so do the other order of a repeated parameter's values, which a server reads in
order (`?stop=Reno&stop=Boise`), and a `.md` after a file extension (`fare.txt.md` is a file
beside `fare.txt`)). The receipt names each address left out (`copies left out: URL (of [2])`),
so that a twin the rule got wrong can be read; an address that differs from its original by a
tracking parameter alone is not named. The reply then reads up to `pages` (5) of the rest,
recognized publisher and government listings first, then search order, within the same deadline
(`/v1/evidence`, `answers/evidence/read_set.py`). With `urls` there is no search and the given order is the
rank. Each address the caller names is its own request: it is read, whatever its query order
or `.md` suffix, and is left out only when it repeats an earlier request (a tracking parameter
aside, `request_key`) or its read lands on another named address; the receipt names it. The reply
spends one character limit across all sources, the receipt included:

- Readings prioritize a named section or an accepted or top answer to the page's question (section 8).
  Across sources a term weighs more the fewer blocks contain it, and a new term is worth more than a
  repeated one. Search rank and a site API's reading raise a passage's standing. A bare label or
  breadcrumb ranks below a section headed by an unspaced question word (`answers/evidence/headed.py`).
- A source marked `[Primary source]`, or whose publisher the question names, goes first when
  it has a matching passage. A question asking for an amount needs the amount in the passage
  itself, but a reply never leaves out every page it read for want of one (`answers/evidence/compose.py`). A
  fee explicitly waived for the group and service in the question also counts as an amount,
  so a general price cannot crowd out the exemption. A paragraph that refers back keeps its antecedent. Requested value blocks keep their field labels and list conditions when they fit.
- **The publishing body's own page first** (`answers/evidence/bodies.py`, `answers/evidence/subjects.py`):
  decided from the result alone, never from a list of sites, by the question naming the
  domain, an acronym equal to the site's name, or the page's own site name when its title's
  signature (`| Name`) is confirmed by the page's `og:site_name`, a government host or a host
  that spells it; a signature alone only ranks the page for reading. It says
  `publisher's own page`; a government page the question does not name says `government
  page` and leads only when it states an answer; an archive says `archived copy` and follows
  a live page; for a current question a page over a year old says so and follows a fresher
  one, as do past events for a "next" question. Quotes name an unread primary page and label other page types when known.
- **Disagreement** is one line inside the evidence naming the competing values and their
  source numbers, the body's own value first, each with its page's date. Values are compared
  only for the same subject and release. A shared DOI, linked edition or identical reading counts as one work.
- A version question is about one package: a lookalike PyPI or npm name (`stable_pydantic`
  for pydantic) weighs a tenth (`answers/evidence/names.py`).
- A result's search excerpt is printed while its page has no passage of its own. When the
  passages of a read page leave out a name or number from an excerpt sentence about the question
  (two of its words), the page's own sentence holding it follows them as `Also on this page:`
  (`answers/evidence/excerpt_values.py`; two sources at most, 200 characters each). It uses only
  room the passages left, so it takes none from them, and in a full reply the value stays out.
  A value the page does not hold is never shown, since the excerpt may be older than the page.
  On 559 recorded rounds it raised the rounds showing the key fact from 260 to 263, lost none,
  and added 0.2% to the characters (2026-12-22).
- Pages the caller names that fit the reply together are shown whole (`answers.evidence.compose._whole`). A
  reply with no successful reads opens with `Search snippets only`. The receipt names every
  unread page with its reason: not asked while waiting for the host or a reader (with the
  suggestion `scrape(url, query)`), `timeout` with phase timings, `not waited for`, or a host
  pause with its UTC reset.

#### Reading the pages

In site-restricted evidence, a generic page after the first result can give its slot to a
later page on the same host with equal priority. The generic page must match no topical
word and the replacement snippet must match at least three. This does not add requests
to the budget or change the search listing. Named pages, preferred sources, date filters
and lists with duplicate candidates keep their order.

When an answer quotes part of a numbered item the question names, the passage selector
tries to include its opening number without losing the matching paragraphs or query terms.
A comparison heading such as “Battery” stays with its values and their continuation rows.

The pages share one wall-clock deadline, `wait_s` from receipt, queue included, less
0.25 s for the reply: reads composed by the client from one-page batches had kept running
after the caller left. Each page is read as a glance with the paid fallback refused, and a
page HTTP first may ask is asked over plain HTTP at once, as an urgent request
(`request_context.urgent`: first in its host's queue, under the same concurrency and
spacing). Its render waits: Chrome starts when the plain request ends without a passing
reading, or `[evidence] render_after_s` (0.8 s) after the host's queue let that request go
(queue time does not count; 0 starts both at once). A reading that passes first is the
page's reading at once and Chrome is never started for it (a named page that the connected
browser may take is not held: its render is what shows a login wall). A render once started is the
page's reading if back within `[evidence] prefer_render_s` (1 s) of the call's reads
beginning; after that, a plain reading that passed the checks stands in and the render stops
(`http_stand_in`, `engine/http_first/stand_in.py`). Either kind of stand-in counts toward
ending the call early only once that window has passed, so renders back within it are still
read. Asked the same 40 questions twice, one call at a time beside a build without the wait, Chrome
loaded 148 pages instead of 402 and took 120 s of processor time instead of 211 s; the call
took as long (median difference -25 ms), and both builds used 274 pages, 25 of them different
each way, as many as a build differs from itself (2026-12-22).
Stand-ins hold nearly all of the rendered text on most pages. When the caller goes away
everything stops; nothing of a call runs after its reply. A glance render and a stand-in are never cached, since they can hold
less than the page; a file, a site API's answer or a trusted host's plain reading is cached
as usual, and a stand-in leaves the host's HTTP-first record alone.

**Spare reads** (`[evidence_spares]`). A read that ends without a usable reading gives its
place to the next result at once; a page with nothing in hand gets the next result read beside
it after `after_s` (1.5 s) when no plain reading can come, or `pending_after_s` (3 s) while one
is on its way; at most `running` (2) extra reads at once and `extra` (3) a call. The first
`keep_first` (2) results and primary listings get no spare and are not given up while their
read runs, up to the limits under Enough readings: they are the pages most likely to answer.

#### Enough readings

`[evidence_enough]`: a whole-web call returns once it holds `readings` (3) usable readings and
its primary listings and first `keep_first` results have ended or had their time. The first
result and a primary listing are waited for at most `first_kept_s` (3.5 s) into their read,
another kept result at most `later_kept_s` (2.5 s). A first result that is no primary listing
is also waited for past its limit until the results ranked second and third have ended or
have a plain reading in hand, or the second has had its `later_kept_s`; a copy takes no rank,
and a result never started is not waited for. A caller that sets `wait_s` keeps the
first result and primary listings to the deadline. Nothing is given up while the call holds
fewer than `readings`; a result past its limit then gets a spare beside it, as any page does.
A result given up is listed as `not waited for` beside its address and search snippet, so the
caller can read it. The fourth and fifth readings had cost most of the read phase without
adding answers. A site-restricted search and named pages still wait for `pages` readings
(`answers.evidence.client.enough`), because one host reads its pages two at a time and the answer is
often a later result. Only a client that sends `X-Hearth-Evidence-Enough: 1` gets this.

`first_kept_s` was measured on 56 recorded calls replayed through the read set (2026-12-21).
The 90th percentile of the time from a call's start to the end of its reads fell from 5.9 to
4.6 s, the median and 75th percentile did not move, and every page that held an answer was
still read; the latest of those arrived 3.0 s into its read, and a 3 s limit lost one.
Ending the whole read phase at 3.5 to 4 s reached about 4 s only by leaving such pages
unread. Giving the first result up without waiting for the second and third reached 4.5 s
and was rejected, because on an earlier replay (2026-11-19) the first result never arrived
and the third, 5.5 s into its read, held the only answer.

#### Reading while the search runs

`/v1/evidence` (`[evidence_early]`, `answers/evidence/early_reads.py`, `search/agreement.py`) takes the search
and the reads in one request. Each time an engine answers, the lists so far are fused, and a
page within the first `top` (3) results of `engines` (2) lists begins to be read, at most
`most` (5) a call (one per host for a site-restricted search). When the search ends the final
order decides which listings take the slots; an early read keeps the place of the listing it was
begun for, or of the address its read landed on (`search.result_copies.request_key`: the same
request, tracking parameters aside), the others stop and the listing is read for itself. An
address that only looks like the one begun (the other order of a repeated parameter, a `.md`
twin) can show other content, and a document is never quoted under another address's URL.
The reads' deadline is `wait_s`
after the search ends. For a general search a second stop applies `[evidence_reply] after_s`
(0.6 s) after the final order: the first-ranked page has a usable reading and the top ranks
supply three; a question for a measurement, a release date or a named subdivision also needs
two independent works from different publishers. A contrary value vetoes it. A cached search, or one whose engines
never agree, begins nothing early. A client meeting a daemon without `/v1/evidence` falls back
to `/v1/evidence-read` (`answers.evidence.client.search_and_read`).

#### Asked ahead

The order a search would return if it ended now is fused after an engine's answer
(`search/order_so_far.py`), by the ranker that orders the whole search; not after the last one,
since the search then orders the same lists itself. Over 50 recorded searches
the third answer (0.79 s) already had the final first page among its first three in every one,
and the search itself ended at 1.02 s (2026-12-22). So a general search is read before it ends:

- Before `settled` (3) engines have answered on the question's topic, only the plain request of a
  likely page is sent and its bytes kept (`http_first/ahead.py`): nothing is parsed and no Chrome
  page opens. At most `ahead` (5) a call, from the first `ahead_top` (3) pages, and only a page
  that is its host's only one in the order so far, one a host: the next request to a host waits a
  second or more, so a wrong guess there would hold up the right page. Its listing must hold a
  third of the question's topic words, because an engine alone can answer a question with pages
  about its first word.
- Once `settled` engines have answered, the first three pages of that order are read in full and
  the plain requests of the fourth and fifth are sent, each only when no other of the first
  pages is on its host. The search
  stops waiting for further engines when its first three pages are in hand
  (`search.backend.pages_in_hand`), and `[evidence_reply] after_s` counts from the moment the
  final first pages were first known, not from the end of the search.
- The final order still decides what is quoted. A request nobody took is dropped. A page begun
  early that ranks below the first pages keeps its read as a spare unless it needs Chrome; the
  reply gets it only in place of a first page without a reading, never beyond `pages`, and the
  call does not end early on its account while the first pages are still being read.

The records a question names itself (`answers/records/publisher_records.py`) stand first in the
order so far and take their places in `pages`, as they do in the final order. A place is kept free
for the record that another one's reading may name.

Site-restricted, dated and deep searches are not read ahead. `ahead = 0` and `settled = 0` in
`[evidence_early]` turn the two steps off.

Ordering again after each answer repeats little work. What depends on one listing and the question
alone (its words, address, dates, quoted phrases, the ranker's features for it) is worked out once
a call (`reply_memo.py`); its neighbours and its ranks are counted anew. On 79 recorded searches
the orders before the last engine cost 0.09 G processor instructions a search instead of 0.31 G,
the final one 0.02 instead of 0.11, with the same results in the same order (2026-12-22). A call's
cache lookups share one SQLite connection until the call ends (`cache/kept.py`).

With `[evidence_early] pick` (off by default) a page that arrives while others are still awaited is
taken apart for the reply at once (`compose.begin_picking`); the reply reuses what depends on that
page and the question alone. It shortens the end of a call and adds about 4% to its work.

#### Rank order at a host

Results of one call can share a host, and a request waits at the gate's admission
(`policy/gate.py`) and, for a render, at the host's turn to open a Chrome page
(`engine/browser/queue.py`). Both used to serve requests first come, first served, so a
lower-ranked page or a spare took the host's start while a better-ranked page timed out. Now
a call's requests to one host go in key order (`policy/host_order.py`): by rank, primary listings
first; a render goes after the call's other requests of that host while a plain reading may
still stand in for it. Chrome's request events carry the page's place (`egress/browser.py`). A
request defers only to a request of its own call that is free to start, so two calls never
wait for each other; outside an evidence call the order is unchanged. Reads start in rank
order within each priority. For government questions a lower-ranked government listing can take the last visible slot.

#### Waiting for the first results

At the deadline, pending primary pages can use the existing `[evidence_extend] extra_s`
(6 s, `reading/window.py`); a call that holds `readings` has normally given them up before
then (`first_kept_s`). When fewer than `pages` readings are ready, the first three results
in reading order can also use that time, including time queued at a host or reader. The call
returns when those reads end. Every other read ends at the deadline. Only a caller that leaves `wait_s` unset gets
this (`EvidenceRequest.extend`); a `wait_s` the caller sets is a hard limit. The cost falls on
calls that already reached the deadline.

#### Pages the caller names

Named URLs default to the single-read budget (30 s). Time in hearth's own queues (host admission,
spacing, an API's pacing, a reader; `ReadTiming.queue`) does not count against its window,
up to 8 s, the longest interval adaptive pacing puts between two starts at one host, for each
named page of its host (`reading.window.named_until`). An explicit `wait_s` is a hard limit. Unread
named pages get a scrape command. Direct PDF reads search past the page cap. A call with no passages fails.

### Publisher records named by the question

Some questions have a publisher record that answers in one read, and `evidence` should go to
it rather than to aggregators. `answers.records.publisher_records.records(question, today)` asks a fixed list
of phrase helpers, finance first, and the first that names a record answers: at most three
records (a finance week's five calendars). Each helper is a pure function of the question and
the day. The daemon (`daemon/evidence_answer.py`) begins reading the records when the call
begins, lists them first as `[Primary source] <publisher>'s own ...` and counts them in
`pages`; the search still runs; a `site` restriction gets none. Places come from the Census
Gazetteer points in the repository (`answers/records/places.py`): "City, ST" or "City, State", written
coordinates, or a state, never a city alone.

| Helper | Answers | Record |
|---|---|---|
| finance (`answers/records/finance_records.py`) | a quote, an earnings date or calendar, insider transactions | Nasdaq's quote and calendar APIs, the SEC insider report |
| papers (`answers/records/papers.py`) | an author's h-index or citations; most cited works on a topic; works citing a titled paper; a DOI | OpenAlex, Crossref when named |
| trials, pubmed (`answers/records/health.py`) | an `NCT` number; recruiting trials near a US place; literature asked of PubMed | ClinicalTrials.gov; E-utilities search with summaries |
| labels, shortages, recalls (`answers/records/fda.py`, `answers/records/drugs.py`) | a named drug's label, shortage or recalls in a window | openFDA |
| weather, quakes, rates (`answers/records/fresh.py`) | a forecast for a US place; earthquakes with a magnitude, span or list word; ECB exchange rates | NWS points; USGS event query; ECB reference rates |
| bls, fed, mortgage, scores, gas (`answers/records/now.py`) | US CPI or jobs; the federal funds range and next FOMC meeting; Freddie Mac rates; a league's scores; AAA gas prices | the publishers' own releases, tables and files |
| register, scotus, minimum wage, fees (`answers/records/civic.py`, `answers/records/forms.py`) | Federal Register documents in a window; the Supreme Court's term opinions; state minimum wages; USCIS form fees | the Register's search; the Court's slip-opinion table; the Labor Department's table; the USCIS fee schedule, each asked form's own section only |
| runtime (`answers/records/runtime.py`) | the current version or latest release date of Python, Node.js, Go, Rust, PostgreSQL, Kubernetes, PHP or Ruby | the project's own release data file (`changes/runtime_releases.py`, `changes/runtime_reading.py`), cached an hour |
| releases (`answers/records/releases.py`) | the latest release of a PyPI or npm package or a GitHub `owner/repo` | the registry or GitHub's latest release |

**Strictness.** A helper names a record only for a question that plainly asks for it: a
question naming another index gets no OpenAlex record; an unquoted title needs three words; a
forecast beside "earnings" is not weather; a drug is named only where the wording places one
(beside a label word, or a nonproprietary stem); agencies and medical abbreviations are not
share symbols; a runtime needs a version word in the right place ("latest Go release" fires,
"go to the latest news" does not; `tests/unit/test_records_runtime.py` holds both lists). A
record fetched by a name is checked against its own reading before the reply is built
(`answers/evidence/checks.py`: the label's drug, the author's name, the paper's title, the trial
number, the DOI); a record that does not match, or an empty OpenAlex list, is dropped and the
reply is the ordinary one. An empty shortage, recall, earthquake or Register list answers its
question and stays.

**How a record is shown** (`answers/evidence/record_text.py`). A list or a short record is shown whole; a
long one keeps its opening paragraphs, which carry its date, then the parts that hold the
question's rarest words, words naming the record itself not counting; a heading travels with
what follows it, a table row with its header, and the record's own date line stays once. A
fee schedule shows each asked form's own section only, never a row of another section that
mentions it. Where two official files of one project disagree (Kubernetes' stable marker and
its release schedule), both are stated. Not built: AirNow (an application page, and its data
interface needs a key), Census population estimates (the host refused with an hour's wait),
bills in Congress (refused, and its interface needs a key).

## 11. Evals

The eval kit answers one question on every change: is the output at least as good as the
last accepted run? [evals/README.md](../evals/README.md) is the reference for case authors;
[BENCHMARKS.md](BENCHMARKS.md) has the results.

**Case** (`evals/cases/*.yaml`, committed):

```yaml
- id: docs-k8s-disruptions
  url: https://kubernetes.io/docs/concepts/workloads/pods/disruptions/
  category: docs
  expect: ok                 # ok | blocked | login_wall | not_found | error | unsupported
  needles: ["..."]           # verbatim main-content strings that must appear
  anti_needles: ["..."]      # boilerplate strings that must not appear
  structure: {min_headings: 8, min_code_blocks: 2, min_tables: 0, links: ["https://..."]}
```

Needles are spread across the start, middle and end of the content and include table cells,
code lines and the last comment of a thread; anti-needles come from navigation, footers and
banners. **Metrics**, per case and by category: `status_ok` (status equals `expect`),
`recall` (needles present after normalising case, whitespace, Unicode form and Markdown),
`noise` (anti-needles present), `structure`, `words`, `ms`.

| Command | What it does |
|---|---|
| `hearth eval capture` | Stores a `PageSnapshot` (or raw bytes) per case in `~/.hearth/evals/snapshots`; `--public-html` measures the identified HTTP reader |
| `hearth eval run --offline` | Scores extraction from stored captures: the inner loop, about a hundred pages in seconds |
| `hearth eval run --live` | The whole ladder against the live web; the paid fallback is always refused, so an eval scores only hearth's own read |
| `hearth eval baseline --system firecrawl` | Stores and scores Firecrawl's Markdown per case; it spends API credits, so the maintainer runs it |
| `hearth eval compare` | hearth against a baseline or an earlier run |
| `hearth eval check` | The latest run against `evals/accepted.json`: names each case that lost content or changed status and exits 1 on a regression; a capture the site refused is listed apart, and a case whose `expect` was changed is judged by the new one |

`evals/accepted.json` is the ratchet: a run is accepted only when no category's recall drops by
more than two points and no case that passed now fails. On `expect: blocked` cases the target
is correct classification, the right status and kind and no challenge page passed off as
content. Captures are third-party pages and stay out of the repository (decision 14). Other
eval sets live beside the cases: `evals/search` (known-item search), `evals/research`
(research tasks), `evals/site` (questions about one documentation site), `evals/ranking` (the
ranker's training and scoring), `evals/example-panel` (the format of an answer panel), and
the tools under `evals/tools`.

## 12. Layout

```
src/hearth/
  models.py, ports.py   document and search values, engine, gate and cache interfaces
  config/              settings and paths
  engine/              router.py, ladder/, direct/, http_first/, browser/, impersonate/, challenge/, archive/,
                       snapshot/, document/, extract/, detect/, table/, pdf/, office/, video/, adapters/, changes/
  policy/, egress/     host policy, pacing, the private-network guard, routes
  cache/               SQLite cache
  search/              SearXNG client in client.py, backend in backend.py, result ordering and page reads in listing.py
  crawl/               crawl and map
  output/, answers/    rendering and answers over passages, evidence, records and structured/tree.py
  reading/, tools/     read bookkeeping and shared tool definitions
  library/, changes/   the docs library and package changes
  connected_browser/   the user's own Chrome through an extension
  unlock/, setup/      ordinary Chrome unlock window, installation and diagnostics
  registry.py, offers/ offer loader and optional offer kinds
  daemon/              app, lifecycle, client, endpoints
  mcp/, cli/           the two front doors
  evalkit/             cases, capture, run, score, report, baselines
evals/                 cases, accepted record, eval sets and tools
tests/unit/            core logic
tests/browser/         fixture-server tests that need Chrome
tests/support/         fakes, fixture servers and manual product checks
scripts/check.sh       the gates
```

### Installation

`uvx hearth-reader setup` runs from uv's cache, which uv may empty, so it first runs `uv tool install` and continues in
the installed `hearth` (`setup/from_uvx.py`). `uv tool install hearth-reader` installs the reader from PyPI. `rust/release.py` builds and checks what is there: a wheel with the page-read library for each of five systems, one without it, and the source package (`rust/README.md`, "Releasing"). An installation from Git works too and reads in Python. Run `hearth setup` to add search, or `hearth setup --no-search` to check only the reader.
Setup downloads the SearXNG commit pinned in `setup/searxng_program.py`, checks the SHA-256 of the
uncompressed archive, installs the hash-locked wheels of `setup/data/searxng/requirements.txt` with uv or
pip, and moves the finished folder to `$HEARTH_HOME/search/program` in one step; a failure
before that leaves the earlier one. A configured address and an earlier container are kept, and
so is a server at the default address if Docker lists it as the container of a hearth checkout;
any other program there is named and not used, even if searches went to it before setup. Agents are offered whenever Chrome, daemon and cache pass, even if search fails.
For the container way the wheel carries the Compose inputs; setup copies them to `$HEARTH_HOME/search`, writes a
private secret once, uses a Compose project derived from that directory, and labels the
service with the digest of the engine settings so a settings change recreates the container.
It picks an unused loopback port when 8081 is taken, waits for `/healthz` there, prints the address and project, and tests one read and
one search. Interactive setup shows each detected agent client's hearth entry
and path before writing it. Linux does all that macOS does, with Xvfb and Tesseract as optional
system packages that hearth names and never installs ([Linux](LINUX.md)). Windows 11 runs the
reader headless, without OCR, unlock or the connected browser ([Windows](WINDOWS.md)).
`hearth.system` holds the differences between operating systems.

#### Development checkout

`scripts/setup-mac.sh` checks macOS and uv, installs the locked runtime (add `--dev` for development tools) and runs the same
setup. Set a separate `HEARTH_HOME` for a checkout that should have its own search service and
state. Chrome is found in system and user Applications and Playwright's browsers;
`browser.chrome_app` selects one explicitly. The lock resolves for both Mac architectures
from wheels, so native packages never fall back to compiling during setup.

## 13. Testing

Unit tests cover the logic that can be wrong in interesting ways: snapshot decoding,
distillation, the Markdown emitter, block detection, policy and pacing, URL normalisation, the
private-network guard, cache keys and expiry, search routing and fusion, output budgets and
paging, adapter parsers on recorded payloads. CLI plumbing, daemon wiring, Playwright calls and
trivial models are not unit-tested; the fixture-server tests and the evals exercise them.
Coverage is reported, not gated.

`scripts/check.sh` runs ruff, mypy (also for Linux and Windows) and the unit tests with no browser and no network; `AGENTS.md`
says how it is used as the gate. `tests/unit/test_repo_rules.py` turns written rules into
failures: no copyleft package and no import of one, no home-directory path in a tracked file,
no core import of an offer kind, and every `DESIGN.md section N, Title` cited from the code
resolving to a heading of this document.
