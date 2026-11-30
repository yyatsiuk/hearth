# hearth — design

A local web reader for coding and research agents. It turns a URL into clean Markdown,
searches the web, and maps or crawls a site, from one small process on your own machine.
The quality bar is Firecrawl's hosted output, measured by an eval set that lives in this
repo.

This document is the source of truth for what gets built. Every feature is either in the
design or out of it, with the reason.

## 1. Why build it

hearth replaced the maintainer's earlier setup: a forked MCP server in front of three Docker
containers (SearXNG, Redis, a 2.8 GB Crawl4AI image). Before this design was written, seven
months of that setup's logs and six weeks of agent transcripts were measured. Those logs and
transcripts are private and not part of the repository; the numbers below are what they
showed.

| Finding | Number |
|---|---|
| Web search returned an empty result set, reported as success | 62–100% of calls per half-month for four months |
| Scrapes that failed outright | 324 of ~4,200 (7.7%) |
| Unique failing URLs that were PDFs, mislabelled "blocked by anti-bot" | 117 of 267 (44%) |
| Unique failing URLs that only needed the page to finish rendering | 30 of 267 |
| Unique failing URLs behind a real anti-bot wall | 82 of 267 (31%), about 2% of all scrapes |
| "Successful" scrape of a forum thread: words returned vs words on the page | 197 vs 1,286 |
| Scrapes over 10,000 words pushed into the agent's context whole | 263, largest 382,037 words |
| Advertised tools that failed on every call | 2 (75 calls in six weeks) |
| Calls to the hosted fallback that hit its keyless rate limit | 328 of ~1,000 |

Three conclusions shape the design.

1. Most failures were not anti-bot. They were content the tool could not parse (PDF, raw
   text), pages returned before they finished rendering, and errors that hid their cause.
2. The failures were silent. Empty searches and partial pages were reported as success, so
   nobody noticed for months. A reader that cannot tell "empty" from "broken" is the bug.
3. Real anti-bot walls exist, and an honest browser choice removes most of them (section 4).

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
    R -->|site has a public API| AD[Adapters<br/>Reddit · HN · Stack Exchange · GitHub]
    R -->|PDF · text · JSON · XML| DI[Direct fetch]
    R -->|HTML| BR[Browser tier<br/>real Chrome, hidden]
    BR --> S[PageSnapshot<br/>DOM + layout + styles]
    S --> DT[Distill] --> MD[Markdown]
    S --> BL[Block detection]
    D --> SE[Search<br/>SearXNG]
    D --> CR[Map · Crawl]
    classDef blue fill:#1565c0,color:#fff,stroke:#0d47a1
    classDef green fill:#2e7d32,color:#fff,stroke:#1b5e20
    classDef orange fill:#e65100,color:#fff,stroke:#bf360c
    classDef gray fill:#37474f,color:#fff,stroke:#263238
    class A,C,L gray
    class D,E,P,R blue
    class AD,DI,BR,SE,CR green
    class S,DT,MD,BL orange
```

The central abstraction is the **PageSnapshot**: one capture of the rendered page holding
the DOM tree, each node's layout box, and a few computed styles. Everything after it is a
pure function of that value: main-content selection, boilerplate removal, Markdown,
block detection, link extraction, metadata. Because it is a value, it can be saved to
disk, which is what makes the eval loop fast: capture a page once, then iterate on
extraction offline in seconds.

## 3. Scope

**In**

- `scrape` — URL to Markdown: HTML (rendered), PDF, plain text, JSON, XML.
- OCR of scanned PDF pages on macOS, on the machine, with Apple's Vision framework.
- `batch_scrape` — several URLs in one call, optionally written to files.
- `search` — web search with optional scrape of the top results.
- `batch_search` — 1–10 independent queries with shared options and ordered results.
- `map` — list a site's URLs (sitemaps, gzip and text included, a path's own sitemap, a
  Sphinx inventory, plus links on the start page), the asked path's first.
- `crawl` — breadth-first crawl of one site into a directory of Markdown files.
- Parallel crawl workers with deterministic discovery ordering and a shared adaptive
  host throttle for crawl and batch jobs.
- Site adapters that use a site's public API or data endpoint.
- Per-host policy: deny rules, pacing, concurrency, private-network guard.
- Explicit opt-in Firecrawl recovery of eligible blocked pages, with provider attribution
  and durable monthly credit accounting.
- Fixed named egress routes for every fetch path, with job defaults, machine host pins,
  and failure rather than a direct retry when the required route is unavailable.
- `hearth unlock <url>`: a person passes a site's interactive check once in hearth's own
  Chrome window; the cookies the site sets become a pass that later reads carry.
- Explicit experimental connected-browser reads of granted signed-in HTML pages, one
  owned inactive tab at a time; MCP additionally requires operator opt-in.
- Optional browser-like HTTP transport for blocked typed-document URLs.
- Content cache, structured logs, `doctor`, usage stats.
- An eval kit: cases, snapshot capture, scoring, baseline comparison, a ratchet.

**Out**

| Feature | Reason |
|---|---|
| CAPTCHA solving, user-agent spoofing, proxy rotation | Not built today. The project lifted the former policy ban on 2026-11-17. A browser-recovery tier, on by default, retries a detected bot challenge once with Chrome automation markers disabled; it does not click or solve interactive challenges. |
| Automatic login or unrestricted use of a personal session | The operator connects an existing profile and grants exact origins. Ordinary single-page scrapes may retry an application login wall, or read a page again after a visitor check, only for origins separately configured for each fallback. |
| LLM extraction, summaries, screenshots, click/type page actions | The calling agent already does these, with its own browser tools. |
| Firecrawl-compatible REST API | The agent-facing surface (budgets, paging, file output) is the product; API compatibility would tie it to another product's schema. |
| OCR off macOS | The engine is Apple's Vision framework, which only macOS has. The permissive alternatives measured on 2026-11-18 each failed a rule: Tesseract (Apache-2.0) is a system package (`brew`, `apt`), and RapidOCR (Apache-2.0) needs `opencv-python`, whose wheels redistribute FFmpeg under the LGPL. On Linux scanned pages come back without text, as before, and `hearth doctor` says so. |
| A second search backend | Paid APIs need keys and spend; the interface allows one later, none is implemented. |

## 4. Decisions

Each row is a decision with the alternative it beat and the evidence.

| # | Decision | Over | Why |
|---|---|---|---|
| 1 | Python 3.12, `uv`, `src/` layout | Node/TypeScript | Best libraries for the hard parts (Playwright, PDFium bindings). |
| 2 | One daemon on a Unix socket, thin MCP and CLI clients | An engine inside every MCP process | Several agent sessions run at once. One process shares browser capacity, cache, and pacing across sessions. A Unix socket with mode 0600 cannot be reached from the LAN or from a web page, unlike a localhost port. |
| 3 | **Real Google Chrome, headed and hidden in the background; ordinary reads announce automation** | Headless Chromium | Measured on 24 protected or JavaScript-heavy pages: headless Chrome was refused on 22; headed Chrome read 16. The ordinary reader keeps `navigator.webdriver` true. The browser-recovery tier, on by default, changes automation markers after a challenge; see Browser recovery below. |
| 4 | Capture a `PageSnapshot` through CDP `DOMSnapshot.captureSnapshot` | Parsing `page.content()` HTML | The snapshot carries layout boxes and computed styles for every rendered node, covers shadow DOM and iframes, and took 42 ms (0.76 MB) on a long docs page. Layout is what separates content from chrome on sites with no semantic class names. |
| 5 | Own distiller and Markdown emitter over the snapshot tree | trafilatura / readability + a generic HTML-to-Markdown library | Article extractors are precision-first and drop forum comments and reference lists; selector lists (Firecrawl's approach) miss utility-class sites. Owning both steps is what lets the eval drive quality. |
| 6 | Wait for content quiescence, then one bounded scroll pass | Fixed delays or `networkidle` | A fixed 0.1 s returned 197 of 1,286 words on a forum thread; `networkidle` hung for 45 s on two of twelve pages. Text-length stability adapts: static pages finish in under half a second. Amended 2026-11-18: the 2.5 s allowed for the load event is spent once per read, not again after the scroll pass; a page that never finishes loading paid it twice. Skipping the scroll pass on pages that look static, and ending the load wait when nothing still loading can change the text, were measured and not adopted (section 5, Settle). |
| 7 | Route by content type: PDFs and text never go through the HTML path | One browser path for everything | 44% of the old stack's failing URLs were PDFs. |
| 8 | Adapters for Hacker News, Stack Exchange, GitHub, npm, PyPI and Reddit | Scraping their HTML | Each offers a supported endpoint that returns the whole page as data. Stack Overflow and npm serve a challenge to an automated browser, and PyPI starts to after a few visits; their APIs are the front door. Reddit refuses anonymous clients on every route, including its `.json` views, so its adapter uses the OAuth API with the user's own app credentials and reports `blocked` without them. |
| 9 | SQLite cache | Redis | No server to run. The old search cache hit 0.16% of the time and froze empty results for three days; here failures are never cached and every result reports its age. |
| 10 | SearXNG as the search backend, pinned and curated | Direct engine scraping, paid search APIs | The only keyless multi-engine option. Its failure mode (engines dying silently) is handled by pinning the image, listing engines explicitly, and reporting engine health on every search. |
| 11 | Output budgets with loud truncation and `save_to` | Returning the whole page | Tool results stay in an agent's context. Default budget 30,000 characters; a truncated result says so at the top and the bottom and gives the next `offset`. |
| 12 | Throwaway browser context per scrape, plus explicit passes | A persistent profile | No state leaks between sites, concurrency is safe, and eval runs are reproducible. Amended 2026-11-17: in a measurement on public search queries, 184 result pages were stopped by bot protection, 94 of them by a Cloudflare challenge, a check a person passes in a moment, and a throwaway context forgets a passed check. So the cookies one site set after a person passed its check (`hearth unlock`) are stored as a pass and added to that site's fresh contexts; nothing else persists. Evals never use passes. |
| 13 | PDFium (pypdfium2) for PDFs | PyMuPDF, pypdf, pdfminer.six | Permissive license (BSD-3-Clause / Apache-2.0) and fast: RFC 9110, 194 pages, converts in 1.9 s. PyMuPDF read PDFs until the Apache-2.0 release and was replaced because it is AGPL-3.0. PDFium returns characters, not lines, so hearth builds spans, lines and paragraph blocks itself (`engine/pdf_layout.py`) with thresholds measured against MuPDF's output; on the nine PDF eval cases recall, section counts and word counts (within 0.1%) were unchanged by the move. |
| 14 | Eval cache outside the repo (`~/.hearth/evals`) | Committing snapshots | Snapshots are third-party page content and tens of megabytes. Cases (URL plus short needles) are committed; captures are reproducible with one command. |
| 15 | Bounded parallel BFS and one shared adaptive host scheduler | Serial crawls or independent job limiters | Workers can overlap slow pages while host limits and cooldowns hold across jobs and sessions. Discovery order, exact page limits and numbered output remain deterministic. |
| 16 | Optional Firecrawl handoff after an eligible block | Automatic escalation on every failure | Some public pages are walled for every automated browser; a paid provider can still read them. This adds recovery without changing the local reader's honesty rules. Status, host policy, public-address checks and a durable budget constrain every call. |
| 17 | Fixed named routes through an authenticated local relay | Direct fallback or rotating exits | Bulk traffic can leave through a chosen endpoint. The relay handles authenticated SOCKS5, which Chromium cannot authenticate to itself, and applies per-destination machine pins to subresources. |
| 18 | Video pages read through yt-dlp: metadata, chapters and a timestamped transcript | Honest Chrome, the page's caption track, the transcript panel's private API | YouTube returns empty caption bodies to DevTools-controlled Chrome, even for the player's own token-bearing request (measured 2026-11-16, `content-length: 0`). A video page is useless to an agent without its transcript, so this tier is an explicit, scoped exception to the honesty rule (see `AGENTS.md`). |
| 19 | A blocked or gone page is answered from an open copy of the same paper (by DOI) or the Internet Archive's copy of the same URL, labelled with what was read and when | Returning the failure; accepting any page that contains the walled page's quoted text | Identity by identifier: matching text was wrong 4 times out of 5 (a conference digest, a proceedings index, the paper a commentary was about). See Copies in section 5. |
| 20 | Scanned PDF pages read by Apple's Vision framework through PyObjC (MIT), a macOS-only dependency | Tesseract, RapidOCR, a compiled Swift helper | Measured on 2026-11-18 on eight synthetic scans (Helvetica, Times, Courier at 7-11 pt, two columns, 2 degrees of rotation, 100 and 72 dpi with blur): Vision's accurate level read 99.4-100% of characters at 0.13-0.16 s a page; Tesseract 5.5 (already on this Mac through Homebrew) 90.8-99.9% at 0.48-0.72 s; RapidOCR 1.4 (PP-OCRv4) 32-98% with lines out of order and words run together, at 0.74-1.03 s, after a 208 MB install that includes LGPL FFmpeg. Vision needs no model download and adds 31 MB of wheels; PyObjC wheels need no compiler, unlike a Swift helper. See Scanned pages in section 5. |
| 21 | Refuse requests to a hand-written list of ad and tracker hosts inside the reader's own request interception, on by default | Loading every request; making the hosts unresolvable with a Chrome launch flag; a published blocklist | Ad-heavy pages were the largest cause of slow and timed-out reads. Interception already sees every request, works on proxied routes (where Chrome resolves no names), skips the gate's DNS lookup, exempts the page itself and counts what it refused; a launch flag does none of these. EasyList and Peter Lowe's list are not permissively licensed. See Ad hosts in section 5. |

### Crawl scheduling

`crawl.workers` defaults to 8. Workers fetch a breadth-first frontier concurrently;
the next frontier is discovered in parent order after the current one completes.
Each page reserves its discovery number before fetching. `index.json` and progress
are written as pages finish, each page once the pages numbered before it in its level
have finished (see Crawl scope: which of two equal pages is written must not depend on
timing). Failed
pages retain their place, and cancelling a job cancels and joins all its workers.
Never more than the requested page limit is fetched.

The host scheduler begins bulk jobs at two concurrent requests and 0.5 seconds
between starts. After each ten successful responses, stable median latency permits
one concurrency step and halves the interval, to defaults of four and 0.25 seconds.
A median more than 50% above the previous window, HTTP 429/503, a timeout or a blocked
result halves concurrency and doubles the interval, up to 8 seconds. A refusal or wall
answering HTTP first's own plain request for a page (401, 403, 406, a challenge) is not
one: it says the site wants a browser, which hearth then renders (2026-11-26, Rank order at
a host in section 10); a 429 or 503, a `Retry-After` and a timeout on that request still
count, and so does anything the render meets. Comparing medians
prevents normal 50–200 ms variation from causing repeated slowdown. The 8-second ceiling
is four doublings from the start: a ten-page batch on a host slowed to one request at a
time still starts its last page at 72 seconds, inside the 120-second batch deadline.
Waiting longer than that is the job of a pause (`Retry-After`, the address backoff
below), not of spacing. Recovery mirrors the backoff, so fifty successes bring a host
from the ceiling to the floor. A slowed host that sees no failure signal for ten minutes,
counted from the end of any pause in force, starts again from two requests and
0.5 seconds; speed it earned back since is kept. Before these three rules the interval
doubled without limit and came back 0.125 seconds per ten successes, and the state lives
as long as the daemon: on 2026-11-25 an official data service was left minutes apart,
ten-page batches returned 0–2 pages in two minutes, and later three-page batches on the
same host took 90 seconds. An API data probe that reaches its own short limit is not a
site timeout and is not reported: ten cut-off probes of large JSON replies once
stretched one host's spacing past two minutes and stopped a ten-page batch (2026-11-25).
`Retry-After` delays are shared across jobs. Cached documents do not provide latency
samples. Robots `Crawl-delay` is a floor for bulk work, not for a single scrape.
Each actual direct/API/redirect hop acquires a host slot. Browser main-document
leases are acquired after context setup and transferred on redirects without
holding the previous host's slot. The scheduler waits for network handoff before
timing the next start, preventing browser dispatch delays from compressing request
spacing. HTTPX header-write tracing and Chrome network events supply that handoff;
response headers are the conservative fallback. The local benchmark verifies actual
server arrival times, independently of scheduler timestamps.
Font/media blocking was tested across all 129 eval cases and did not meet the
no-category-loss condition (one forum timeout in the filtered run). It remains a
benchmark-only experiment; production downloads fonts, media and images normally.

### Crawl scope

With no `include`, a crawl follows only links under the start URL's folder as it lands
after redirects; the start page always counts. The folder is `sitemaps.start_scope`, the
one rule `map` uses for "the asked directory":

| Start URL | Lands on | Scope |
|---|---|---|
| `/docs/intro.html` | itself | `/docs/` |
| `/` | anything (another host included) | the whole site |
| `/docs` (a directory without the slash) | itself | `/docs` and below, not `/docs-old` |
| prometheus.io `/docs/` | `/docs/introduction/overview/` | `/docs/` (inside the asked folder: kept) |
| docs.pydantic.dev `/latest/` | pydantic.dev `/docs/validation/latest/get-started/` | `/docs/validation/latest/` (the folder there that ends like the asked one) |
| `/docs/` | `/manual/start/` | `/manual/start/` (no folder ends like `/docs/`) |

Any `include` replaces the default; `["/*"]` is the whole site, and the tool description
and `hearth crawl --help` say so. The reply says when same-site links outside the folder
were seen and not followed (`Scope: /docs/, the start URL's folder. 6 same-site links
outside it were not followed; include widens it ("/*" is the whole site).`), so an agent is
never silently short. The count and folder travel in a new model, `CrawlReport`, from new
endpoints `/v1/crawl/report` and `/v1/jobs/{id}/report`; `CrawlOptions` and `CrawlResult`
are unchanged, so a session started before the update keeps working against a new
daemon: it gets the new default scope (the daemon decides it from an empty `include`) but
not the line about skipped links. Library mirrors always pass an `include` (a site root now
says `/*`), so the default never changes what a mirror holds.

Before and after, `hearth crawl <url> --limit 40` (default depth 2), pages scored by the
2026-11-19 comparison's own script (a real page has at least 100 words; "outside" means
not under the start path, pydantic's redirect target counted as under it):

| Site | Pages outside the start path, before → after | Real pages, before → after |
|---|---|---|
| docs.astral.sh `/uv/` | 0 → 0 | 33 → 33 |
| fastapi.tiangolo.com `/` | 0 → 0 | 35 → 35 |
| docs.pydantic.dev `/latest/` | 6 → 0 (7 links not followed) | 40 → 40 |
| prometheus.io `/docs/` | 5 → 0 (6 links not followed) | 40 → 39 |

prometheus.io's 40th page is now `/docs/visualization/browser/`, a 48-word docs page; before,
the 40 included the site root, `/download/`, `/community/`, `/support-training/` and the
blog, so real pages under `/docs/` went from 35 to 39.

**One text at two URLs.** Versioned docs serve the same page under an alias and a number
(prometheus.io's `/docs/prometheus/latest/` and `/3.16/`). A page whose words, link
targets removed, repeat a page already written in this crawl is listed with a warning
(`same text as 012-....md; not written again`) and no file, and its links are not followed:
they lead into the same copy. Pages under 50 words (the thin threshold) are never compared.
Pages of one BFS level are now written in discovery order rather than as they finish, so
which copy is written never depends on network timing; fetching stays concurrent, and
progress for a page waits for the pages numbered before it.

### Map and sitemaps

`map` reads the start page for its links alongside the site's sitemaps (`sitemaps.py`), and lists
the URLs under the asked directory first (`/3/index.html` asks for `/3/`; when the start
page redirects inside it, as prometheus.io's `/docs/` does, the asked directory stays; when
it redirects elsewhere, the rule in Crawl scope above picks the folder where it landed).
Steps 2 and 3 run only when the steps before found no page under the asked directory other
than the start page itself:

1. `Sitemap:` lines in robots.txt (any case) and `/sitemap.xml`; `/sitemap_index.xml` only
   when no sitemap answered. An index's children that share a word with the asked path are
   read first (MDN's `/sitemaps/en-us/sitemap.xml.gz` for `/en-US/docs/Web/`; redis.io's
   `/docs/latest/sitemap.xml`, the last of 26 children, for `/docs/latest/`).
2. `sitemap.xml` in the asked path's directories, deepest first, at most three
   (docs.astral.sh has none at the root and one at `/uv/`).
3. A Sphinx inventory, `objects.inv`, in the same directories. Sphinx writes it next to every
   site it builds; its `std:doc` entries name every page. docs.python.org's sitemap lists seven
   version home pages; `/3/objects.inv` (168 KB, one request) names 553 pages.

When all three find nothing under the path, the reply says so and that the URLs under it come
from the start page's links (doc.rust-lang.org: its `sitemap.txt` lists only `/stable/`,
`/beta/` and `/nightly/`).

A sitemap is read as a stream: each wire chunk passes through at most two gzip layers (a
`Content-Encoding: gzip` transfer and a gzip file, either or both) into a pull parser or a
line reader, and only `<loc>` values directly inside `<url>` or `<sitemap>` are kept. For
sitemap requests only, the bounded transport asks for and passes through gzip, still
compressed; every other encoding is still refused, and robots.txt and pages still get
`identity`. A DTD or entity declaration, also one split across two chunks, ends the read.

| Limit | Value | Why |
|---|---|---|
| Wire bytes, one sitemap | 50 MB | The protocol's largest uncompressed sitemap |
| Decompressed bytes, each gzip layer and the parsed text | 50 MB | The same; a gzip bomb stops here with at most this much inflated (`zlib` `max_length`) |
| URLs, one sitemap and the whole map | 50,000 | The protocol's largest sitemap; `map`'s largest `limit` |
| Time, one sitemap | 30 s | A slow sitemap must not take the others' time |
| Sitemap files a map reads, 404s included | 50 | redis.io's index names 26, Kubernetes' 17 |
| Time, all discovery | 45 s | The client gives a map call 130 s; the start page read takes up to 30 |
| Sitemaps read at once | 2 | Host admission still decides. Overlap helps when one sitemap is slow (Django's English sitemap took 11 s) |
| Directories probed (steps 2 and 3) | 3 | The asked path's own and two parents |
| Sphinx inventory, decompressed | 16 MB | docs.python.org's is 1.4 MB |

A read that reaches a limit keeps what it read, and the reply lists it under "Discovery
notes" (`<url> was cut at the size cap of 50 MB; its first N URLs are kept`, `N sitemaps
were not read: ...`), and so does a sitemap named by robots.txt or an index that answers
anything but 200, 404 or 410 (`<url> could not be read: HTTP 503`). Every request still
goes through host admission and pacing, stays on the site and follows at most five
redirects.

Lists over 100 URLs come back as a summary with a 50-URL sample, and the CLI and the MCP tool
write every listed URL to `~/.hearth/out/map-<host>-<hash>.txt` and name it (or to
`save_to`). The counts and notes travel in a new model, `MapReport`, from a new endpoint,
`/v1/map/report`; `/v1/map` still returns the bare list for sessions started before.

A link walk inside `map` was not built. On docs.python.org a depth-1 walk from `/3/` (the
crawl measured it: 24 page reads, 15.7 s) reached 529 of the inventory's 553 pages; the
inventory takes one request. A site with neither a useful sitemap nor an inventory is what
`crawl` is for, and it already walks links with a depth and a page cap.

Measured 2026-11-19, `hearth map <url> --limit 50000`, one `HEARTH_HOME`, two runs on main
and two on this design. The URL count under the documentation path is in brackets. Times
include the start-page read in Chrome, whose run-to-run noise is several seconds.

| Site, path | URLs before | URLs after | Seconds before | Seconds after |
|---|---|---|---|---|
| developer.mozilla.org `/en-US/docs/Web/` (`/en-US/docs/`) | 116 (89) | 50,000 (14,755) | 24.2, 16.7 | 15.2, 14.8 |
| www.postgresql.org `/docs/current/` | 146 (106) | 29,678 (1,153) | 9.4, 5.2 | 6.1, 5.2 |
| doc.rust-lang.org `/std/` | 251 (232) | 254 (232) | 8.2, 5.3 | 6.4, 6.5 |
| docs.astral.sh `/uv/` | 84 (84) | 84 (84) | 5.2, 3.5 | 5.9, 5.8 |
| redis.io `/docs/latest/` | 2,425 (46) | 9,583 (6,873) | 32.9, 27.6 | 35.0, 34.7 |
| docs.python.org `/3/` | 45 (24) | 579 (558) | 6.3, 5.3 | 4.7, 5.7 |
| kubernetes.io `/docs/` | 6,995 (1,065) | 6,995 (1,065) | 29.0, 24.9 | 24.7, 23.6 |
| docs.docker.com `/` | 2,355 | 2,355 | 8.7, 4.1 | 2.8, 3.8 |
| fastapi.tiangolo.com `/` | 166 | 166 | 10.7, 6.3 | 2.8, 4.4 |
| docs.pydantic.dev `/latest/` (`/docs/validation/` after the redirect) | 2,370 (1,215) | 2,370 (1,215) | 8.6, 6.4 | 4.3, 5.0 |
| docs.djangoproject.com `/en/stable/` (`/en/`) | 32,898 (11,252) | 32,898 (11,252) | 26.3, 41.7 | 20.4, 18.9 |
| docs.gitlab.com `/` | 7,483 | 7,485 | 10.9, 7.9 | 5.1, 6.0 |
| developer.hashicorp.com `/terraform/docs` (`/terraform/`) | 7,116 (1,901) | 840 (232), 7,116 (1,901) | 12.2, 9.3 | 12.0, 5.0 |
| prometheus.io `/docs/` | 244 (177) | 244 (177) | 9.3, 3.6 | 3.5, 3.1 |

In the first run after, developer.hashicorp.com's `server-sitemap.xml` (7,145 URLs) did not
answer 200 and only its other sitemap was read; main drops such a sitemap silently too, and
the reply now names it (`<url> could not be read: HTTP <status>`). The second run read it.
docs.astral.sh was listed before too: its start page links every `/uv/` page, and the
sitemap at `/uv/` names the same 84. redis.io stays slow because its 28 sitemaps wait for
the host's 1 s spacing between single requests. MDN stops at 50,000 URLs, English first.

Discovery alone (no browser; main's sitemap code and this design's, alternately, on the same
roots, one run each) took on main and on this design: Kubernetes 24.2 and 22.2 s, Django
(`/en/stable/`) 30.4 and 39.2 s, redis.io 26.5 and 34.1 s, docs.docker.com 2.8 and 1.4 s,
fastapi 2.8 and 1.4 s, pydantic 5.6 and 2.4 s, GitLab 5.1 and 4.3 s, HashiCorp 5.9 and 3.7 s,
Prometheus 2.6 and 1.3 s. The two slower ones read more: Django's `/en/stable/` is listed by
no sitemap, so the path probes and `/en/stable/objects.inv` (680 pages) ran; redis.io's
`/docs/latest/sitemap.xml` (6,868 URLs) was not read on main. Not asking `/sitemap_index.xml`
when `/sitemap.xml` answered saves one request a site.

**Where a map's time goes (measured 2026-11-19).** Each request was timed in one
in-process service, as the daemon builds it, on uv, fastapi, pydantic and prometheus docs.
A map is a chain of requests to one host: the page's own hops, robots.txt, two to four
sitemaps. Single requests to a host start at least 1 s apart, plus up to 0.5 s of jitter
(`default_min_interval_s`, `default_jitter_s`), and each request took 0.05-0.4 s on the
network. A map with the page cached (1.1-4.0 s) is almost all waits for the next start.
After a browser read, the HTTP-first background comparison (section 5) asks the same URL
over plain HTTP, and while a host is untrusted that takes one more slot per page hop. A
fresh `HEARTH_HOME` adds the daemon's and Chrome's start (about 2.5 s).

The November 19 implementation started robots.txt and the root sitemaps once the gate
admitted the first request for the page. A page
answered with no request to the host (from the cache or a site API) is read first, as
before. When the page lands on another site or outside the asked directory, that work is
dropped and discovery starts again from where it landed. The early step does not follow
robots.txt to another host; it gives up instead.

Before and after: `hearth map <url> --limit 50000 --json`, main (4b5833d) and this design,
alternating. Five runs each; each run used a fresh home: a first call (daemon and Chrome
start, page not cached), then a second call (warm daemon, page cached). Median seconds:

| Site | Fresh home, main → this | Warm, main → this | URLs |
|---|---|---|---|
| docs.astral.sh `/uv/` | 9.38 → 9.27 | 4.69 → 4.47 | 84 → 84 |
| fastapi.tiangolo.com `/` | 10.93 → 7.85 | 2.08 → 2.22 | 166 → 166 |
| docs.pydantic.dev `/latest/` | 6.82 → 6.64 | 3.27 → 3.52 | 2,371 → 2,371 |
| prometheus.io `/docs/` | 7.93 → 7.94 | 2.01 → 1.98 | 244 → 244 |

The machine was shared with other jobs, and main's own medians moved by up to 1.4 s from
one round to the next. The timeline is the firmer evidence. With Chrome running and the
page not cached, discovery now finishes while a slow page is still loading (fastapi:
8.57 → 5.56 s; prometheus 8.14 → 6.97 s; uv 7.88 → 6.89 s). The page waits for no
discovery request.

Tried and not kept: starting discovery at once was 1.6 s faster on uv and 1.4 s faster on
prometheus in a fresh home, but 1.3 s slower on docs.pydantic.dev (7.19 → 8.47 s), whose
start redirects to pydantic.dev. robots.txt took the asked host's first slot ahead of the
page, and following it to pydantic.dev took a slot there too. Not waiting more than 0.5 s
for the page's first request was slower again on pydantic in a fresh home (7.45 → 8.49 s).
A map's wait between requests is the host pacing policy. It was not changed here, so warm
maps are not faster.

**Map scheduling, November 20.** Once Chrome has followed the start page's redirects and
reached DOMContentLoaded, discovery starts on the landed host. Directory sitemaps and the
Sphinx inventory can finish during the page's usual settling, scroll and extraction.
A redirect on the page's path therefore keeps its ordinary pacing without queuing behind
the map's robots.txt. If the final document URL changes again, the provisional discovery
is discarded. A cache, adapter or other read without a browser landing starts discovery
when its document returns. The complete page still contributes links. Even a documentation
page listed in a substantial sitemap can add an unlisted link on scroll.

On November 20 the full start page added 212 URLs across 17 of 21 readable sites.
Starting discovery at landing saved a median 0.23 s per readable pair against the same
pacing with the old scheduling (one fresh-cache CLI call per arm and site). All 21 URL
lists matched main in order. A local page with twelve sitemap-listed siblings added a
link only on scroll. Skipping the pass would have lost it.

### Commercial fallback

`[fallback.firecrawl]` has `enabled=false`, `credentials="firecrawl-cli"` and
`monthly_credit_cap=200`. MCP scrape and batch calls may override enabled with
`fallback: bool | None`. Only `blocked` can trigger recovery; other failure statuses
remain final. Original and final URLs must pass host policy, permit retries and
fallback, and resolve entirely to public addresses even if local reads are enabled.
Admission is repeated after waiting, including changed config and credential references.

Credential references support the CLI's exact macOS credentials file (`apiKey`),
`env:NAME`, or `keychain:SERVICE`. Secret values never enter documents or logs. HTTPX
posts to `/v2/scrape` with only `url`, `formats=["markdown"]`, `onlyMainContent=true`
and `storeInCache=false`. Firecrawl selects its default parsers and proxy; the review's
live reproduction failed with the former overrides. No actions or identity overrides are sent. The
provider's internal transport is outside this repository's control; the public API
does not expose a comprehensive guarantee about it. `api_url` supports trusted HTTPS
endpoints and literal loopback HTTP fixtures; redirects are refused.

Calls are admitted at most eight times a minute. Atomic SQLite reservations share the
cache database and survive cache clearing. Responses settle the actual reported
`data.metadata.creditsUsed`, including charged failures. An explicit `success=false`
without reported credits is uncharged and releases its reservation. Before a scrape,
the client reads `/v2/team/credit-usage`; a lost or ambiguous response triggers another
balance lookup. Within the same billing period, a positive balance decrease counts
conservatively toward the cap (it can include other clients' spending). A zero delta,
changed billing period or unavailable lookup cannot prove the charge: the reservation
estimate remains visible and counts toward the cap, while later calls can use the
remaining allowance. Lookup network budgets exclude scheduler waiting. Empty lock files distinguish
live reservations from interrupted owners; monetary state remains in SQLite. Used,
reserved and unresolved amounts appear in stats and doctor without reading credentials.
For each dispatched scrape with a known outcome, the ledger records whether Hearth
returned usable Markdown. Stats and doctor report the current UTC month's recovered
reads and attributable credits, including charges on failed reads. They divide those
credits by the number of recoveries when all tracked charges are attributable and
there are no interrupted requests with uncertain charges. Earlier records and unsent
reservations without an outcome are listed separately. This accounting stores no URLs.
Dispatch admission spans processes: it rechecks current UTC month and allowance,
including unresolved estimates, after queuing and immediately before HTTP headers.
Provider `Retry-After` headers (seconds or HTTP-date) persist in SQLite as soon as the
headers arrive, and queued calls recheck that cooldown before dispatch. A handoff lock remains held
until actual header dispatch is acknowledged, then starts the 7.5-second floor. Crashed
handoffs preserve a conservative delay. Unsent traced cancellations settle at zero;
unobservable failed attempts remain uncertain.
The daemon identity includes enabled state, cap, endpoint and credential references,
so a client with different paid-call authorization cannot reuse the daemon silently.

Successful recovery returns tier `fallback`, provider/credit metadata and the header
`via firecrawl (fallback, N credits)`. Its cache key includes the effective opt-in,
the TTL never exceeds browser content, and cache reads revalidate both hosts.
Provider HTTP success is not proof of readable content: the returned title and
Markdown pass through the shared login, consent and challenge detector. A detected
wall retains its status, evidence and provider/credit attribution, but has no Markdown
or content statistics. Reported charges are recorded even when no content was recovered;
there is no retry. Detection uses CJK-aware content units to distinguish short walls
from substantial articles. Cache schema 3 invalidates earlier accepted wall documents
without clearing credit-ledger tables.
Provider Markdown is saved as a document for eval replay, not as the original blocked
snapshot. Unavailable credentials, accounting failures and caps retain the original
block with a visible reason. Local fake API tests exercise this path without spending.

### Egress routes

`direct` is implicit and cannot be redefined. `[egress.NAME]` holds an HTTP, HTTPS or
SOCKS5 `proxy` URL without embedded credentials, plus an optional `keychain:SERVICE`
reference. The Keychain account is the proxy username; its password is loaded only
inside the credential boundary. `[routing]` selects defaults for `scrape`, `batch`,
`crawl` and `eval`, all initially `direct`. The policy hash includes these non-secret
settings, so daemons with different routing requirements cannot be silently reused.

Commercial VPN providers commonly offer SOCKS5 endpoints with separate service
credentials. Chromium does not support SOCKS5 authentication. Consequently, both Chrome and HTTPX use an authenticated loopback
HTTP/CONNECT relay owned by the engine. The relay resolves and guards the destination,
then connects through the selected fixed upstream, verifying its resolved peer and normal
TLS identity for HTTPS proxies. CONNECT passes encrypted origin bytes unchanged.
The relay has bounded parsing, rejects ambiguous framing, and strips proxy credentials
before forwarding HTTP. Policy changes cancel active relay connections. Failed auth,
connection or route resolution latches `egress_unavailable`; there is no direct escape.

All destination paths use the same selection: navigation, subresources, redirects,
direct files, adapters (including token requests), robots/sitemaps and Firecrawl API
requests. SearXNG remains outside this process. Direct network peers retain the existing
address guard; ordinary proxied responses verify the exact local relay peer and the relay
verifies the configured upstream. Intercepted Chrome downloads do not expose that CDP peer;
they require the relay's verified send receipt for the URL, or its origin for an encrypted
CONNECT tunnel. An `Unknown` CDP address space alone never admits a download.
A separate proxied Chrome instance disables non-proxied WebRTC
UDP with Chrome's supported policy flag. It retains ordinary automation and user-agent
behavior. Hidden Chrome also uses Playwright's supported background-network and search
startup suppression: a guarded local product run observed unsolicited connection attempts
before those flags, then zero afterward. Both Chrome managers share `browser.max_tabs`
capacity. Proxy dispatch pacing
uses origin response acknowledgement, because writing to a local relay does not prove
that the upstream request has started. Paid plaintext calls reauthorize immediately before
the relay writes to the origin, with a request-local callback token removed before forwarding.
HTTPS ignores internal CONNECT trace events and authorizes the tunneled provider request.
Proxy authentication failure before provider dispatch settles at zero; an unobservable
failure after the provider write remains unknown. A client closing a partial response
does not disable other requests using the same proxy bridge.

Every document records `diagnostics.egress` and the ordered `egress_routes` required during
the read, including failed attempts; the rendered header displays them on a `Network route:`
line. The line names the network exit, not the reader: `direct` is also a reader tier, and a
failed browser read of the Docker Engine API v1.57 reference showed only `Route: direct` while
its JSON said `tier: browser`, which read as a direct fetch. The status line of a failed read
that got a response names its reader too (`Status: NOT_FOUND (error_page) · HTTP 200 · via
browser`), as a successful read's does. Routing configuration and job partition
cache entries. A cached document keeps its original route provenance. Unknown or failed
routes are visible errors even when another route could reach the same URL.

Local HTTP, HTTPS and SOCKS5 authenticating fixtures test the actual network boundaries;
a commercial provider's endpoint has not been verified live. `docs/CONFIGURATION.md` shows
the Keychain credential setup; no credentials are stored in config.

## 5. The fetch ladder

The shared `Tier` contract also reserves `fallback` for an explicitly enabled
external provider. It remains distinct from the browser and direct tiers.

`Engine.scrape(url, options)` always returns a `Document`. It does not raise for
expected outcomes: a blocked page is a `Document` with `status="blocked"`.

1. **Policy.** Normalise the URL. Refuse schemes other than http(s). Refuse private,
   loopback and link-local addresses unless config allows them. Apply the host's policy:
   deny, or wait for the host's pacing slot.
2. **Cache.** Return a stored `Document` if it is younger than the allowed age and the
   caller did not ask for `fresh`.
3. **Video.** Video-first pages (YouTube watch, Shorts and youtu.be links, Vimeo, TED talks,
   Loom, Dailymotion, Twitch VODs) return metadata, chapters and a timestamped transcript
   (see Video tier). Articles that embed a video keep their article text.
4. **Adapter.** If an adapter matches the URL, it fetches through the site's public
   endpoint and builds the `Document` itself.
5. **Direct.** If the URL looks like a non-HTML resource (extension, known raw-content
   host, `/pdf/` path), fetch with `httpx` and route on the response content type and
   magic bytes: PDF to the PDF reader, Word, PowerPoint and Excel to the Office reader,
   text-like types returned as text. HTML here falls through to the browser.
   After adapters, an extensionless URL on an `api.` hostname can answer from a short,
   cookie-free HTTP read when it returns JSON, text or XML. This uses the same dispatch
   and peer admission as other direct reads. Host pacing uses the caller's deadline,
   and the probe's own short limit applies to the transfer; reaching it says nothing
   about the site, so it does not slow bulk pacing for the host. Redirects, HTML and unusable responses
   take the ordinary reader. A JSON 404 with a short body (up to 8 KiB) can itself answer
   the request. Its status stays `not_found` and the reply shows the service's own
   message, limited to 300 characters. Any other HTTP error with a JSON body or no body
   names the status, the address that answered and the service's message or its body
   (up to 300 characters), or says the body was empty and that this does not show that
   no records exist. When the message names a column the service does not know ("No such
   column: issued_date", "Unknown column", "column ... does not exist"), the next step says
   how to see the columns: for a Socrata dataset (a `/resource/xxxx-xxxx` address or `$`
   parameters) the same address with only `$limit=1`, otherwise one record read without
   the column parameters (`engine/column_errors.py`). Austin's permits named no columns in
   their 400 and the tester found `issue_date` by trial (2026-11-26 civic re-run). A rate limit is terminal for the original site. A
   browser-only request, a saved pass or a host rule against retries skips the probe.
6. **Browser.** Navigate, settle, capture a `PageSnapshot`, detect blocks, distill,
   emit Markdown. If the navigation turns out to be a download or the snapshot is an
   embedded PDF viewer, fetch the bytes through the browser context and go to the PDF
   reader. With `[http_first]` enabled (the default), a host whose pages have read the
   same over plain HTTP as in the browser is asked over HTTP first, and a page Chrome
   cannot finish in time is answered with its plain HTTP reading (see HTTP first below).
   A page whose scripts drew an error screen over a 2xx response that holds the page is
   answered with that response, read without a browser (Block detection, below).
7. **Classify and retry.** Thin or blocked results are labelled. A recognized bot
   challenge gets one owned-browser attempt (browser recovery, on by default). Thin or
   failed recovery cannot replace the original wall; rate limits stop escalation.
8. **Copies.** A blocked or gone page is read from an open copy of the same paper or an
   archived copy of the same URL, labelled as such (see Copies). Otherwise the failure
   from step 6 stands.

Every step runs inside the read's one deadline, and a refusal is not waited out (see
Failing fast).

Three behaviours observed while building the eval set that the ladder must handle:

- A response with an error status and an empty body makes Chrome fail the navigation
  (`ERR_HTTP_RESPONSE_CODE_FAILURE`). The status still has to reach the `Document`:
  404 and 410 are `not_found`, not a generic error.
- Status is evidence, not a verdict. One site served a complete article with HTTP 521.
  When the page has substantial content and no block markers, it is `ok` with a warning.
- A navigation that becomes a download ("Download is starting") is handed to the direct
  tier, which decides between PDF, Office, text and `unsupported`.

PDFs (`content_type="pdf"`) are parsed in a subprocess, so the scrape deadline can kill a
hung parse and the native library never shares a thread:

- PDFium yields characters with their font, size and position. `engine/pdf_layout.py`
  groups them into spans, lines and paragraph blocks; `pdf_structure.py` finds headings,
  code and reading order across columns.
- The file's bookmark tree becomes nested Markdown headings at each bookmark's own level,
  so `outline` and `section` reach sub-sections (RFC 9110: 311 sections). Without
  bookmarks, headings come from font size and numbering.
- Drawn cell borders or recurring text columns can establish a PDF table. In an open
  table, the header locates the columns and every value must fit an observed column.
  Group headings qualify their child labels. A value centered under a shared rule gets
  the parent heading in its own Markdown column. Ambiguous layouts keep their text.
  Smaller type displaced from its baseline retains its superscript or subscript in prose
  and cells.
- In open financial statements, printed dates and period labels locate the columns even
  when the row-label column is unnamed. Centered or right-aligned period groups qualify
  their children as `parent / child`. Recurring amount positions must agree with the dates
  and each figure must fit one column. Keep printed accounting marks, blank cells and
  section rows, with the caption and units immediately before the table. Ambiguous periods
  or amount positions leave the region to the ordinary PDF reader.
- A password-protected file is `unsupported` (`pdf_encrypted`), as are files with no text
  in the pages read, from the text layer or from OCR (`pdf_no_text_layer`; the evidence says
  whether OCR was unavailable, and why, or found nothing). Bytes that are not a PDF, or a file cut off
  before its end marker, are `error` (`invalid_pdf`). A complete file with a damaged
  cross-reference table is rebuilt by PDFium and read.
- Characters beyond U+FFFF (math italic and bold letters) arrive from PDFium as two UTF-16
  halves and are joined into one character; an unpaired half becomes U+FFFD. Left apart they
  could not be written as UTF-8 and the parser died: 34 of the 36 public PDFs that failed
  with "PDF parser exited without a result" on 2026-11-17 (research papers from vldb.org,
  usenix.org, microsoft.com, ceur-ws.org, papers.nips.cc) reproduced exactly this crash.
- A parser that dies says why: the last line of its traceback (`invalid_pdf`, "PDF parser
  failed: ...") or the signal that killed it (`parser_killed`).
- **Long PDFs are read a window at a time.** A read converts at most 300 pages
  (`PDF_PAGE_CAP`), from page 1 or from `first_page`. A document that holds only some of
  the PDF's pages carries `pdf_partial`, the page count and range in `meta`
  (`pdf_pages`, `pdf_first_page`, `pdf_last_page`), and one line under the warnings:
  "Partial PDF: only pages 1-300 of 2,727 were read; hearth reads at most 300 pages per
  request. Continue with first_page=301." Page comments keep the PDF's own page numbers,
  and a heading level inherited from a bookmark before the window still nests the window's
  headings. A `first_page` past the end is `error` (`pdf_page_range`).
- **A read with a query searches every page the time allows.** The window is for reading
  in order; a question's answer can be anywhere. With `query` on `scrape` (MCP and CLI;
  not with `save_to` or `section`) the parser has no page cap, only the time limit below,
  from page 1 or `first_page` to the end (`pdf_search` in `meta`). `batch_scrape` and a
  search's `scrape_top` carry their query into the read only for data files, so they still
  read a PDF's first window. When the time limit stops a search, the line says which pages
  were searched, for example "Partial PDF: only pages 1-412 of 480 were searched for the
  query; parsing stopped at the time limit. Continue with first_page=413." A read without a
  query keeps its window and its line. The cache keeps the two apart: a searched reading is
  stored under its own key, and a query never reuses a window that stopped at the cap
  before the end (`cache.py`). Measured 2026-11-30 on the California Transportation
  Commission's 480-page 2026 SHOPP (6.2 MB; 2 pages without a text layer, read by OCR):
  converting runs at about 105 pages a second (page 300 at 2.8 s, page 480 at 4.5 s, three
  runs, load average 4.4). Asked for one county's pavement work on one route, the read
  returned pages 1-300 (68,925 words, parsed in 4.45 s) with passages from page 280 and
  earlier, while every page naming both that county and that route lies on pages
  305-312. Now it searches all 480 pages (108,449 words, parsed in 5.8 s at load average
  7.7; 10.7 s of daemon time with the 6.2 MB download and 13.3 s for the command from a
  cold home, 0.85 s for a repeat from the cache), and the passages come from pages 304-312
  and 452. The 15 s
  parse limit, the 50 MiB size cap and the OCR stop rule are unchanged; the 300-page cap
  still bounds a read without a query (set on 2026-11-17 in `fcffc2de` to fit the time
  limit, below). Bookmark positions are located only on the first 300 pages read, as in a
  window (each costs a page load: 13 s for all of Django's 2,953-page manual, below);
  later pages place bookmarks by title alone. On the SHOPP (22 bookmarks) the Markdown was
  identical either way.
- **Why 300.** Parsing has 15 s (`PDF_TIMEOUT_S`) inside the 30 s scrape deadline. CPU
  time to page N, which is close to wall time on an idle machine, measured on 12 public
  PDFs of 181 to 2,953 pages on 2026-11-17: page 300 took 4.7-8.9 s on 9 of the 10 that
  reach it; page 400 took up to 11.3 s; page 500 took up to 13.5 s, before opening, the
  outline and writing the result. The earlier 500-page cap (with a refusal above it) was
  not recorded with a reason and did not fit the budget even idle. Under that day's load
  (load average 20-50 on 12 cores) wall time to page 300 was 7.3-23 s on the manuals and
  36 s on the dense report; the time limit below covers those reads.
- **The time limit.** No page count bounds time: a dense 487-page annual report needed 18 s
  of CPU for 300 pages and a 181-page proceedings 15.9 s for 150. The worker checks the
  clock before each page and stops when twice its slowest page so far would pass the
  deadline less 0.5 s; the pages read are returned with `pdf_partial` and `pdf_time_limit`
  ("parsing stopped at the time limit"), and the read is not cached. The parent still kills
  a parser that hangs inside one page (`timeout`).
- The bookmark tree is read whole, but destinations are located only on pages that are
  read: loading every bookmarked page took 13 s on Django's 2,953-page manual.
- **Measured coverage** (2026-11-17, the 104 public PDFs from that day's search-result
  reads, re-read one at a time): all 42 that had failed with a parser error or timeout now
  read (37 whole, 4 to page 300, 1 to the time limit at page 136); 31 of the 32 over the old 500-page cap read their
  first window (1 stopped at the time limit; 1 had grown past the size cap); the 15 with
  some textless pages read as before, except two of 447 and 457 pages, now read to page
  300; 13 remain over the size cap and 2 have no text layer.
- **Size cap.** The direct and browser-download tiers stop reading a PDF at 50 MiB
  (`PDF_CAP`) and anything else at 5 MiB (`TEXT_CAP`), so one read's memory, temporary file
  and download time stay bounded. 10 of the 13 public reads over the cap were PDFs of 55 to
  103 MB (the other 3 were two PowerPoint decks and a mail archive at the 5 MiB cap). A
  50 MiB prefix cannot be read: PDFium refused all 4 tried ("Data format error"), since the
  cross-reference table sits at the end. Range requests could do it: 8 of the 10 servers
  answered `Range` with 206, and PDFium's lazy reads for the first 300 pages touched 7.7 MB
  of a 55 MB file (three 4 MiB blocks) and 26.6 MB of a 61 MB one (nine). With the first
  46 MiB plus the last 4 MiB and zeros between, the 55 MB file read all 300 pages with the
  same 116,114 words as the whole file; the 61 MB one read 300 pages but silently lost
  1,158 of 81,579 words whose bytes fell in the gap. Not built: it needs a ranged tail request in the fetch layer, a sparse `RawResource`, and a
  worker that stops at the first page reading a byte it was not given.

**Scanned pages (OCR).** On macOS a page without usable text is read by OCR in the same
parser subprocess, page by page, inside the same deadline (`engine/pdf_ocr.py`):

- **Which pages.** A page with no text layer, or with fewer than 20 words over one image (or
  a form holding one) that covers half the page or more: a scan stamped with a filing header
  or a Bates number. Every other page keeps its text layer, so a mixed PDF is read both ways.
- **How.** The page is rendered in grey at 200 dpi (at most 12 million pixels) and read by
  Apple's Vision framework through PyObjC: accurate level, language correction, automatic
  language detection (Chinese came back as Latin noise without it; English read the same).
  The recognised lines become paragraph blocks (`pdf_ocr_layout.py`: pieces of a row join, a
  step beyond 1.4 typical line steps or an indented first line opens a paragraph, the size is
  the block's median box height) and pass through the same reading-order, heading and list
  rules as a text layer, so two columns read left then right and a larger title is a heading.
- **What the caller sees.** `pdf_ocr` in the warnings, `pdf_ocr_pages` in `meta`, `(OCR)` in
  those pages' comments (`<!-- page 3 (OCR) -->`) and a header line: "OCR text: 2 pages read had
  no usable text layer, so their text was recognised from the page image on this machine and
  may misread characters, numbers and names." Pages OCR finds nothing on stay empty and keep
  `pdf_pages_without_text`.
- **Time.** OCR pages count toward the existing stop rule (twice the slowest page), so a long
  scan returns the pages read with `pdf_partial` and `pdf_time_limit` and continues with
  `first_page`. Each recognition also gets the time left as its own limit: on 2026-11-18 the
  first recognition in a process took 30-35 s three times, and two processes in a row gave
  up after 60 s and 120 s before the next took 31 s, against 0.1-0.6 s otherwise. The cause
  was not established: 3, 5 and 10 idle minutes, a new image size, a fresh copy of the
  interpreter and 58 fresh processes over 24 minutes (0.2-0.5 s each) did not reproduce it. A recognition that runs out of time
  ends the read with what came before it; when nothing came before, the read is `error`
  (`timeout`) with a retry hint rather than `pdf_no_text_layer`. It also starts one detached
  process (at most one per 180 s) that recognises a sample line, so the slow load finishes
  and the next read is quick.
- **Measured** (2026-11-18, M3 Pro, load average 25-48 from other work): through `read_pdf`
  the eight synthetic scans read 99.4-100% of characters; a 20-page scan read in 3.4 s at
  150 dpi and 3.7-4.3 s at 300 dpi (4.6-5.9 pages a second, including the subprocess start);
  a one-page scan took 1.8-2.0 s against 0.8-0.9 s for the same page as text. Text PDFs do
  not load PyObjC (a unit test checks it), and the nine PDF eval cases parsed in 6.2 s against
  6.7 s on `main` (the least of nine runs each, load average 6-7) with identical output.
- **Not covered,** measured on the same synthetic scans: a page turned 90 degrees returns no
  text; a ruled table is read column by column, not as a table; Chinese lines are joined with a
  space. Ukrainian (Cyrillic), a handwriting-style font (Bradley Hand) and 10 degrees of
  rotation read fully. Real handwriting was not tested.
- **Without OCR** (Linux, or PyObjC missing) the reader behaves as before and the
  `pdf_no_text_layer` evidence says why OCR was unavailable. `hearth doctor` has a `PDF OCR`
  line: it recognises a sample line in a fresh process, as a worker would, and reports the
  engine and the time; off macOS it says OCR is unavailable without failing.

Office files (`content_type="office"`), recognised by content type or by the parts inside
the ZIP (`word/document.xml`, `ppt/presentation.xml`, `xl/workbook.xml`), so a link without
an extension or a browser download works too:

- Word: mammoth converts the document to HTML, which the engine's fragment emitter turns
  into Markdown with headings (including the Title and Subtitle styles), lists, links and
  tables.
- PowerPoint: one `## Slide N: <title>` section per slide, bullet levels kept, tables as
  Markdown tables, speaker notes as a `> Speaker notes:` line.
- Excel: one `## Sheet: <name> (R rows x C columns)` table per sheet, read-only and values
  only, bounded to the first 200 rows and 30 columns with a note that the rest is not
  included; trailing empty rows and columns are dropped and midnight timestamps print as
  dates.
- A file the parsers cannot read is saved and reported `unsupported` with
  `unreadable_office`. Office documents are cached like other files.
- Measured: calibre's DOCX demo 1,665 words; Microsoft's Financial Sample workbook (a
  `go.microsoft.com` link with no extension, read through a browser download) as a
  701 x 16 sheet.

A focused read of a direct CSV or XLSX download scans the source records at every size.
A whole read keeps its ordinary format and 5 MiB inline cap.
The direct reader admits each redirect, counts bytes while streaming to a private temporary
file, and rejects transfers above 96 MiB. A subprocess scans sheets and delimited records under
the scrape deadline. It keeps at most 12 rows and 12 columns within the smaller of
`max_chars` and 2,400 characters. Whole-word label coverage ranks rows, with exact labels breaking ties. Numeric
selectors count in identifier and period columns. Each matching row keeps leading keys,
including zero-padded codes. A question in several parts (split at commas, semicolons,
"and", "or" and "vs") keeps every key it names (`keyed_rows.py`): rows are grouped by the
question's words their labels hold, a group whose words another group's contain drops out
(the Dallas row's "city" and the Texas row's "Texas" beside Austin's "Austin city, Texas"),
and the first row of each key comes before a second of any. A part with a capitalised name
that found no row is said so: "No row names: Fresno." Before, the Census places
file asked for "Austin city" and "San Jose city" returned San Jose twice and Austin never,
because a name matching more of the question's words won alone (2026-11-26 civic re-run).
A question in one part is grouped the same way, so names of one column given without commas
are alternatives and names of different columns must all hold: on FAOSTAT's production
file "India Russian Federation Wheat Production 2022" returned only the Russian Federation
row and, with "United States of America" added, only that row, because the longer name held
more of the question's words; the same question with commas returned 63 rows, since "of"
from "United States of America" made "Beer of barley, malted" a key beside Wheat (main
`75fab5b` did the same, 2026-11-30). A function word ("of", "the", "and", "as") matches no
label or code on its own, full cell or fragment, unless the question writes it in capitals
("AS"): "as of 1 July" matched American Samoa's ISO code "AS" and added its three rows to
Nigeria's (main before PR 206 returned American Samoa's rows instead of Nigeria's). In a
question in one part the capitalised words are not taken as one name every row must hold,
as "Korea Mexico Germany" is three countries. In a question in parts
(`table_names.py`), a part whose names one key holds whole is one name, or a name with its
place, and only such keys answer it (so San Antonio does not answer "Austin city Texas");
a part no key holds whole names several things, and each key holding one of them answers
it. "India, Russian Federation, United States of America Wheat Production t Y2022" lost the
United States, whose part also held the item and element, and "India Russian Federation,
United States of America ..." lost India and the Russian Federation, without a word. A name
of the question no kept row holds is said, adjacent words together ("No row names:
Russia." beside India's and the United States' rows, the file writes "Russian
Federation"); a name is a capitalised word that is not a column name, a function word or
a word that asks ("Which", "Show", "Total"). A row whose possible words
are a subset of a key already found is skipped before its cells are decoded (the CSV
pre-filter and the workbook's shared-string test below), which is what makes the grouping
safe to skip by. The three countries' wheat rows came in 12.4 s on the 520 MiB file, with
commas 13.3 s. When no measure column is named and at most five
rows match, they come with every column if the row is no wider than 12 columns and the
reply fits; a wider row comes as `column: value` lines of its non-empty cells, a "Row N:"
line before each, when they fit; otherwise the reply lists source column names within the
budget and asks for one. DOR's Seattle row came without its three rates until a second call
named them, and a childcare price map's San Mateo row (14 columns) came with its five key
columns and the note, after which the panel agent gave up (2026-11-30); main did the same.
Now the one call shows all fourteen values, `mcinfant_weekly_median: 554.56` among them. A
column name alone returns the first rows from sheets with that heading. CSV with no declared charset uses UTF-8 first and retries Windows-1252 if decoding
fails.
The count includes ties that exceed the budget. Concurrent questions share the source
download and each worker scans a pinned copy. Later questions can reuse the same bytes
within the file cache lifetime. The retained file contains the original bytes. Each
workbook lookup reopens the ZIP and decodes worksheet XML in its own worker.

**Official data series** (2026-11-30). A twelve-task run on official statistics (FAOSTAT,
World Bank, Eurostat, UN, OECD, IMF, BLS, BEA, EIA, WHO) ended 8 answered, 2 partial and 2
failed, and the failures and the slow tasks came from four reading defects, each reproduced
on main `75fab5b`. What changed, with the reply before and after (each read in its own empty
home, `--no-fallback`, wall seconds of the CLI call):

| Read | Before | After |
|---|---|---|
| OECD SDMX API, `format=csvfilewithlabels` (1,524 bytes) | `UNSUPPORTED (binary)`, saved as `.bin`; 2.9 s | `ok · text`, the three rows; with "Korea Mexico Germany 2023 hours" a 3-row table with country, `TIME_PERIOD` 2023 and `OBS_VALUE` 1338.8, 2228.3, 1872; 3.1 s |
| The same, `format=jsondata` | metadata and `data.dataSets: 1 object`; with the query, dimension labels and no value; 3.1 s | one row per observation (section 8, SDMX-JSON); 2.6 s |
| UN WPP2024 demographic indicators, 24.9 MiB XLSX, "Nigeria 2000 2010 2020 Total Population, as of 1 July (thousands)" | "Rows: 2 matched", both title lines; "Columns: United Nations"; 6.5 s | Nigeria's 2000, 2010 and 2020 rows with that column (126382.494, 166642.886, 213996.181); 7.4 s |
| The same with `offset=1500000`, `max_chars=3000` | `ERROR (size_limit)` | `ok`: the file's size, why offset cannot page it, every column name and the first rows |
| FAOSTAT `Trade_CropsLivestock_E_Americas.zip` (9.6 MiB), Brazil's green coffee exports 2015-2022 | `ERROR (network) Browser response exceeds size cap of 5242880 bytes`; 3.0 s | eight lines in tonnes, one per year, and the archive's other files named; 3.2 s (5.9 s before the scan speed-up below) |
| FAOSTAT `Trade_CropsLivestock_E_All_Data_(Normalized).zip` (260.8 MiB) | the same network error | `ERROR (size_limit)` naming 260.8 MiB and the 96 MiB cap, from the declared length, nothing downloaded; 2.0 s |

- **CSV by content** (`delimited.py`, `table_text.py`). A text body is a table when most of
  its first 200 records share one width under one of `,`, tab, `;` or `|`, after at most 16
  title rows, and its header has short, mostly distinct labels. The width must be 2 when the
  server calls the body CSV (a CSV media type, an SDMX `+csv` type or a `.csv`/`.tsv`
  attachment name) and 3 otherwise, so a log line ("12:00:01,123 INFO ...") is not taken for
  a two-column table; a body that starts with `<`, `{` or `[` never is. Such a body served
  as an SDMX CSV type, `text/plain` or a binary type reads as text and is cached whole; a
  query then selects its rows with the scan below, in the same worker. `+csv` types are text
  everywhere (`content_kind`).
- **The header under a title block** (`table_header.py`). The header is the first of the
  top 64 rows that fills at least half as many cells as the widest of them, and two at
  least; a title, a note or a group label fills one. WPP2024 puts its header on row 17,
  under titles, a citation and the group label "Population". A sheet whose first row is the
  header keeps it. The workbook reader decodes those 64 rows of every sheet before skipping
  rows by their shared strings: the second sheet had skipped its header after the first
  sheet's match and taken a Nigeria row for it. Column words are split as the question's
  are, so "Population," in a column name is not taken for a row name.
- **Columns a value needs.** A column named for a year the question asks for (`Y2015`,
  `2015`, `2015 [YR2015]`) is selected, and each asked year of a matched row is a line of its
  own beside the row's labels and unit: FAOSTAT's regional files hold a column per year,
  and Brazil's exports were one row of 201 columns. A long table with no measure named
  shows its `Value`/`OBS_VALUE` column. The cells that matched the question, a period key
  (`TIME_PERIOD` before `WORK_PERIOD`) and a unit column with a value come before other key
  columns: an SDMX-CSV export has 30 key columns, and the first answer showed twelve codes
  and no year.
- **Zipped data files** (`table_archive.py`). A `.zip` address is read directly and is a
  table when it holds a workbook or a delimited member. The largest `.csv`, `.tsv` or
  `.txt` member is scanned as it inflates; the reply's first line gives the archive's size,
  the member and its unzipped size, and names the other files (flags, codes, a second copy
  without flags). An archive whose first entry is neither a data member nor a workbook part
  keeps the 5 MiB cap, so a software archive is not downloaded to 96 MiB.
- **The cap stays 96 MiB.** It covers FAOSTAT's 32.4 MiB production file with room to
  grow, and a declared length over it is refused before any byte is read, naming the size
  and the cap. The 260.8 MiB trade file stays out: the 32.4 MiB file inflates to 520 MiB of
  CSV (4.2 million rows), and reading that took most of a 30 s read (below); eight times
  more would not finish. A file a query read in full past the 5 MiB inline cap is named
  with its size on the reply's first line. The scan keeps its fresh budget after the
  download (section 5, Failing fast).
- **Scan speed.** Matching each cell cost about 6 µs a row: the 520 MiB file took 28 s to
  scan (inflate 0.2 s, CSV parsing 3.7 s) and the first live read stopped at the time limit
  with three rows. Once a row has matched, a CSV row is skipped before its cells are
  matched when the question's words in its text are a subset of a key already found, or,
  in a question in parts, when it lacks every part's names. Measured on the same files:
  the Americas query 3.2 s to 0.5 s; "India Wheat Production 2022" on the 520 MiB file
  8.5 s; "Brazil Coffee, green Production 2020 2021 2022" 9.5 s (19.9 s with the first
  pre-filter, which counted words). Live, that read ended complete ("3 matched · 0
  omitted") 21.2 s into the daemon's read with the first pre-filter, download included.
- **A whole read over the inline cap** (`table_preview.py`). The scrape tool's read of a
  table address without a query, a section or `save_to` downloads it as a query would and
  answers `ok` with its size, why offset cannot page it, how to query it, each sheet's
  column names and its first three rows (an archive's data member likewise, at any size).
  Before, the paged read of a file the row query had just read answered `size_limit`. A
  save, a batch and an evidence read keep the size error and its step.
- **Generic download types.** A table address served as `binary/octet-stream` (or
  `application/binary`, `application/download`, `application/x-download`,
  `application/force-download`) streams like `application/octet-stream`; its first bytes
  still decide the cap, so an archive of images keeps 5 MiB and is not a table. The Labor
  Department's childcare archive (66.2 MiB, one stored 66.2 MiB CSV of 370 columns,
  `2024-11-20 15_29_00 -0500_chunk_1.csv`) answered `size_limit` in 1.4 s; it now gives San
  Mateo County's 2022 row with `mcbto5` 554.56 in 6.1 s.
- **A refused plain request.** dol.gov answers hearth's plain request for `NDCP2022.xlsx`
  with 403 "Access Denied" (Akamai), so the read went to the browser, which read 5 MiB of
  the 87.4 MiB file and answered `ERROR (network)` with "Check the URL and network
  connection". The refusal stands. The browser now refuses a body whose declared length no
  cap admits before reading it, and the reply is `size_limit` naming the file's size, the
  403 and both limits: "the file is 87.4 MiB (91,691,849 bytes). The site refused hearth's
  plain HTTP request (HTTP 403), which reads data files up to 96.0 MiB; the browser route
  carries 5.0 MiB" (3.4 s, nothing downloaded).
- **Every asked column** (`table_rows.py`). A year column is a line of its own however the
  question writes it, `2015` or `Y2015`: FAOSTAT's 88.5 MiB trade file asked for Y2015 to
  Y2022 showed five of the eight columns and cut the rest without a word; now eight lines
  in 11.5 s. Asked columns come before the remaining key columns in a row's table; when
  they still do not fit, a few rows come as `column: value` lines of their drawn and asked
  columns, and more rows get a line naming the asked columns left out ("Asked columns not
  shown, over the 12 a table holds: ..."). The rows of one sheet are drawn under one heading
  when their columns together fit 12, so a row that matched in another column (an ISO code
  beside a name) never sits under another row's heading.
- **Gzipped CSV** (`.csv.gz`, `.tsv.gz`, `.txt.gz`, `application/gzip`). Read like a zipped
  CSV, within the same cap and budget; the first line names the file's size (not the
  unpacked size: the gzip trailer counts only its last member, and the UN's file has
  several). The UN's 16.2 MiB `WPP2024_TotalPopulationBySex.csv.gz` answered `ERROR
  (network)` from the browser's 5 MiB cap; it now gives Nigeria's 2000, 2010 and 2020
  `PopTotal` (126382.494, 166642.886, 213996.181) in 7.6 s. A size refusal on any address
  is `size_limit`, never `network`.
- **A column named with its value** (`table_bind.py`, 2026-11-30, Caltrans's public truck
  counts). A column name followed by a value binds the value to that column: "RTE 205 CNTY QZ
  TOT_TRK_AADT" on Caltrans's truck counts is the rows whose RTE is 205 and CNTY is QZ. It
  returned six rows of other routes whose DESCRIPTION reads "JCT. RTE. 205", and no Route
  205 row, because they held more of the question's words (main before round 1 did the
  same). A value is the numbers that follow (alternatives: "Year 2000 2010 2020"; 84
  equals 084) or the words up to the next column name or number, of which a cell holds the
  longest leading part. Bindings on one column are alternatives, on different columns all
  must hold. A column's name is never a word inside a label fragment ("RTE" in "JCT. RTE.
  205"), though a cell that is the whole phrase still matches ("Area harvested" beside an
  Area column). When no row holds a binding the scan runs again reading its words as row
  values ("TOT_TRK_AADT SM" is the county's rows), and says so when the value matched
  nothing: "No row has RTE 999." A column that names or describes a row (description,
  name, location, place) is shown when the table has room, so each of the nine Route 101
  counts carries its place. Measured on the 0.7 MiB workbook: Route 101's nine rows in San
  Mateo County in 4.4 s (first read), Route 280's fifteen in 1.1 s from the cache.
- **Every matched row can be reached.** The rows a reply shows grow with the `max_chars`
  the caller sets (about 60 characters a row, up to 1,000 rows); without one a row reply
  keeps its 2,400 characters. "SM TOT_TRK_AADT" showed twelve of 77 rows at any size; it
  shows all 77 at 20,000 characters, 40 at 2,400 with "Next rows: offset=39 with the same
  query, or a larger max_chars; save_to (CLI -o) with this query writes every matched
  row". `offset` with a row query continues the matched rows ("rows 40-77 shown"); a key's
  latest row that stands last on a full page is not counted, so no row is skipped.
- **A save of a data file is whole** (`table_export.py`, `table_saved.py`). `save_to` of a
  CSV, XLSX, zipped or gzipped data address writes all rows of all sheets, or with a query
  every matched row (up to 20,000), from the header under any title block down: CSV for a
  `.csv` path (a leading `Sheet` column when more than one sheet has rows), otherwise one
  Markdown table per sheet under `## Sheet: <name>`. The scan worker writes the file and
  the daemon copies it into the allowed root; the reply names the rows, sheets, size and
  format, and "PARTIAL" with the reason when a save stopped at the time limit, the row
  limit or the 1 GiB file cap. Before, a save wrote the bounded reading, the first 200 rows
  by 30 columns, and said nothing: 30,411 characters of the truck workbook. Now "3,463
  rows of 1 sheet, 510.7 KiB, Markdown tables" (its data rows; the workbook's "Preface"
  sheet is empty) in 1.2 s, the volumes workbook "7,258 rows of 1 sheet" in 2.1 s, and
  "SM TOT_TRK_AADT" to `rows.csv` 77 rows and the header.
- **Plain `.tsv` and YAML** (2026-11-30). A `.tsv` address is a table file like `.csv`, as
  `.tsv.gz` already was: it is read directly, with the table download's caps, and a query
  selects its rows. On a local fixture a row query took Chrome 1.43 s before and plain
  HTTP 0.48 s now, with the same row. A body served as `application/yaml` is text, as
  `text/yaml` and `application/x-yaml` already were; it was saved as unsupported binary.

Batch reads use the same query for every table. One scan can match several rows and columns.
A batch output directory requests whole files, like a single-page save. Evidence uses its
question for supplied and discovered tables. Once the read deadline is known, it starts
the scans and quotes the row count, including a partial count at the time limit, with the source rows.
A question without a matching selector gets a source-specific hint. A top search result
uses the search query for its table lookup after the final result order is known.
Deep ranking skips whole-file reads of those tables. Table projections stay out of the
whole-page and search-listing caches. At most two table lookups can download and scan
at once per daemon. Waiting counts toward the enclosing batch or evidence deadline.

### Failing fast

A read that fails fails within its deadline; a read that is slow returns what it has.
`engine/refusal_exit.py`, `engine/still_loading.py`, `engine/recent_failures.py`,
`engine/browser_recovery/teardown.py`.

**Why.** A failed read cost an agent up to 70 s, and the agent then read it again: on
2026-11-26 one question took hearth 185.5 s against 48.6 s for a rival, a FlightAware read,
its retry with a 90 s limit, then a batch with it. The default deadline is 30 s; a failure
should not cost more.

**Where the seconds went** (2026-11-26, main at 9dca03b in its own hearth home, `--no-fallback`,
each phase timed in the daemon by wrapping the engine's tiers; times from the start of the
read, inside the daemon):

| Read | Took | Public read | Plain rescue | Recovery browser | Copies | Reply |
|---|---:|---|---|---|---|---|
| FlightAware `/live/flight/UAL1/history` | 60.0 s | navigation 1.4 s (HTTP 403, `cf-mitigated: challenge`), then 15.2 s waiting for "Just a moment" to clear; it never did | at 8.0 s, HTTP 403 in 0.06 s | from 17.0 s, its deadline moved to 60 s; the check cleared and the page settled (7,140 characters) by 24.0 s, then closing the attempt did not end | not reached | `ERROR (timeout)` |
| TickPick, Warriors tickets | 60.7 s | navigation 1.3 s (403, challenge), 15.2 s waiting | at 8.0 s, 403 | from 17.7 s: the check cleared, 11 words (thin) by 31.6 s, Chrome closed by 32.0 s; then the relay bridge's close waited 28.7 s for an idle tunnel the site kept open | not reached | `ERROR (timeout)` |
| aa.usno.navy.mil API | 26.6 s | navigation 25.4 s until `ERR_CONNECTION_RESET` | at 8.0 s, gave up after 5.0 s | | | `BLOCKED (connection_reset)` |
| Yelp, a restaurant (DataDome) | 6.8 s | navigation 0.16 s (403, DataDome markup), 2.5 s load grace | | 3.7 s, of it 2.5 s load grace; still DataDome | 0.1 s, none | `BLOCKED (datadome)` |
| Zocdoc, a listing (DataDome) | 15.3 s | navigation 0.14 s (403), 2.5 s | | 3.5 s, still DataDome | 8.9 s: archive lookup, then navigation 1.1 s, settling 2.5 s, scrolling 4.0 s | archived copy |

Three causes, none of them the sites' answer time: the 15 s wait for a challenge that a
reader announcing automation does not pass; a recovery that added 43 s past the deadline
(and copies 20 s more); and teardown waits after a recovery had its result. The relay
bridge's wait is Python 3.12's `Server.wait_closed`, which waits for every open connection;
the bridge now closes its connections first (a local test holds a tunnel open). The
USNO server holds each TLS handshake for 12.1 s before resetting it (one `curl`), and Chrome
connects twice before it reports the reset (a local server that holds then resets: two
connections, 3 s apart for a 3 s hold).

**One budget.** A read's wall time, every tier and recovery included, stays within its
deadline: 30 s, or the caller's `timeout_s` (CLI `--timeout`), up to 120. Nothing extends it
any more (until 2026-11-26 recovery could take a read with no caller limit to 120 active
seconds). The recoveries keep their order, the likeliest first: the person's own browser for
a site listed for it (it reads in the time left, at least 3 s), then the recovery browser
(every one of the 23 gains of the November 20 study was a Cloudflare challenge, and on
other checks it fails in about 4 s), then an open or archived copy. The recovery browser
gets the time left less 2 s for closing its Chrome (12 s with a kept profile), less the time
a copy needs when one can follow (`min_time_s` and 0.5 s), at most its own 40 s, and is not
started with under 10 s (FlightAware's check cleared and the page settled 7.0 s into an
attempt, TickPick's took 14.3 s). It waits 8 s at most for a check to clear (Round 2 below).
Copies are not looked for with under
`[recovery] min_time_s` (5 s, formerly the 20 s they could add). A recovery not started
because of the deadline is named in the reply: "Not tried in the time left: an open or
archived copy." A recovery's close is given its reserve; a close that takes longer goes on
in the background, never cancelled, and the reading is returned (FlightAware's attempt
above had read 305 words 10.9 s into a read and then lost them to its close; which step
waited was not identified, and the same close took 0.1-0.4 s on TickPick, wikidocs and
Yelp). One extension is left on purpose: a focused read of a CSV or XLSX download gives its
scan a fresh `budget_s` after the download (`table_read.py`); cutting it could fail reads
that succeed today.

**Certain refusals.** A main document answered with 401, 403 or 429 whose headers
(`cf-mitigated: challenge`, `x-datadome`) or markup (the vendors' hosts and ids that
`detect.py` reads) say it is a refusal is captured at once, without settling. When the
detector's verdict on that capture names the refusal (a Cloudflare challenge, DataDome,
PerimeterX, Akamai, a rate limit, a 401 login wall) it is the answer; anything else (a bare
403, a human-verification prompt, a 403 page with an article) is read the ordinary way.
Nothing is rendered twice in the same reader. The automatic-interstitial wait of Settle
remains for other statuses. No stored read showed the ordinary reader clearing a
`cf-mitigated` challenge by waiting (FlightAware and TickPick did not in 15 s, and the eval's
protected cases are "Just a moment" pages that do not clear); the recovery browser, which
does not announce automation, cleared both. Batch reads, which use the recovery browser only
when asked, therefore no longer wait 15 s on such a challenge.

**Still loading.** A navigation still unfinished 2.5 s before the deadline (a fifth of a
short limit) is given up and the page captured as it stands, bounded to 0.3 s before the
deadline. With readable main text (an `ok` extraction of 50 units or more) it is the reply,
with the warning `incomplete: still loading when the time ran out` and the line "The page
was still loading when its time ran out: ... allow more time with timeout_s (CLI
--timeout)". Like every `incomplete:` read it is not cached and not compared by HTTP first.
Without text the read is a timeout whose evidence says "the site sent no response" (no
main response yet) or "the page never finished loading and showed no text". Settling also
stops at the same reserve before the deadline (it stopped 0.5 s before). A plain-HTTP rescue
that passed still answers instead of such a read, as it did when the read timed out. The
host is paced as after a timeout.

**Two-minute memory.** A read that ran out of time after it reached the site, or a
connection the site reset, is kept per address for two minutes, in memory, per daemon
(`RecentFailures`, at most 512 addresses). A read of that address within two minutes
answers at once with that result and its age, "(remembered, 40 s old; fresh=true or a
longer timeout asks the site again)", unless the caller passes `fresh` or a `timeout_s`
above the one the failed read had. Any other result of the address clears it. `batch-scrape`
and `evidence` read through the same engine, so they share it; a page cut by a batch's own
deadline is not remembered (it may not have had its turn). The cache keeps blocks and gone
pages for their own times, and the remembered checks of both readers keep theirs.

**Wording.** A timeout's next step names what was seen and what is worth trying: "The site
sent no response in time; use another source." / "The page was still loading and showed no
text; use another source, or allow more time with timeout_s (CLI --timeout), up to 120 s." /
"The page did not finish in time; ..." and, when the result is remembered, "An immediate
retry answers from memory for two minutes; fresh=true asks again." A reset says the site
reset the connection on each try.

**Measured after** (2026-11-26, this design in its own hearth home, `--no-fallback`; the wall
time includes the CLI, about 0.7 s with a running daemon and 2.4-4.7 s when the command had to
start the daemon, as it did for the first three):

| Read | Took | Where | Reply |
|---|---:|---|---|
| FlightAware history | 30.0 s (34.8 s wall, daemon started) | refusal at 3.4 s (Chrome's start 1.6 s, navigation 1.6 s); recovery read 305 words by 10.9 s, then its close ran to the deadline | `ERROR (timeout)`, before the close was bounded; not read again (three asks of a refusing host) |
| TickPick | 15.2 s (18.4 s wall, daemon started) | refusal at 2.4 s; recovery 12.3 s (thin, 11 words), close 0.16 s; copies 0.4 s | `BLOCKED (cloudflare_challenge)` |
| USNO API | 26.4 s (28.8 s wall, daemon started) | navigation 25.5 s until the reset | `BLOCKED (connection_reset)` |
| USNO again at once | 0.75 s wall | from memory | the same, "remembered, 1 s old" |
| USNO with `--fresh` | 28.3 s wall | asked again; still in Chrome's second handshake at the reserve | `ERROR (timeout)`, "the site sent no response" |
| Yelp | 4.7 s (5.5 s wall) | refusal at 0.25 s; recovery 4.4 s; copies 0.1 s | `BLOCKED (datadome)` |
| Zocdoc | 10.9 s (11.8 s wall) | refusal at 0.25 s; recovery 3.8 s; copy 6.8 s | archived copy |
| wikidocs.net, a recovery gain of the November 20 study | 8.8 s (9.6 s wall) | refusal at 1.3 s; recovery 7.5 s | `ok`, 1,149 words, `browser_recovery` |
| FlightAware `/live/flight/UAL1` | 3.3 s (4.0 s wall) | no check this time | `ok`, 534 words |

The USNO read cannot meet an 8 s target on its first read: the server answers each of
Chrome's two handshakes with a reset after 12 s. A local page whose document takes 40 s to
finish came back after 29.2 s with its first 140 words and the still-loading warning, and with
`--timeout 60` after 41.7 s whole (250 words).

Ten ordinary pages read the same way and no slower: main at 9dca03b and this design in two
hearth homes with running daemons, `--fresh --no-fallback`, one read each, alternating which
went first, wall seconds:

| Page | Kind | Main | This design | Reply on both |
|---|---|---:|---:|---|
| martinfowler.com microservices | article | 3.80 | 2.27 | `ok` browser, 6,111 words |
| paulgraham.com startupideas | article | 4.32 | 4.60 | `ok` browser, 7,212 words |
| docs.python.org asyncio-task | docs | 2.09 | 1.85 | `ok` browser, 5,141 words |
| postgresql.org transaction isolation | docs | 2.92 | 2.40 | `ok` browser, 3,719 words |
| raft.github.io raft.pdf | PDF | 5.38 | 5.17 | `ok` direct, 14,507 words |
| githubnext.com copilot-workspace | rendered app | 6.60 | 5.80 | `ok` browser, 1,369 words |
| api.github.com cpython | JSON record | 1.20 | 1.06 | `ok` direct, 291 words |
| scrapeme.live Bulbasaur | product | 4.98 | 5.18 | `ok` browser, 186 words |
| bbc.com AlphaGo | news | 3.66 | 3.14 | `ok` browser, 958 words |
| en.wikipedia.org HTTP status codes | table | 8.28 | 1.95 | `ok` browser, 5,893 words |

The two slower reads are 6% and 4% slower, single reads on a shared machine.

**Round 2** (2026-11-26, main at 8c206b8 in its own hearth home, `--no-fallback`, the same
phase timing).

*Cards that fill only in view: not built, and why.* Best Buy's search page shows 16-18
product cards; four or five hold data and the rest are skeletons (a `#` link, no title).
The ordinary scroll pass reached the page's bottom in about 0.5 s and ended with the
skeletons. A slow pass that held each viewport for up to 4 s, until the cards in it filled,
filled 1 more card over 21 s on "Apple iPhone 17" (2 of 16 to 3) and 2 more over 17 s on
"Instant Pot Duo 6 quart" (3 of 11 to 5). The page's own requests say why: each card asks
`POST /gateway/graphql` as it enters view, and the site ended 170 of 170 such requests on the
first page and 84 of 85 on the second with `ERR_HTTP2_PROTOCOL_ERROR`, while the page's other
requests to the same host answered 200 (22 of them on the second page). Scrolling already
starts the cards' requests; the site refuses them to this reader. A longer scroll pass would
add seconds and no cards, so none was built, and nothing that gets past the refusal may be.

*A check the recovery browser waited out.* After the ordinary reader's refusal, the recovery
browser waited the full 15 s for a "Just a moment" check that never cleared; the checks seen
clearing did so 1.8-2.0 s (FlightAware twice, wikidocs) and 6.3-7.1 s (TickPick twice) into
its settling. It now waits 8 s at most (`reader.RECOVERY_CHECK_S`, or less when
`settle.challenge_max_s` is lower). And when a copy can follow (a copy route is on, the page is
blocked, its address may be disclosed), the attempt leaves `min_time_s` and 0.5 s for it,
or is not started:

| Read | Before | After |
|---|---|---|
| Broadway Direct, Hamilton | 25.4 s (27.8 s wall): refusal at 4.7 s (navigation 3.9 s); recovery 20.6 s, of it 15.1 s waiting for a check that never cleared; copy not tried; `BLOCKED` | 17.7 s (19.9 s wall, daemon started): refusal at 4.8 s; this time the check cleared 4.9 s into settling; `ok` via the recovery browser, 61 words |
| congress.gov, S. 1 | 20.1 s (21.1 s wall): refusal at 1.8 s; recovery 18.1 s, of it 15.1 s waiting; copies 0.3 s; `BLOCKED` | 16.8 s (17.6 s wall): refusal at 1.3 s; recovery 11.2 s, of it 8.05 s waiting; copies 4.3 s, none found; `BLOCKED` |

The ordinary reader's part of a certain refusal stays within the 8 s target (1.3-4.8 s here).
What follows it is the recovery browser, which reads such a page when its check clears
(FlightAware, wikidocs and Broadway Direct on these days), now at most its start, its
navigation and 8 s of waiting, and then a copy when one can be looked for.

*A bare 401* (Block detection). Ticketmaster answered an event's short address with a 401
page that asked the visitor to wait while it was verified, with no form and no
authentication scheme. Before: `LOGIN_WALL (login_required)`, "Content needs an account", in
0.5 s. After: `BLOCKED (http_401)`, "a refusal from the site's edge, not an account page",
with the next step naming the page's full address, in 4.5 s: a bare 401 is not taken as
certain at the first capture, so the page settles (2.5 s) in case a script draws a sign-in
form, and as a refusal it is now offered to the copy routes (1.5 s, no capture).

*A name that does not resolve.* `www.lni.wa.gov` resolved and read on the day of this
measurement (3.7 s), so the failure was not reproduced; the next step is tested on fakes.

Ten ordinary pages, main at 8c206b8 and this round, same method, wall seconds (all ten gave
the same reply on both, as in the table above):

| Page | Main | This round |
|---|---:|---:|
| martinfowler.com microservices | 4.27 | 2.58 |
| paulgraham.com startupideas | 4.22 | 4.42 |
| docs.python.org asyncio-task | 2.16, then 1.90 | 2.50, then 2.50 |
| postgresql.org transaction isolation | 2.04 | 2.23 |
| raft.github.io raft.pdf | 1.97 | 1.76 |
| githubnext.com copilot-workspace | 3.16 | 3.15 |
| api.github.com cpython | 1.12 | 0.94 |
| scrapeme.live Bulbasaur | 2.85 | 2.67 |
| bbc.com AlphaGo | 3.35 | 2.76 |
| en.wikipedia.org HTTP status codes | 1.83, then 2.94 | 2.99, then 1.84 |

docs.python.org was slower on this round both times (by 0.34 and 0.60 s). The only new code a
200 page meets is one status comparison in block detection; the difference was not
explained further.

**Round 3** (2026-11-26, main at 00c55f6 in its own hearth home, `--no-fallback`). The
installed build's log after round 1: 302 reads, 35 not `ok`, 410 of 1,975 s spent on reads
that failed. What was left: a Cloudflare-challenged page cost the whole budget on a machine
with the owner's browser (10 reads, median 26.7 s), two refused addresses of one host in one
batch each paid their own wait (58.0 and 38.0 s), and no line said which step took the time.

*Steps* (`read_steps.py`). Each read keeps the seconds of the steps it ran: plain HTTP (the
HTTP-first, API-data or public-HTML attempt), render (Chrome without its settling),
settling, recovery (the recovery browser), owner's browser, copy (the open and archived copy
routes) and paid fallback, and the read's wait for the host's turn (pacing, which falls inside
the others). A step that did nothing is not listed, and a render inside the copy routes counts
as the copy's time. They travel in `meta.read_steps` (a JSON object, added after the cache
write so a cached reply never carries an old read's steps), reach the daemon's log line as a
new key, `steps` (`page_steps` for a batch, one object per page), and a reply that did not end
`ok` and took 10 s or more states them in one line under the evidence. An `ok` read keeps them
in its JSON and the log only. The Broadway Direct page in this home (no owner's browser):
"Time: render 4.5 s, recovery 11.5 s, copy 4.0 s (of which waiting for the host's turn
10.6 s)", and its log line `"steps": {"render": 4.5, "recovery": 11.5, "copy": 4.0,
"pacing": 10.6}`.

*The owner's browser does not wait out a check.* After a public refusal the read through the
owner's browser was given all the time left (`connected_browser/after_check.py`), and a check
its tab showed was watched until that time ended, since nothing presses a check. The daemon
now gives up on a check 8 s after it reviewed the tab's capture (`checks.CHECK_CLEARS_S`, the
recovery browser's bound since round 2): it cancels the read, waits for the tab to close and
replies with the check, as before ("The user's own Chrome met a check"). A page that is not a
check, or a check that clears into a page within the 8 s, keeps the read's full time. The caps,
protected sites, identity withholding, when the route is used and its hourly count do not
change. Shown on a fake extension that holds a check page open (`test_connected_check_wait.py`,
the bound shortened to 0.3 s): the cancel came 0.3 s after the review and the reply was the
check; a page that was not a check got no cancel; a check that cleared was read. Not run live
here, since this machine's reader has no owner's browser: on the installed build the Broadway
Direct page should take its public refusal (about 5 s), the owner's tab (opening, its settling
of at most 4.5 s, then 8 s) and what time is left.

*One host's refusal ends its siblings* (`engine/sibling_refusals.py`). Within one batch or one
`evidence` call, once a read of a host ends in a certain refusal by a check (Certain refusals,
less the rate limits, which the host pause scopes itself), or both readers met its check, the
host's other addresses stop at their next step (before the render, the owner's browser and its
queue in a batch, the recovery browser and the copy routes) and answer with that refusal and
its age; a read not yet started answers at once. The status line says "(the same host refused
another address 3 s ago; fresh=true asks this address)" and the evidence names the address.
Another host is never affected; a bare 401 is not a host's refusal (a short address refused
while the full one reads), and `fresh` still asks. A batch of the two Broadway Direct
addresses and a docs page: 6.6 s in all; the first address answered from the second's refusal
3 s later and the docs page read its 5,141 words as on main. (The tester's 58 s was on a machine
with the owner's browser, where the second address queued behind the first's tab.)

*Slow reads that succeed: measured, nothing changed.* The ten pages that took over 15 s in
earlier live eval runs, read once with steps (seconds inside the daemon):

| Page | Took | Navigation | Settling | Scroll pass | Snapshot and extraction | Words |
|---|---:|---:|---:|---:|---:|---:|
| discuss.python.org PEP 703 | 10.4 | 1.1 | 0.5 | 8.1 | 0.6 | 7,630 |
| techcrunch.com, Kubernetes at four | 7.3 | 1.4 | 1.5 | 4.0 | 0.2 | 1,110 |
| wandb.ai LayerNorm report | 6.6 | 0.3 | 6.0 | 0 | 0.1 | 788 |
| apnews.com, Webb's first photos | 5.5 | 1.2 | 1.6 | 2.0 | 0.5 | 1,646 |
| teamblind.com, design tips | 3.9 | 0.6 | 0.6 | 1.8 | 0.1 | 1,014 |
| go.dev language spec | 3.7 | 0.5 | 0.6 | 0.4 | 0.7 | 35,883 |
| wikipedia RDBMS comparison | 3.4 | 0.2 | 0.3 | 0.5 | 2.3 | 9,819 |
| notion.com help guides | 2.6 | 0.5 | 0.4 | 1.5 | 0.1 | 151 |
| wikipedia countries by population | 2.5 | 0.2 | 0.2 | 1.0 | 0.9 | 2,344 |
| katex.org supported functions | 2.4 | 0.6 | 0.1 | 0.4 | 1.2 | 3,751 |

None took 15 s on this build, and no wait dominates that could end sooner without losing
text: Discourse's virtualized-thread scroll pass gathers the thread's posts (Settle), the
W&B report's settling is the spinner rule waiting for the report to draw, and TechCrunch's
scroll pass reaches its 4 s cap because scrolling loads the next stories. The ten slow `ok`
reads in the installed log after round 1 name only their hosts; from now on their log lines
carry their steps.

Ten ordinary pages, main at 00c55f6 and this round, same method, wall seconds (the same reply
on both for all ten):

| Page | Main | This round |
|---|---:|---:|
| martinfowler.com microservices | 3.02 | 2.64 |
| paulgraham.com startupideas | 4.23 | 4.46 |
| docs.python.org asyncio-task | 1.95 | 2.06 |
| postgresql.org transaction isolation | 2.08 | 2.29 |
| raft.github.io raft.pdf | 2.26 | 2.43 |
| githubnext.com copilot-workspace | 3.47 | 3.64 |
| api.github.com cpython | 1.07 | 0.87 |
| scrapeme.live Bulbasaur | 2.55 | 2.65 |
| bbc.com AlphaGo | 3.36 | 2.73 |
| en.wikipedia.org HTTP status codes | 1.79 | 1.95 |

### Optional HTTP reading

For ordinary single-page HTML reads, `--browser-http`, MCP `browser_http=true`, or
`[browser_http] public_html = true` tries an identified HTTP GET before opening Chrome.
Site adapters and file readers retain priority. The request uses the guarded direct
client, advertises HTML, and accepts HTTP/2 where the server negotiates it.
A self-contained page can return Markdown with tier `direct` and
`meta.html_source="http"`. A refusal ends the origin read. An eligible public block can still be answered
from an open paper or a dated archive under the copy policy in section 5. This also applies
to a cached refusal. During a copy lookup or read, requests back to the original or
refusing host are denied, including redirects and browser subresources. Login,
consent and rate limits keep their original result.
For complex HTML, Chrome can
render the already received document, apply its original security headers and load
its resources through normal admission. This has tier
`browser` and `meta.html_source="http_rendered"`. Responses requiring a session,
a different representation or a fresh navigation use the ordinary Chrome path.
Full-page, visual and signed-in reads go directly to their existing readers. The
setting defaults to off.

The optional `browser-http` extra supplies curl_cffi for a bot-blocked typed-document URL
(PDF, Office, or text). `[browser_http] enabled = true`, CLI `--browser-http`, or MCP
`browser_http=true` enables one bounded attempt between the ordinary direct request and
Chrome. It uses the existing redirect loop and file parsers. The native transport is for typed files. It does not retry a plain refusal,
login failure, rate limit, or a host whose policy forbids second attempts. The default
is off: local transport and product tests establish functionality, not live-site gains.

Each native request goes through the authenticated, policy-enforcing loopback bridge,
with environment proxy bypass disabled, certificate verification, host pacing and
fresh sessions. Redirect destinations are admitted again and cross-origin credentials
are removed. Decoded bodies and headers are bounded; cancellation closes the native
transfer. Results retain `browser_http` provenance in the cache and cannot be reused
when that tier or the host's retry permission is disabled. See
[BROWSER_HTTP.md](BROWSER_HTTP.md) for installation and limits.

### Compressed bodies

hearth's plain requests (the direct reader, HTTP first, the table download) ask for
`Accept-Encoding: identity`. A server that compresses anyway gets its gzip or deflate body
decoded (`engine/inflate.py`): at most 64 KiB of output at a time, so the reader's own cap
(5 MiB of text, 50 MiB of PDF, 96 MiB for a table download, a caller's `max_bytes`) refuses
a body that would pass it with the usual size reply (`size_limit`) before more is inflated,
and the bytes on the wire may not pass the largest of those caps either. Deflate is read
with or without its zlib wrapper, gzip with several members, as HTTPX reads them; a stream
that stops before its end is refused. Any other encoding is refused as before ("Encoded
HTTP responses are refused"): zstandard is a dependency, but its streaming decoder returns
all of an input chunk's output at once, so it has no such bound, and brotli has no decoder.
A decoded body's stored headers drop `Content-Encoding` and `Content-Length`; a compressed
HTML response is never handed to Chrome to render, as before.

Measured 2026-11-30 against a local server that always answers gzip, one `hearth scrape
--no-fallback` each in a new home (daemon time):

| Address | Before | Now |
|---|---|---|
| HTML page | Chrome, 1.11 s, 962 words; the background HTTP-first comparison was refused, so the host's streak went to 0 and it could never be read over plain HTTP | Chrome, 1.21 s (the host is not yet trusted); the comparison agreed, streak 1 |
| JSON endpoint | `ERROR (refused)` "Encoded HTTP responses are refused", 1.87 s | json via direct, 123 words, 1.55 s (0.47 s deflate) |
| CSV file | `ERROR (table_encoding)` "Use an unencoded CSV or XLSX download", 0.45 s | text via direct, 61 words, 0.55 s (0.65 s deflate) |

A unit fixture of 256 MiB of zeros gzipped to about 250 KB is refused with `size_limit` at
a peak of 5.9 MB traced memory; decoding each wire chunk whole took 148.7 MB.

### HTTP first

`[http_first] enabled = true` (the default) reads a page over plain HTTP, without Chrome,
when its host has earned it, and in the browser otherwise. `engine/http_first/`. It shipped
switched off and was made the default on 2026-11-18 by a maintainer decision, after the
replay on stored reads below; `enabled = false` renders every page in Chrome.

**Why.** Measured 2026-11-18 (a separate measurement, not part of this repository's eval): a
browser read takes 1 to 6 s, a plain response 0.37 s at the
median and extraction 17-67 ms. Of 3,000 pages the browser read correctly, one plain request
each held all of the page for 83.1%, part of it for 5.8%; 5.1% were shells, 4.4% refused
and 1.1% did not answer. No check on the response alone separates these: "300 words and
three paragraphs or more" accepted 92% of answered pages, and 7.5% of those were partial or
shells. A host's record does: where a host's first page held everything, its second did on
762 of 815 (93.5%), and 61% of browser reads fall on hosts seen three times or more. The
public-HTML opt-in above serves a response unrendered only when the page has no script and
no stylesheet (nearly every page is still rendered) and lets an HTTP 403 end the read;
neither suits this.

**Which reads.** An ordinary single HTML read: not a file URL, not an adapter URL (nor the
page read after an adapter's endpoint failed), not a copy, not a glance, crawl or eval read,
none of the options that need rendering (the public-HTML path's `render_required`: full
mode, screenshots, `wait_for`, images, a PDF page, a fragment), a host whose policy permits
second attempts, no pass for the site (its cookies belong to the browser) and not a
connected-browser login-fallback origin. `browser_http` must be omitted: `false` forces
Chrome (also for a cached plain read), `true` selects the public-HTML path above, and so
does `[browser_http] public_html`; the two never both ask.

**A host that refuses plain requests** (`engine/http_first/refusals.py`; 2026-11-26). A
401, 403 or 406, or a challenge, answering the plain request for a page is remembered for
the host for the adaptive scheduler's quiet period (ten minutes, `throttle.QUIET_S`); its
next pages skip the plain attempt and the background comparison and go to the browser at
once. A rate limit is not remembered: the same request may be answered after it. Kept in
memory, per daemon, like the scheduler's own state.

**Untrusted host.** The page is read in the browser exactly as without the setting, and
that is the reply. After it, without delaying it, a background comparison asks the same URL
over plain HTTP, extracts it without a browser and compares the two readings. A comparison
needs an `ok`, non-thin browser reading of the page itself (tier `browser`, no copy, final
URL on the same host). An agreement of 0.95 or more adds one to the host's run; anything
less, or a plain response that fails the checks below, resets it. `agreements` (default 3)
in a row make the host trusted.

**Trusted host.** The page is asked over plain HTTP first, through `DirectClient` in its
public-HTML mode, so admission, pacing, the private-network guard, redirect admission and a
size cap apply, with hearth's own `hearth/<version>` user agent, an HTML `Accept` header
and no cookies kept. The cap is 4 MiB (`http_first/client.py`): 10 of the 78 eval responses
were over the static reader's 512 KiB, up to 2 MiB. Time: `timeout_s` (default 5) or half
the time left. The response must be HTTP 200 HTML with a body, no rate-limit header, no
`cf-mitigated: challenge`, no `Refresh` header or `<meta http-equiv=refresh>`, no
attachment, and a final URL on the requested host; the extraction must be `ok` (block
detection runs on it) with at least 50 words. An extracted price, rate or table cell that
still shows `NaN`, `undefined` or an unfilled template goes to Chrome in the same read.
A prose mention or code example can stay. This check also applies to a timeout rescue,
an evidence stand-in and previously cached plain readings. So does the template check
(`http_first/shell.py`, 2026-11-30): a shop answered the plain request with its page
template ("Loremi Psumloremip" as the heading, "00,00 €" as the price, other items' copy,
an empty title), and that reading answered an `evidence` call. A reading showing two of
three signs (a lorem-ipsum main heading; a price of only zeros in the eight lines under it;
the page's own name, its title less the site's name or with no title its address's last
segment, sharing no word with the text) goes to Chrome, and resets the host's record by
itself, whatever Chrome then reads, in every read that asked. On the stored captures
(335 browser readings, 21 passing plain responses, 181 article pages) none showed two signs. Evidence races the plain
response against its glance render, so a rate surrounded by enough prose could previously
pass and answer before Chrome filled it in. A single read of an untrusted host ordinarily
waits for Chrome. A refusal, timeout, odd response, thin extraction or unfilled value
goes to the browser as if HTTP had never been tried: plain HTTP is only a shortcut and never ends a read the browser could have done.
When that browser reading is `ok` and comparable, the host loses its trust (the browser
read what HTTP could not); a page the browser cannot read either says nothing about the
host and leaves the record alone.

**Spot checks.** Every `spot_check_every`-th (default 10) HTTP read of a trusted host also
starts a background browser read of that page, compared with what was served. An
agreement under 0.9 makes the host untrusted; it then has to earn `agreements` again. A
check that cannot start (the background limit is reached) stays due for the next read.

**What the caller sees.** Tier `direct` with `meta.html_source = "http_first"`, and in the
header `html via plain HTTP` plus the line "Read over plain HTTP, not rendered in Chrome:
earlier pages on this site read the same both ways. Pass browser_http=false to render it."
No field was added to `Document` or `ScrapeOptions`. `diagnostics.navigation_ms` is the
request and `extraction_ms` the extraction. Such a document is cached like any HTML page;
a cache hit is served only while the setting is on, `browser_http` is omitted and the host
is still trusted.

**The record** is one row per host (`host[:port]`, exact name) in the cache database,
table `http_first_hosts`: the run of agreeing comparisons, trusted or not, reads since the
last spot check, and when it last changed. SQLite gives every process that shares the
hearth home (the daemon, and an engine in an eval or a test) an atomic read-modify-write
per host, the record survives a daemon restart, and `hearth cache clear`, which empties only
the page and search tables, does not reset trust that took several reads to earn. At most
5,000 hosts are kept, the longest unchanged dropped first. An unreadable database never
makes a host trusted; a demotion that cannot be written still distrusts the host for the
rest of the process. `hearth doctor --verbose` has an `HTTP first` line: off, or how many of the
recorded hosts are read over plain HTTP. The daemon log keeps no message text, so the
record is where a host's state is seen.

**Background work** runs at most one task per host and two at a time; a comparison that
finds its host busy or the limit reached is dropped, not queued. It runs in a copy of the
request's context with its own budget and route trace, re-checks admission (and
`retry_on_block`) before it asks, and goes through the same admission and pacing as any
request. A failure is logged and never reaches a reply. The engine cancels and joins it
before closing Chrome, so a stopping daemon ends it cleanly. The section is not part of the
policy fingerprint: it changes how a page is read, not what may be asked, and running
sessions must survive it being switched (AGENTS.md traps).

**Extraction without a browser.** The response is parsed with lxml (libxml2, BSD) into the
same `PageSnapshot` tree the distiller reads, without layout: every rendered node gets one
full-width box (no node is a narrow side column or a short top or bottom bar, so the
geometry rules stay neutral), images and SVG take their size from their attributes,
styles come from the markup (`hidden`, inline `display`, `visibility`, `opacity`,
`position`, a closed `<dialog>`, `<input type=hidden>`), and `<head>`, script and style
text has no box, so block detection does not see it. Content libxml2 leaves in `<head>`
when a page omits `<body>` is moved into the body as an HTML5 parser does. Then the
browser tier's own `from_snapshot` runs: block detection, the distiller and the Markdown
emitter. The alternative, relaxing the static reader (`static_html.py`: its parser, the
landmark region with navigation and footer links removed, its emitter), was measured on the
same 69 responses: agreement with the browser at the median 0.915 against 0.974, at least
0.9 on 39 pages against 50; this path scored higher on 47 pages and lower on none; eval
anti-needles appeared on 55 pages against 9, with needle recall 0.972 against 0.969
(median extraction 30 ms against 60 ms). What only rendering knows is missing: style
sheets (a menu or side column a style sheet hides or places aside stays in), scripts
(content they fetch or draw), frames and measured image sizes. The host record is what
makes that acceptable.

**Agreement** is measured on four-word runs (shingles) of each reading, after link targets
and Markdown syntax are removed, case folded and Han, Kana and Hangul split into single
characters: `recall` is the share of the browser's runs found in the plain reading
(missing content), `precision` the share of the plain reading's runs found in the
browser's (extra furniture), and the agreement the smaller of the two. Two lines are drawn
on it (`controller.EARN` and `KEEP`): a comparison counts toward trust at 0.95 or more, and
a spot check of a trusted host keeps the trust at 0.9 or more. The first is stricter
because a host that only just agrees is a poor guide to its next pages (the replay below).

**Calibration** (2026-11-18; `evals/tools/http_first_calibrate.py`, live, serial). The 92
HTML eval cases were each read in the browser and asked once over plain HTTP with the
client above. 78 browser reads were `ok`. Of those, 9 stayed on the browser at the checks:
4 refusals (HTTP 403), 4 shells (thin) and 1 meta refresh. On the 69 that passed, the
agreement deciles were 0.0, 0.783, 0.867, 0.902, 0.961, 0.974, 0.981, 0.985, 0.998, 1.0
and 1.0. Against the eval's needles and anti-needles:

| Threshold | Agree | Of those, missing a needle | With an anti-needle | Clean pages below |
|---|---|---|---|---|
| 0.8 | 62 | 2 | 4 | 1 |
| 0.85 | 58 | 1 | 3 | 3 |
| 0.9 | 50 | 1 | 2 | 10 |
| 0.95 | 44 | 1 | 1 | 15 |

At 0.8 a blog whose code blocks a script fills in agrees (0.818): the response holds the
code only in a hidden element, so its code fences come out empty. At 0.9 the one agreeing
page that misses a needle is a GitHub repository README (0.973; the latest-commit line is
not in the response), and the two with an anti-needle carry one line each ("Discuss
Online", "Prefer the Guardian on Google"). Below 0.9, besides shells and partial pages
(Discourse 0.313, Stripe's API reference 0.303, a GitHub repository page 0.555), are pages
with text the browser reading does not have (Wikipedia's list of other-language editions
in Japanese, Chinese and Arabic, 0.84-0.90; a USENIX menu of conference links, 0.721; the
other hardware tabs of a mkdocs tab set on vLLM's quickstart, 0.828) and one where the plain
reading keeps more than the browser's: Wikipedia's Fourier transform keeps its MathML as
text, which the browser reading drops, so two needles written against the browser reading
do not match (0.783). Quality on the 69 by category, plain against
browser needle recall: article 0.989/1.0, code 0.899/1.0, docs 0.980/1.0, forum 0.900/1.0,
i18n, long, news, paper and table 1.0/1.0, math 0.945/1.0, spa 0.667/0.733; pages with an
anti-needle: article 3, code 2, docs 1, news 1, spa 2, none on the browser side. Times:
browser reads 3.42 s median (8.44 s p90) on the 78; plain requests 0.28 s (0.90 s),
extraction 70 ms (229 ms p90, 1.03 s for a 1.5 MB page), together 0.43 s (1.11 s).

**Replay on stored reads** (2026-11-18, a separate measurement, not part of this
repository's eval). 1,790 pages on 400 hosts that the browser had read a day or two earlier,
three to six pages a host, were each asked once through this path (the same client, checks,
extraction and agreement measure), and the trust rule was replayed over each host's pages
in a fixed order. 86.8% of the responses passed the checks (5.1% thin, 3.9% HTTP 403), and
64.0% of those agreed with the stored browser reading at 0.9 or more; a page that changed
in between counts against the plain read. A host's first pages predict its later ones only
when they agree closely: where the first two both scored 0.95 or more, 92.7% of the later
pages scored 0.9 or more; where the lower of the two was between 0.9 and 0.95, 75.3% did;
between 0.8 and 0.9, 52.7%. What the rule would have served, of the 994 reads that came
after a host's first two pages:

| Agreements in a row, at | Served over HTTP | Of those, missing content (recall under 0.9) | Recall under 0.7 | Extra text (precision under 0.9) |
|---|---|---|---|---|
| 2, at 0.9 | 473 | 6.8% | 1.3% | 9.1% |
| 2, at 0.95 | 368 | 4.1% | 1.1% | 7.1% |
| 3, at 0.9 | 232 | 6.0% | 0.9% | 8.6% |
| 3, at 0.95 (the defaults) | 177 | 2.3% | none | 5.1% |

The defaults were set from this table: three agreements at 0.95 serve fewer reads in a
host's first six pages and cut the reads that miss content to a third. A served read took
0.70 s at the median (1.54 s p90). With at most six pages a host, the table says how
quickly trust is earned, not what share of reads a long-running install serves.

**With the setting on** (2026-11-18, same tool, `trust`, a fresh record; run with two
agreements at 0.9, before the defaults were tightened to three at 0.95): the 78 cases the
browser read `ok` were each read three times in a row, fresh and serially, waiting for the
background work after each read. 62 of the 234 reads, on 46 cases, were served over plain
HTTP: 0.30 s at the median (0.98 s p90, 4.22 s at most) against 3.22 s (9.11 s p90) for the
reads that went to the browser. Of 150 background comparisons 80 agreed and 49 differed; 10
met HTTP 403, 7 were thin, 3 a meta refresh and 1 timed out. A host that refused once in
three (netflixtechblog.com) or was thin once (pmc.ncbi.nlm.nih.gov) restarted its run and
was not trusted. One spot check ran (en.wikipedia.org) and agreed. Against the browser
reading of the same page (in this run, or for the 8 pages whose host was already trusted,
the calibration run's), 4 of the 46 served pages differ on the eval's needles: one extra
line on Cloudflare's blog and on the Guardian, a GitHub README without its latest-commit
line, and Wikipedia's Fourier transform (0.783, as above), served because en.wikipedia.org
was trusted through other pages. That is the risk this design takes: a host's record covers
its next pages at the 93.5% measured above, not every page, and a page unlike the ones that
earned the trust is caught only by a spot check.

**Rescue.** `[http_rescue] after_s` (default 8; 0 turns it off) answers a page Chrome cannot finish
in time with its plain reading. `engine/http_first/rescue.py`. Why, measured 2026-11-18 (a
separate measurement, not part of this repository's eval): in one day's daemon log, 26 of 321
reads timed out in the browser; they took 44 s each on average and returned nothing, 28.5% of
all read time. 300 pages (one per host) whose browser read had timed out were asked once
through this path's plain request, checks and extraction: 174 (58%) passed the checks, 169 of
them with 200 words or more, in 0.85 s at the median; 20% did not answer and 7% refused. The
same test on pages the browser found blocked read 7%, so only timeouts are rescued. Successful
browser reads were slow that day (6.5 s at the median, 15% after 20 s), so Chrome keeps its
full time: there is no early cut-off.

- **When.** The reads HTTP first applies to (Which reads, above), on a host that is not
  trusted. A trusted host's page reaches the browser only after its plain read failed, so it
  has nothing to rescue with. When the browser read has not finished `after_s` after
  it began (or 40% of the read's own time, whichever is sooner: `rescue.start_after`, so a
  read with a 6 s limit asks at 2.4 s and still ends with a page), the page is asked once
  over plain HTTP beside it: the same client, admission,
  pacing, checks and extraction, with the time left less 0.5 s (`rescue.MARGIN_S`), at most
  `timeout_s`, instead of half of it, since the browser is already running. A browser read
  that finishes sooner adds nothing; its comparison follows the reply as before.
- **The browser finishes.** Its reading is the reply, as before. The rescue's result is that
  read's comparison (`EARN`, `store.compared`); no second plain request is made. A rescue
  still in flight does not delay the reply: it becomes the background comparison, under the
  same limits (one per host, two at a time; dropped and cancelled when there is no room).
- **The browser times out.** If the plain reading passed the checks, it is the reply instead
  of the timeout error; without one the error is unchanged. A block, a refusal, an HTTP error,
  a network error or a 404 is returned as before and the plain reading is not used.
- **How a timeout surfaces, and time.** The request's own deadline (`RequestBudget`) cancels
  the read; on a local page whose script never yields, both with the script inline and from a
  timer, it cancelled `page.goto` at the 4 s limit. Where Playwright's own limit ends first
  (opening a page waits up to 15 s) the read raises instead; that is rescued too
  (`rescue.timed_out`: a TimeoutError, or an error the error document calls `timeout`;
  today an exception without a message is also called `timeout`). A deadline cannot be rescued
  after it fires, so the browser read runs in its own task, and when a passing plain reading
  is in hand it is given up 0.5 s before the request's deadline, an explicit `timeout_s`
  included. It is cancelled, and its page closes in the background (`_finish_cleanup`, as for
  any cancelled read); the engine's `close()` joins it, and the plain request, before Chrome
  closes. Cancelling the caller's request cancels both and waits for the page to close.
- **What the caller sees.** Tier `direct`, `meta.html_source = "http_rescue"`, the warning
  `browser_timeout`, `html via plain HTTP` in the header and the line "Chrome did not finish
  this page in time. This is its HTML read over plain HTTP, not rendered: content that scripts
  draw may be missing. Call again with fresh=true to try Chrome again." The page is cached like
  any page, so reading on with `offset` does not wait again; it is reused while HTTP first and
  the rescue are on and `browser_http` is omitted, and `fresh=true` tries Chrome again. A
  rescue does not change the host's record: running out of time says nothing about how its
  pages read.
- **Limits.** The browser's main-document request holds one of the host's request slots for
  the whole read and single-scrape pacing spaces starts 1 s apart plus up to 0.5 s of jitter,
  so the rescue waits for both. A host rule of one request at a time leaves the rescue
  waiting for the browser, and a short explicit limit can leave it no time: at `timeout_s=3`
  with `after_s = 1`, paulgraham.com's main document was admitted at 0.76 s and the
  rescue, asked at 1.01 s, at 2.17 s, and it timed out at 2.50 s.
- **Measured** (2026-11-18). On the local page whose script never yields: replies at 2.50 s
  with a 3 s limit (rescue after 1 s), 3.50 s with 4 s (after 0.5 s), and 29.51 s with the
  defaults (no limit given, rescue after 8 s), against a timeout error at 4.03-4.04 s with a
  4 s limit today; the given-up page closed 0.03-0.04 s after the reply. Live, through the
  daemon in a separate hearth home, six eval pages read fresh and in series (`total_ms`; the
  CLI's wall time adds 0.9-1.1 s):

  | Page | Today, 4 s limit | Rescue after 2 s, 4 s limit | Ordinary read |
  |---|---|---|---|
  | paulgraham.com, startupideas | timeout, 4,016 ms | ok, rescue, 7,212 words, 3,501 ms | 7,212 words, 4,371 ms |
  | theguardian.com, AlphaGo | ok, browser, 587 words, 2,559 ms | ok, rescue, 647 words, 3,501 ms | 1,451 words, 5,115 ms |
  | martinfowler.com, microservices | ok, browser, 6,111 words | ok, browser, 6,111 words | 6,111 words |
  | allthingsdistributed.com, Dynamo | ok, plain (trusted) | ok, browser, 15,149 words | 15,157 words (plain) |
  | docs.python.org, asyncio-task | ok, plain (trusted) | ok, browser, 5,141 words | 5,141 words (plain) |
  | kubernetes.io, disruptions | ok, plain (trusted) | ok, browser, 2,075 words | 2,114 words (plain) |

  The last three hosts earned trust from the comparisons of these runs. The rescued
  paulgraham.com reading agreed with a browser reading at 0.999; the Guardian's held all nine
  of the eval's needles (and one anti-needle) but only 0.389 of the browser reading's
  four-word runs, which had 1,451 words that time. With a 3 s limit and the rescue after 1 s,
  the Guardian was rescued (2,501 ms) and paulgraham.com was not (the pacing above).

### Browser recovery

After a detected bot challenge, the recovery tier retries the original URL once in a
separate owned Chrome process with automation markers disabled; the ordinary first read
is unchanged. CLI and MCP scrapes use this same engine path. The maintainer made it the
default after the November 20 comparison met its rule on both halves
([study](evals/browser-recovery-2026-11-20.md)). `--no-browser-recovery`, MCP
`browser_recovery=false` and `[browser_recovery] enabled = false` turn it off. A thin
result or a page-number index retains the original wall.
If the retry itself raises an error, including an unavailable egress route, the public
reader's verdict stands with a `browser_recovery_failed` warning. That read ends recovery
there. The retry still enforces admission and egress checks on every request.
A stable HTTP 403 interstitial still showing after 31 active seconds ends an optional retry
on the default request budget. A rate limit stops escalation. Successful content retains its recovery
provenance in the cache and remains subject to current policy on reuse.

The attempt runs inside the read's own deadline (Failing fast, One budget): it gets the
time left, at most `timeout_s`, less 2 s for closing its Chrome (12 s with a kept profile)
and less the time an open or archived copy needs when one can follow, and is not started
with under 10 s for itself. It waits at most 8 s for a check to clear on its own
(`reader.RECOVERY_CHECK_S`; Failing fast, Round 2). Until 2026-11-26 an omitted timeout let it
extend the read to 120 active seconds. A close that outlasts its reserve goes on in the
background and the reading is returned (`browser_recovery/teardown.py`). Whole-process
concurrency is capped at two and also consumes the ordinary browser capacity. Crawls,
deep-search glances and `evidence` page reads do not invoke it; batch and eval jobs use it
only when a request selects it (`BrowserRecovery.enabled`). The pages a search reads for
`scrape_top` are ordinary scrapes and get the retry.
See [BROWSER_RECOVERY.md](BROWSER_RECOVERY.md) for the guards, configuration and measured
limitations. Open and archived copies follow this tier, then optional paid fallback.

`browser_recovery.profile = "persistent"` retains only the dedicated browser's cookie
store after successful reads. Per-host/route/browser identities and file locks prevent
cross-route reuse and concurrent writers. Workers and caches are removed before launch
and after shutdown; expiry, count and size bounds limit retained state. Fresh is the
default. `hearth recovery reset` removes idle kept profiles; active readers are skipped.

### Explicit connected browser

`hearth browser access on` stages the any-site manifest and changes only the existing
`connected_any_site.enabled` setting. Chrome requires the person to load the unpacked
extension in the intended profile. `hearth browser access off` disables this mode,
removes the native bridge and closes the connection. This setting remains outside the
policy fingerprint, so setup leaves older agent clients compatible.

CLI `scrape --browser connected` and MCP `browser="connected"` choose an experimental
HTML reader outside the public fetch ladder. With `[connected_any_site] enabled = true`,
`hearth browser install` stages required HTTP(S) host permissions. The daemon advertises the
mode on its native session and the worker confirms broad Chrome host access. Both must agree
before a read can use that access. Per-site journals survive mode changes. A domain/label
registry, operator exceptions, machine policy and any literal path limits govern each
document navigation and capture. A public login wall or subscription preview can trigger one
read of the requested page before public recovery. So can a visitor check a person can pass
and a plain HTTP 403, with the read held to the origin; a rate limit never does. In
any-site mode a bare HTTP 503 and a vendor's check served with status 429 count too: a
response that asks to wait carries rate headers and is classified as a rate limit first.
An HTTP/2 stream the site ended and a page returned as a loading shell are sent the same way (the
router offers a network failure of the ladder to the same hook before raising it). The signed-in result stays out of the
cache. A single SQLite transaction reserves each automatic attempt under the origin and
total rolling-hour limits. Chrome startup and keepalive follow from the any-site opt-in.

In any-site mode, batch calls from the CLI or from an MCP caller allowed to use the
profile offer each public result to the same eligibility check before using a copy.
The named pages of an evidence call take the same route. Qualifying pages queue for
one profile read each while other public reads continue. Ten attempts
per call allow an eight-page comparison to fit within the default hourly total of 60.
The 120-second batch deadline includes the queue, and the existing policy and rolling
hour limits apply. A qualified page skipped at a limit keeps its public result with
the reason and the suggestion to read the address alone. The stream emits one final
row per address. Batch logs count rows answered through the profile in `connected_reads`.
Named evidence reads retain their two-attempt limit. Search results, discovered
evidence, crawl, map and library sync use the public profile. When both readers meet
a check, the daemon remembers the exact origin for 10 minutes, capped at 256 origins.
A subsequent read can return the block or an already cached copy for that URL without
asking the site or opening Chrome. Fresh reads, explicit connected reads and newly saved
unlock passes can try again. A successful live read clears the record.

In the default per-site mode, MCP requires `connected_browser.allow_mcp`
(default false). The person installs an extension, grants exact origins and connects
one profile. On macOS and Linux, `hearth browser install` reuses its recorded browser
or discovers a single standard Chrome data directory. With several candidates it asks
the operator to choose one. The popup requests permissions directly in the click. One click can request one site
or every remaining configured site. The worker journals the exact origins in that request
and reconciles the entire group with Chrome's host
permissions on permission changes, worker startup and popup open. The daemon can suggest
configured sites over native messaging. Only a person can grant one. A profile-local
checkbox or the separate install-wide `[connected_startup] enabled` setting connects on
profile start and extension reload. Both default to false. A one-shot settings request
uses the native launcher bound to the installation home. With an opt-in and no daemon,
one native process waits for the socket or port closure, checking at most 15 seconds
apart. With keepalive off, at most five attempts open the startup session once the socket
exists. By default connections expire after
`connected_session.idle_minutes` (15 by default) without an explicit connected read.
A live profile can resume after daemon or native-port loss with the same deadline. The
daemon stores an install-scoped digest of the resume token and the last explicit activity
time. The extension keeps the token in Chrome session storage during an interruption.
Disconnect and idle expiry revoke it. Each resumed port gets a new IPC session and sends
its current grants. Staging publishes a digest of the extension assets last. A capable
worker reports its embedded digest and Chrome's loaded manifest digest after the daemon
advertises update support. To migrate the original unpacked extension on a Chrome
restart, manifest version 1.1.0 names `background.js`. During installation that worker
calls `skipWaiting()` when the active registration still names a different script.
In the restart fixture, changing only the path left the old registration active.
Bumping the version too registered the new script, but it stayed waiting and the
connected read failed until the new worker took over. Later builds keep the same entry point.
The daemon offers a reload only between reads and reserves
the port through the handoff. A one-use ticket in local storage carries the existing
lease across reload for up to 60 seconds. A saved attempted digest prevents reload
loops. The CLI keeps an unconfirmed reload visible even if Chrome rejects the manifest.
An interrupted read fails and its tab closes. The extension creates
and closes one inactive owned tab, navigates with
that profile's existing session, and sends a bounded DOM snapshot through the shared
extractor. Cookies never leave Chrome; captures/results bypass the page cache.

With `[connected_keepalive] enabled = true`, a profile opted in at startup has no idle
deadline. The daemon advertises support in its existing session reply. Only then does the
worker send its profile preference. The daemon checks both opt-ins on native polls and
again when admitting a keepalive connection. A lost native port can reclaim its slot with
its previous lease. A disconnected worker can discover a later config change through a
Chrome alarm. Failed launches back off from 3 to 6 to 12 minutes. One live keepalive
host retries the Unix connection on a missing or refused listener, including a stale
socket file, with delays from half a second up to five seconds. It stops on port closure
or an admission response. The popup records Disconnect in
profile-local storage so worker suspension and extension reload preserve it. Connect or
Chrome startup releases the pause. A daemon without the keepalive endpoint refuses the
automatic connection. The operator diagnostics use the registered Chrome process lock,
the last extension report and the previous staged version. They never inspect page data.

Each document navigation requires both a current extension grant and host admission.
Deny rules, connected-browser vetoes, pacing and cooldowns apply; route-pinned hosts
are refused. Browser DNS/VPN applies, so corporate/private documents can be explicitly
read. Page dependencies use normal browser access; grants do not constrain every
subresource. A restrictive appended CSP blocks form submission, popups, downloads and
frames. Service-worker interception is bypassed. Form values and editable drafts are
omitted before extraction; static form labels remain. Before anything reads the page, the
account holder's name, e-mail, saved delivery address or ZIP, saved store, card label and
member number are withheld (`connected_browser/identity.py`): widgets found by the markers
in `identity.toml` and each shop's `identity` list in `shops.toml`, and whole short lines
in such a widget's words ("Hello, Jordan", "Deliver to Jordan - Springfield 00000"); prose
is left alone. A delivery promise keeps `[the account's saved delivery location is
withheld]` where its address was. On a shop's product, listing or search page the same step
then withholds the store or place the shop chose for the account, with the words around it
kept ("Only 2 left at [the reader's own store is withheld]"; The reader's own place, under
Product pages). The warnings count the pieces as `connected_browser_identity_omitted:N`. If
that step fails, the read fails with no page. The extension compares rendered
text in successive CDP snapshots 500 ms apart and sends the final sample through the
native host. A heading-only shell or pending data gets a two-second grace. Past it, a data
request still loading keeps the read waiting while it is under three seconds old, so a
long poll cannot hold the read. Text unchanged since a data response counts as settled
only one second after it, because a page can draw the answer from a timer. Layout-only
changes and background media or beacon traffic do not extend it. A 4.5-second cap
covers the three-second text-growth fixture plus a matching sample; a page still loading
data at the two-second mark may settle until six seconds. For diagnosis, the JSON of a
connected read carries `meta.connected_read_trace`: which rule ended the wait, and the
origin, path, method, status and timings of up to 20 tracked content requests, never
their query strings or bodies. The text reply leaves it out. The daemon reviews
the settled snapshot using its ordinary detector. On a recognized visitor check, the
tab watches for a page-initiated main-frame navigation for as long as checks have been seen
to clear, 8 s from the review (`checks.CHECK_CLEARS_S`, the recovery browser's bound); then
the daemon cancels the read and, once the tab has closed, the reply is the check it showed.
Until 2026-11-26 the tab watched until the read's capture deadline, which after a public
refusal was all the time left (Failing fast, Round 3). Any other page keeps its full time.
Each new document is admitted and settled normally. The extension confirms tab closure
before the daemon releases the last reviewed result. Older workers still send their
single capture after closure. The extension selects the unique document with the
admitted main frame's ID. It sends the shared decoder's columns for that document with
a new string table containing only referenced main-document strings. Inline content on
frame-owner elements is excluded before serialization. Child documents, including ones
that acquired their parent's URL, produce `connected_browser_frames_omitted`.
A missing or ambiguous main frame produces `frame_isolation_failed` when the read
command advertises support for that reason, and `capture_failed` with an older
daemon. Top-level MIME and attachment refusals retain `unsupported_document`.
A forced capture and outstanding recognized data also produce warnings; the reply says in
one line that the page was still loading. HTTP 429 or Retry-After stops
document redirects. No click, form fill or arbitrary
CDP command is exposed. The default single-page CLI/MCP scrape can perform one signed-in
read after a qualifying public login wall on a configured `connected_browser.login_fallback_origins`
origin, within the remaining deadline. The public login page must end on the requested origin. Every connected document
navigation must stay on that origin. The same extension grant and MCP opt-in apply. See [CONNECTED_BROWSER.md](CONNECTED_BROWSER.md) for limits
and the CLI/MCP acceptance tests. A visible same-origin email-code form on a rendered
HTTP 200 sign-in page can supply login evidence alongside password forms and HTTP 401.
The reader uses an already granted session for the original URL and leaves the form untouched.

The same single-page scrape can also read the original URL once through the profile when
its public result is `blocked` by a check a person can pass (`engine/checks.PASSABLE_KINDS`)
on an origin in `connected_check_fallback.origins`, a separate list in its own table. The
public reader is a hidden Chrome with an empty profile; the person's Chrome carries the
site's cookies and is often not shown the check. The step sits in the ladder
(`engine/router.py` `_signed_in_or_copy`, reached through `engine/signed_in.py`): right
after the public read and before browser
recovery, an open or archived copy and paid recovery. The person listed the site because
the public readers fail on it; with recovery first, each Amazon read spent about 7 s in an
attempt that never got through (2026-11-20). A profile that does not answer leaves the
ladder as it is for an unlisted site. A
connected reading is never cached. The public block is cached as before, so a repeat can
use the profile without first asking the public reader to navigate. This step requires a matching
literal path limit or product rule. Without one, the
public result and browser status name the tables to configure. The entry's path rule
applies and attempts share its hourly ceiling with the login fallback. A check shown in the profile too, a missing connection and the
ceiling each keep the public result with a warning and a next step.
`connected_browser/after_check.py`; [CONNECTED_BROWSER.md](CONNECTED_BROWSER.md#automatic-read-after-a-visitor-check).

`[[connected_shops]]` selects a reviewed origin in `connected_browser/shops.toml`.
Each route defines a bare document path, input spellings, an ID constraint and permitted
selectors. The original `[[connected_product_pages]]` table retains its two layout names
so already-running clients can still load settings. Both tables use the same matcher.
The catalog is packaged with the reader and cached per process. After a data-only edit
in a development checkout, restart its daemon to load the revised catalog. The daemon recognizes the raw explicit link before URL normalization and
opens the bare product path. Redirects, captures and automatic retries must also be
recognized product links of the original shop. For an explicit catalog search the daemon
instead rebuilds the reviewed search URL using the term and allowed paging key. Every
navigation must resolve to that same search on the original origin. Only individual
result cards with one identifiable product link contribute to the ten-item local reply.
The table stays outside the client fingerprint.
`hearth browser status` reports the staged bridge, live connection and grants,
idle deadline, configured rules and remaining rolling-hour allowance. Status reads the
quota ledger without reserving an attempt. The doctor reports missing setup as a warning.

### Copies

A page the ladder could not read may still exist elsewhere. After the ladder (after the
connected read of a site listed for it, and before the paid fallback, so a free copy is
tried first), two routes run, each only after the
original read failed in a way they can help with. `engine/recovery/`.

| Route | Runs when | Identity | Source |
|---|---|---|---|
| Open copy | `blocked` on a publisher whose URL carries a DOI: `dl.acm.org/doi/...` (not `/doi/proceedings/`), SAGE, Wiley, Taylor & Francis, ACS, Springer, `doi.org`, `dx.doi.org`, `oadoi.org` | The DOI in the URL; OpenAlex's answer must be about that DOI and not a proceedings record | The open-access locations OpenAlex lists for the DOI: arXiv first (its abstract page, so the arXiv adapter reads the HTML edition), then repositories, never a walled publisher host |
| Archived copy | `blocked`; `not_found` (404, 410, a page that says not found); a host that no longer resolves | The URL itself: the archive's latest capture of the same page (scheme, `www.`, a trailing slash and query order aside) that recorded HTTP 200 | The Internet Archive: the availability API, then the capture in `if_` mode (no toolbar) |

- **Never by text.** On 2026-11-17 a first try that accepted any page containing the
  walled page's quoted text was wrong 4 times out of 5. Pages with no identifier in the URL
  (ResearchGate, Semantic Scholar) are not routed: a title lookup is an OpenAlex search,
  which costs the keyless budget ($0.10 a day shared by everyone behind one address) and
  answered 429 to anonymous use while this was built, and no public dev case could measure
  how often an exact title match is the same work. ScienceDirect's PII would need a lookup
  OpenAlex does not offer. OpenReview's API (`api2.openreview.net/notes`) answered
  `ChallengeRequiredError` to an anonymous client on 2026-11-17, so an adapter would read
  nothing; its pages take the archive route.
- **The copy is read through the ladder** (adapter, direct, browser) under host admission,
  pacing and the private-network guard, and its block detection decides: a challenge,
  login or "not found" page, an `ok` page with `thin_content`, or a capture the archive
  redirected to another page is refused, and the original result is returned.
- **The answer says what it is.** Status `ok`, the original `url`, `final_url` the URL
  read instead, the warning `open_copy` or `archived_copy`, and in the header
  `Read instead: <url>` and a note: "Archived copy, not the live page: the page is gone
  (HTTP 404), so this is the Internet Archive's capture of 2026-04-30. It may be out of
  date." or "Open copy: the page is blocked (cloudflare_challenge), so this is an
  open-access copy of the same work (doi:..., the accepted manuscript)." `meta` holds
  `read_instead`, `original_state`, `archived_at` or `identifier` and `copy_version`.
  Links the archive rewrote (`web.archive.org/web/<time>/...`) are turned back into the
  page's own URLs, in the Markdown, the links and the metadata.
- **Age.** A copy of a page that is only blocked may be at most 730 days old
  (`[recovery] archive_max_age_days`): the live page exists and has moved on. A gone page
  takes a capture of any age, since nothing newer exists.
- **On by default** (`[recovery] open_copy`, `archive`), for gone pages, where nothing else
  can help, and for blocked pages, because the copy is always labelled and dated. Never in
  a crawl (it mirrors the live site), an eval (it measures the reader) or the pages a deep
  search reads to order its results (section 10). Not for rate
  limits (`rate_limited`, `http_429`: the page will open again), login or consent walls, a
  paywall warning, or other errors.
- **Disclosure.** A URL is sent to OpenAlex or the Internet Archive only under the paid
  fallback's rule: the production gate judges it public, and a host rule with
  `retry_on_block = false` or `fallback = false` keeps the original result. A URL with
  user info or a query parameter that may hold a credential (signed S3 links, `token`,
  `key`, `auth`, `session`) is never sent. A host that does not resolve cannot be shown
  public, so its name must be one the public web could hold (not a single label, not
  `.local`, `.internal`, `.corp`, `.lan`, `.home` and the like).
- **Time.** The routes run inside the read's own deadline (Failing fast, One budget). They
  are not started with under `[recovery] min_time_s` (5 s) left, and the reply then says no
  copy was looked for. Until 2026-11-26 they could add 20 s past the deadline, because a
  Cloudflare challenge was waited out for 15 s first and under load blocked reads took
  24-40 s of the 30 s deadline; a challenge now ends the read at once (Certain refusals).
  Running out of the available time, or any failure of the route, returns the original
  result.
- **Cache.** A copy is cached under the original URL for as long as a block (10 minutes),
  never for the day an HTML page gets, so it does not stand in for the live page. A
  remembered block is answered from a copy without asking the site again.
- **Cost.** OpenAlex single-work lookups by DOI are free and need no key (checked
  2026-11-17); Unpaywall, the same team's older API with the same data, wants an e-mail
  address on every call and is not used. The availability API and the archive are asked
  under the normal host pacing (at most two requests at a time per host), and an answer of
  429 or three timeouts in a row starts the endpoint cool-down (section 6).
- **Common Crawl was evaluated and not built.** Its index is one query per crawl (about a
  hundred crawls). On 2026-11-17, for the first 14 public dev cases, the four most recent
  crawl indexes were asked once each: 35 of 56 queries failed with 502 or 504 after 6-10 s,
  the other 21 were 404 (not in that crawl), and none found a page.

**Measured 2026-11-17** on 162 public pages from search results, at most 12 a site, one
run. Of 70 pages that were blocked when the set was built, 22 read live in this run (the
block had passed), 10 more were answered from the archive, 1 archived capture was too short
to count and 37 stayed blocked. Each of the 10 contains a sentence a search engine had
quoted from the original page. Of 38 pages that were gone, 12 were answered from an archived
copy (the engine's quote is in 10 of them) and 2 read live again. No archived copy was a
challenge or login page. The open-copy route answered none: OpenAlex lists no open location
away from the publisher for the DOIs in the set, and the route has not been seen to work on
a live paper. The same pages were not read without the routes in the same run, so the live
recoveries are not a before and after.

### Video tier

One admitted, paced request per video through the host's dispatch slot; yt-dlp then reads
the platform's metadata and one caption track on the same platform. No media is downloaded.
A pinned non-direct egress route fails closed (`egress_unavailable`): yt-dlp cannot use the
relay yet, and a pin must never fall back to direct.

- Caption choice, most faithful first: the creator's English captions, the creator's captions
  in the video's own language, automatic captions in the original language (`*-orig`), then
  automatic English. YouTube's JSON timed text is preferred; WebVTT elsewhere, including
  TED's HLS playlists of WebVTT segments. Rolling caption lines are de-duplicated.
- Output: title; channel, date, duration and transcript source on one line; the canonical
  URL; the description (first 1,500 characters); chapters; then the transcript. Chapters
  become `###` sections. Paragraphs close at a sentence end after 30 s (always by 60 s) and
  start with their timestamp, linked to that moment on YouTube (`&t=Ns`) and Vimeo (`#t=Ns`).
  Inside a paragraph a plain `[mm:ss]` marks the next words at least every 10 s, and one
  line gives the link pattern, so a quote is never more than 10 s from a linkable moment.
  (Automatic captions have no punctuation, so 90 s paragraphs put quotes up to 90 s after
  their link.)
- `Document.meta` records `platform`, `duration_s`, `transcript` (`manual`, `auto` or
  `none`) and `transcript_language`. A video without captions is `ok` with the warning
  `no_transcript`.
- Failures become documents: bot checks and rate limits are `blocked`, private, members-only
  and age-gated videos are `login_wall`, removed videos `not_found`. Rate limits feed the
  host scheduler like any 429.
- Transcripts are cached for `cache.ttl_file_s`; a video without captions for
  `cache.ttl_html_s`, because platforms add automatic captions after upload.
- Measured 2026-11-16: YouTube 3Blue1Brown "neural network" (18:40) 3,685 words in 2.5 s;
  TED "Do schools kill creativity?" 3,451 words in 6.1 s; a login-only Vimeo video is
  `login_wall` in 0.5 s.

### Browser tier

- Launch: `open -g -j -n -a "Google Chrome" --args --user-data-dir=<throwaway>
  --remote-debugging-port=0 --enable-automation --no-first-run
  --no-default-browser-check --use-mock-keychain --no-startup-window
  --disable-background-timer-throttling --disable-backgrounding-occluded-windows
  --disable-renderer-backgrounding --disable-frame-rate-limit ...`.
  `-g -j` keeps it hidden and in the background. The port is read from
  `DevToolsActivePort` and Playwright attaches with `connect_over_cdp`.
  `--use-mock-keychain` (Playwright's own default) encrypts the throwaway profile's
  cookies with a mock key instead of reading the person's "Chrome Safe Storage" secret.
- **Plain-http addresses.** `--disable-features=...,HttpsFirstBalancedModeAutoEnable,
  HttpsFirstBalancedMode` turns off Chrome's warn-before-http setting ("Always use secure
  connections", on by default in recent Chrome), as Playwright's own launch does for the
  first name. On 2026-11-30 (Chrome 158) `http://caltrans.ca.gov/<path>` answered
  `Status: ERROR (network)`, "net::ERR_BLOCKED_BY_CLIENT", "Check the URL and network
  connection". Traced through CDP: Chrome upgraded the address to
  `https://caltrans.ca.gov/<path>` itself (an internal 307 with
  `Non-Authoritative-Reason: HttpsUpgrades`, before hearth saw any request), that host
  refuses https connections, and the balanced mode then cancelled the http fallback with
  `ERR_BLOCKED_BY_CLIENT` to show a person a warning (Chromium's
  `HttpsUpgradesNavigationThrottle::WillRedirectRequest`). hearth's request guard admitted
  every request it was shown and failed none, so no line of hearth blocked it; the launch
  arguments lacked the switch Playwright's launch carries. With the switch, the same read
  upgraded, fell back to http, followed the site's `302` to `https://dot.ca.gov/<path>` and
  returned the page (`ok`, 1,692 words, 6.1 s of daemon time and 7.7 s for the command
  from a cold home; the failure had taken 2.4 s). Chrome still tries https
  first, and every hop still passes hearth's guard: host admission and the policy gate on
  each request, the private-address check on each redirect target and connected peer. The
  plain-HTTP reader already followed such a redirect with the same checks on each hop
  (`direct.py`, at most 10 redirects). A refusal inside hearth is no longer reported as
  the user's network problem: Chrome's own block is `error` (`browser_refused`), naming the
  https address Chrome tried or the redirect target, and a refusal by hearth's host policy
  is `error` (`policy_refused`) with the policy's reason; in the browser the evidence also
  names the redirect target it refused. Not covered by a fixture: Chrome does not upgrade
  loopback addresses, so the local test pages cannot reproduce the upgrade; the unit tests
  hold the launch switch, the refusal reports and both readers' redirect checks.
- Never take focus. Playwright's `new_page` raises a foreground window, and on macOS that
  activates Chrome and pulls the person out of the app they are using. Each page is
  instead created with CDP `Target.createTarget {newWindow, background: true}` in its own
  new context, so the window opens inactive and the launched-hidden app stays hidden.
  The page still renders normally: `document.visibilityState` is `visible`, animation
  frames run and intersection observers fire. Measured over the 17-page benchmark with
  AppKit/CoreGraphics sampling every ~50 ms: Chrome was never active or frontmost and
  never had an on-screen window. The only non-hidden samples are the first one or two
  per launch, before macOS applies `-j`, with no window yet.
- If Google Chrome is not installed, use Playwright's Chromium the same way. On Linux,
  or when `browser.mode = "headless"`, launch headless through Playwright.
- The launch sets no user agent, patches nothing in `navigator` and adds no stealth
  script. A unit test asserts the launch arguments contain `--enable-automation` and
  contain none of the flags that hide automation. This is how the reader works today, not
  a ban (`AGENTS.md` rule 1).
- Lazy start on the first browser-tier request. An owned instance is kept for
  `browser.idle_close_s` seconds (default 120) after its last operation ends, including
  concurrent and queued work, and quits when that time passes with no new operation;
  `0` quits it at once. Each read still gets its own browser context, so nothing of one
  read is visible to the next. Measured 2026-11-18 on six consecutive fresh reads: 4.2 s
  of wall time per read when Chrome was launched and quit around each, 2.4 s per read
  after the first when it was kept (the fixed part inside a read fell from about 550 ms
  to 160 ms, and the teardown left the wall time). In that day's daemon log 164 browser
  reads began with Chrome closed; keeping it 60 s would have found it running for 82% of
  them, 120 s for 87%, 300 s for 93%. The cost is memory: an idle kept Chrome held about
  0.8 GB resident, summed over its ten processes, for up to two minutes after the last
  read. Where Chrome does quit with the operation, the teardown adds to the wall time but
  is excluded from a page's `diagnostics.total_ms`; bulk jobs share the final teardown.
  Lease release and context cleanup finish even if cancellation repeats during shutdown.
  A context can abort the Chrome instance that created it if that context cannot be
  closed. Cleanup from an old instance has no authority over its replacement. This
  prevents two timed-out reads in a batch from successively stopping the initial
  browser and the browser that a retry has acquired.
  The daemon can reuse the Playwright driver; the browser and its profile are closed.
  Orphaned instances from a dead daemon are reaped at start (parent PID 1 and our
  profile prefix).
- At most 8 tabs at once (config). The local loaded-context probe measured 2440 MiB
  peak Chrome process-tree RSS for four contexts and 3712 MiB for eight on a 36 GiB
  machine; shared pages may be counted more than once by summed RSS. Per-host caps
  still bound each site independently of this browser-wide ceiling.

### Ad hosts

`[ad_blocking] enabled = true` (the default): a page's requests to a listed ad or tracker
host, or to any subdomain of one, are refused inside the reader's own Chrome before they
leave it. `engine/ad_hosts.py`; the list is `engine/ad_hosts.txt`. `enabled = false` loads
every request, as before.

**Why.** Pages loaded with advertising were the largest cause of slow and timed-out reads
(measured 2026-11-19, in-process engine, real hidden Chrome). A famousbirthdays.com profile
read alone took 13.0 s for 283 words (scroll pass 5.0 s, DOM snapshot 6.9 s) and the same
person's onthisday.com page did not finish in 30 s, against 0.9 s for a Wikipedia article.
Those two with three Wikipedia pages took 29.5 s together; each Wikipedia page took 5 to 25 s, Chrome's GPU
process ran at about 190% CPU and the renderer processes grew past 80 (ad frames).
With about 80 common ad and tracker hosts made unresolvable for that Chrome (a throwaway
launch flag), the two read in 1.3 s and 2.2 s with the same words and the five together in
7.2 s. In one day of the maintainer's own use (a private log that is not part of the
repository), 26 of 321 browser reads timed out, 28.5% of all read time. On 80 of the public pages that had timed out or taken over 10 s, hearth recorded
56,093 requests, 52,761 of them to other sites than the page's own; 46,400 (83% of all)
went to hosts this list now names.

**How.** The reader already intercepts every request twice to admit it: through
Playwright's context route and through the DevTools Fetch handler it installs on the page
and on every out-of-process frame and worker (`engine/browser_fetch.py`). A request to a
listed host is refused (`BlockedByClient`) by whichever of the two sees it first, before
host admission, so the gate spends no DNS lookup or pacing slot on it; a WebSocket to a
listed host is closed the same way. The check is a set lookup per label of the host name
(about 0.6 microseconds a request), so a page that asks no listed host pays nothing it can
measure. Chrome's own launch flags were the alternative (`--host-resolver-rules`, which is
how the experiment above made the hosts unresolvable) and were not used: on a proxied route
Chrome hands host names to the relay instead of resolving them, so the flag would block
nothing there;
every ad request would still pass both interception layers and the gate's own DNS lookup
before Chrome's resolver failed it; the page itself could not be exempted and nothing could
be counted; and Chrome is kept between reads (Browser tier above), so the switch would need
a relaunch. No launch argument changed.

- **The page itself is never refused.** The main document is exempt, through redirects. A
  page that is itself on a listed site (an ad company's own web pages) also loads that
  site's own hosts, which there are its scripts and styles, not a third party's ads; the
  site follows the main document, so a click-tracking URL that redirects to an article
  does not exempt the tracker on the article.
- **Where.** The ordinary reader on the direct and proxied routes, the browser half of
  HTTP-first comparisons and spot checks, the adapters' browser reads, and the recovery
  browser's own network guard (`browser_recovery/guard.py`). Not the person's own Chrome
  (a connected read goes through the extension, which hearth does not intercept), not the
  window `hearth unlock` opens (hearth does not drive it), and not plain HTTP reads, which
  load no subresources.
- **What the caller sees.** `meta.blocked_requests`, the number refused, on a read that
  refused any, and `meta.ad_block_notice` on a page read again with its ads (below); no
  header line and no warning. No field was added to `Document`.

**The list** (334 hosts in 14 groups) is ours, written by hand: from the requests recorded
on those 80 pages, counted per registrable domain and classified one at a time from the top, plus
well-known ad and analytics hosts. EasyList and Peter Lowe's list were not used: they are
not permissively licensed (AGENTS.md rule 6). Its groups: Google ad serving and
measurement; Google and Microsoft analytics tags; Amazon advertising; ad exchanges and
supply-side platforms; header-bidding wrappers and prebid servers; demand-side platforms,
retargeting and ad servers; native ads and sponsored recommendation widgets; ad-supported
video players and outstream video ad units; ad quality and verification; ad-block
detection and ad recovery; identity, cookie matching and audience data; audience
measurement and analytics; social networks' ad pixels; behavioural marketing overlays. On
the 80 recorded pages the list covers 87.9% of the requests to other sites; what is left
is mostly what must never be listed.
Five hosts were added the same day from twelve result pages that still ran out of a 6 s
limit when read five at once with blocking on: a Taboola content host (its name resolves to
Taboola's), three exchanges (one named in Prebid's bidder documentation, one by its own
site, one by its `prebid` and `dsp-service` hosts) and a sponsored-listings widget. One busy
domain on those pages (137 requests on one page) was left out because nothing confirmed
what it is.

**Never listed** (`ad_hosts.NEVER_LISTED`; a unit test fails when an entry is one of these
names, a subdomain or a parent of one, a duplicate, or a subdomain of another entry):

| Group | Why it must load |
|---|---|
| Content delivery and asset hosts (CloudFront, Akamai, Fastly, jsDelivr, unpkg, cdnjs, gstatic, Google Fonts and Ajax, Cloudflare) | Pages serve their own scripts, styles and images from them |
| Comment and discussion widgets (Disqus, utterances, giscus, Coral, Viafoura, OpenWeb, Facebook comments) | Forum and comment text is content; `ssp.disqus.com` (Disqus ads) is left alone for that reason |
| Video and audio embeds (YouTube, Vimeo, Wistia, Brightcove, JW Player, podcasts) | The transcript and the player are the content |
| Social post embeds (X, Instagram, TikTok, LinkedIn, Reddit, Pinterest widgets) | An embedded post is quoted content |
| Maps | A map is content |
| Code sandboxes and embedded code (CodePen, JSFiddle, CodeSandbox, StackBlitz, gists) | Code is content |
| Login and payment providers | A login wall must stay recognisable, and checkouts must not break |
| Consent managers (OneTrust, Cookiebot, TrustArc, Didomi, Sourcepoint, Funding Choices, InMobi Choice, LiveRamp) | A page can hold its text until consent; hearth must see the consent wall to report it |
| Bot checks and challenges (reCAPTCHA, hCaptcha, Turnstile, DataDome, PerimeterX, Arkose, AWS WAF, fingerprinting and fraud checks, waiting rooms) | hearth must still see and report a challenge; refusing its script could leave a blank page that reads as thin instead |
| Paywalls and subscription meters (Piano, Poool, Zephr, Pelcro, Subscribe with Google) | Refusing a meter's script would read past a paywall; the wall must load, be seen and be reported |

Some hosts were left out on purpose. `googletagmanager.com` loads analytics tags, but a
site that kept Google Optimize's anti-flicker snippet hides the whole page (`opacity: 0`)
until the tag manager answers or a 4 s timer fires, and a read that finishes sooner would
capture a page with nothing visible. `imasdk.googleapis.com` (video ad SDK) could stall a
content player that waits for it. Tag managers (`adobedtm.com`, Tealium) and A/B testing
tools (Optimizely, VWO) can hide a page while they load for the same reason. A company
domain that is also a documentation or content site (`segment.com`, `amplitude.com`,
`mixpanel.com`) is listed only by its collection hosts, when at all.

**A notice in place of the page.** Some sites answer refused ads by asking for them back.
The 80 pages the list was built from were read again with blocking, and three showed such a
request; of the HTML eval cases read with blocking one did (`news-techcrunch-k8s`); none of
the 60 measured pages did. What the four readings held decides what the reader does:

| Page | Read without its ads | Read with them |
|---|---|---|
| soaps.sheknows.com | 672 words in 5.1 s, the notice one line among them | 628 words in 15.4 s |
| wordplays.com | 1,032 words in 9.5 s, the notice two lines | 978 words in 21.0 s |
| `news-techcrunch-k8s` | 2,542 words, recall and structure 1.0, in 4.8 s | 1,209 words, recall and structure 1.0, in 19.2 s |
| tvtropes.org | 36 words, `thin_content`: "please allow ads" instead of the text | 2,532 words |

Three kept all their text and read two to four times faster without their ads, so those
readings stand as they are. Only the fourth is a wall. When a reading that refused requests is `ok`,
thin (`thin_content`, under 50 words) and its text asks for its ads back
(`engine/ad_notice.py`: "using / disabling / turn off ... ad blocker", "ad blockers prevent
...", "allow ads"), the page is read once more with every request loaded, within the same
deadline, and that reading is the reply, with `meta.ad_block_notice = "read again with ads"`.
Measured: tvtropes.org 2,532 words in 3.7 s and 5.4 s for both readings together. A second
read that does not finish in time is answered as any read that runs out of time is, by the
plain-HTTP rescue or a timeout; the thin notice is never the reply. The first build read
again on every notice, thin or not, which cost the three whole pages 15 to 23 s each for a
reading no better; that rule was dropped before the merge. The browser recovery tier needs
no rule of its own: it already counts a thin reading as a failed recovery. Not covered: a
site that hides its text without saying why, and memory between reads (the next read of
such a site is refused its ads again and pays the second read again).

**Measured** (2026-11-19, in-process engine with the default settings, real hidden Chrome,
a fresh hearth home per arm, `timeout_s=30`, `fresh=true`; load average 6-13 from other
work). 60 pages drawn at random (fixed seed) from 217 public pages, one per host, that had
timed out or taken over 10 s in the maintainer's own use (the same private log), none of
them among the 80 the list was built from. Each page was read with blocking off and on, the arms alternating every ten
pages; first one page at a time, then five at once.

| 60 pages | One at a time, off | One at a time, on | Five at once, off | Five at once, on |
|---|---|---|---|---|
| Read `ok` in the browser | 51 | 54 | 32 | 55 |
| Rescued over plain HTTP (Chrome ran out of time) | 3 | 0 | 15 | 0 |
| Timed out | 1 | 0 | 7 | 0 |
| `ok` but thin (no refused request on any of them) | 1 | 2 | 3 | 1 |
| Gone, answered from an archived copy / `not_found` | 1 / 0 | 1 / 0 | 0 / 1 | 1 / 0 |
| Cloudflare challenge reported as `blocked` | 1 | 1 | 0 (timed out) | 1 |
| Error (a host that no longer resolves; a page that navigated during capture) | 2 | 2 | 2 | 2 |
| Time per read, median | 5.9 s | 3.3 s | 22.2 s | 7.5 s |
| Time per read, 90th percentile | 21.3 s | 6.9 s | 30.1 s | 18.3 s |
| All reads together | 546 s | 253 s | 1,232 s | 536 s |
| Time per group of five, median (max) | | | 29.9 s (32.9) | 11.0 s (25.3) |
| Requests refused: pages with any, total, per page median / p90 / max | | 44, 1,094, 4 / 80 / 229 | | 44, 1,069, 4 / 86 / 107 |

Words, one at a time, on the 56 pages `ok` in both arms: 108,900 off, 108,757 on (-0.13%).
Five at once the off arm's words are mostly plain-HTTP readings, so they do not compare.
Every page whose words fell by 3% or more, or whose status got worse, was read side by side:

- What blocking removed was advertising: Google and admaster text ads on a blog
  (mikegravel.org, 1,364 to 1,295 words), Outbrain's sponsored links on a news article
  (deseret.com), a video ad player's caption on a Fandom wiki.
- On deseret.com three "Related" boxes linking to the site's own stories also went, in all 4
  blocked reads: they are in the markup and visible in the blocked reads' snapshots, and the
  distiller dropped them; the one browser read without blocking kept them. In 3 of the 4 the
  page's own invisible Cloudflare Turnstile frame (a never-listed host, not refused) showed
  "Verification failed" in the text; in the unblocked browser read it did not. Neither cause
  was established; the article is whole in every read.
- On timesofindia.com the read without blocking returned a sponsored travel article ("produced
  on behalf of Dubai Tourism"), not the requested story; the blocked read returned the story.
- The rest varied by read, not by arm: a Globe and Mail promotion that rotates, and pages
  with no refused request (dailymail.com, tubitv.com, versio.io, pubmed, bachcare.co.nz).
  Five at once, the "worse" word counts compare a rescued plain-HTTP reading with a browser
  reading (1news.co.nz 1,452 against 382 words; read one at a time, both arms gave 382).

No page read worse because of blocking. 21 pages that timed out or needed the plain-HTTP
rescue without blocking read in Chrome with it (all 21 five at once; 4 of them one at a time
too).

**Eval cases** (2026-11-19, `hearth eval run --live` over the 111 HTML cases, blocking off and
on alternating every ten cases, a hearth home per arm, of the blocked outputs, only
`news-techcrunch-k8s` holds an ad-block notice, beside its whole text). 42 cases
refused at least one request, 355 in all, up to 52 on one page.

| Category | Cases | Recall off / on | Structure off / on | Words off / on | Read time, median, off / on |
|---|---|---|---|---|---|
| article | 17 | 1.000 / 1.000 | 1.000 / 1.000 | 63,689 / 63,677 | 2.65 / 1.90 s |
| code | 7 | 0.857 / 1.000 | 0.829 / 0.971 | 8,267 / 8,999 | 1.39 / 2.15 s |
| docs | 18 | 1.000 / 1.000 | 1.000 / 1.000 | 51,521 / 51,521 | 2.15 / 1.99 s |
| error | 10 | 1.000 / 1.000 | 1.000 / 1.000 | 0 / 0 | 1.09 / 1.22 s |
| forum | 10 | 0.800 / 1.000 | 1.000 / 1.000 | 45,174 / 76,561 | 3.75 / 3.03 s |
| i18n | 8 | 1.000 / 0.875 | 1.000 / 0.875 | 26,155 / 22,876 | 1.56 / 1.33 s |
| long | 5 | 1.000 / 1.000 | 1.000 / 1.000 | 116,014 / 116,014 | 3.01 / 3.22 s |
| math | 4 | 1.000 / 1.000 | 1.000 / 1.000 | 36,693 / 36,693 | 2.81 / 3.63 s |
| news | 7 | 1.000 / 1.000 | 1.000 / 1.000 | 14,556 / 16,117 | 10.37 / 4.39 s |
| paper | 5 | 0.800 / 0.800 | 0.800 / 0.800 | 22,131 / 22,131 | 5.08 / 5.01 s |
| protected | 7 | 1.000 / 1.000 | 1.000 / 1.000 | 1,174 / 1,174 | 2.87 / 2.88 s |
| spa | 5 | 0.840 / 0.840 | 0.867 / 0.867 | 6,030 / 6,050 | 2.21 / 2.70 s |
| table | 4 | 1.000 / 1.000 | 1.000 / 1.000 | 28,489 / 28,489 | 2.14 / 2.50 s |
| wall | 4 | 1.000 / 1.000 | 1.000 / 1.000 | 0 / 0 | 2.94 / 2.42 s |

- Every protected and wall case kept its status and kind: DataDome three times, a Cloudflare
  challenge, a generic WAF check, an HTTP 403 and four login walls.
- One case lost recall: `i18n-zh-csdn-distlock` read `ok` without blocking and `error` (HTTP
  521) with it. 521 is CSDN's own check page. Read again, it gave 521 on 7 of 8 reads with
  blocking and 2 of 4 without, and no request was refused on any 521 reading with blocking (the
  check page asks no listed host), so blocking does not decide it.
- The code and forum gains are three site-API reads that failed in the arm without blocking
  (a GitLab README, two Stack Overflow questions).
- No case lost more than 2% of its words. Three gained because of blocking: TechCrunch's
  scroll pass pulled in the next two stories, NPR kept a donation box, and on Blind (`forum-blind-sd-tips`) the sidebar's "Hot" and "Most
  Read" lists, which start near the top of the page with blocking and lower down without it,
  were kept as content: two anti-needles. Read twice more each way, both blocked reads kept them and
  the one unblocked read that finished in time did not.
- The Verge's words differ by read, not by arm: its meter cuts the article at "Subscribe to
  The Verge to continue reading" on some reads. In this run the cut fell in the arm without
  blocking; in seven more reads it fell on 1 of 3 with blocking and 1 of 4 without. Blocking
  does not get past the meter, and must not: paywall and subscription-meter hosts are never
  listed.
- Read time per case, median 2.40 s without blocking and 2.22 s with it; on the 92 cases read
  in the browser in both arms, the 90th percentile 10.8 s and 5.8 s; all 111 together 459 s
  and 349 s.

**Processes and CPU**, sampled with `ps` every half second over each group of five (`%CPU`
is macOS's decaying average): renderer processes at the peak, median over the 12 groups, 77
without blocking (21 to 143) and 21.5 with it (16 to 32); the GPU process's peak was the same
in both (267% and 266%), but its CPU time per group fell from 38 s to 13.5 s (median of mean
`%CPU` times the group's wall time), and all of hearth's Chrome processes together from 129 s
to 43 s. The first group: 76 renderers and a 271% GPU peak over 24.5 s without blocking, 22
and 277% over 11.0 s with it.

### Unlock and passes

`hearth unlock <url>` (CLI only) lets a person pass a check once. hearth never clicks, types
or solves anything, and it does not drive the window the person works in. The reader that
later carries the pass is unchanged: real Chrome that says it is automated.

- **Refusals**, one line and exit 1: the URL fails admission; the host's policy has
  `retry_on_block = false`; another unlock holds `$HEARTH_HOME/unlock.lock`; no macOS
  desktop session (`launchctl managername` is not `Aqua`) or `browser.mode = "headless"`;
  a fresh read that is a login wall, `not_found`, `error`, `unsupported` or a rate limit
  (nothing a person can pass). A fresh read that is already `ok` stores nothing and exits 0.
- **The window** is an ordinary Chrome that hearth does not drive: no debugging port, no
  automation flag, nothing injected or watched (`engine/plain_window.py`). The first
  version opened the check in the reader's own driven Chrome; tried on a Cloudflare check
  on 2026-11-17, the person clicked and the check came back, because a check refuses a
  browser under automation whoever is clicking. The window runs on a throwaway profile
  under `$HEARTH_HOME/unlock/`, with the page's address as its only argument beside the
  first-run and mock-keychain switches, none of which a page can see. It is the one place
  hearth puts a window in front, because the person asked.
- **Waiting.** hearth cannot look into that window, so it waits for one of three things:
  a check vendor's clearance cookie appearing in the profile's cookie database (names
  only, read from a copy; Chrome writes cookies every 30 s, so this follows the pass by up
  to half a minute), the person closing the window or quitting that Chrome, or
  `unlock.timeout_s` (default 180 s). Then it quits the instance the way Cmd-Q does:
  after a signal the cookie database was empty, after a quit it held the cookie.
- **The pass.** The profile is then opened headless, with no page loaded, only to list its
  cookies; those belonging to the unlocked host are stored and the profile is deleted.
  Whether the check was passed shows in what follows: the page is read again the normal
  way with the pass, and the command prints the cookie names the window left, the usual
  header and one line about the pass, never the body. If that read meets the check again
  the pass is removed and the command says so. An archived copy read in place of the page
  does not count as the page reading. Cloudflare's clearance cookie is partitioned
  (`SameSite=None; Secure; Partitioned`, its cookie reference): a pass keeps both halves
  of Chrome's partition key, because a fresh context given the cookie with the site alone
  stored it and never sent it.
- **Site.** A pass is stored under the unlocked URL's host. It applies to a URL whose host
  is that host, a parent or subdomain of it, or within one of its cookies' `Domain`. All
  cookies are added to the throwaway context; Chrome enforces domain, path and `Secure`.
  No public-suffix list is needed: Chrome already refuses cookies for a public suffix, so
  cookie domains are at most the registrable domain.
- **Storage.** `$HEARTH_HOME/passes.json`, mode 0600, `{"version": 1, "passes": [...]}`;
  each pass has site, hosts, created, refreshed, expires, last_used and its cookies as
  Playwright reports them (host-only cookies keep their host-only domain). Every change is
  a read-modify-write under an `flock` and an atomic rename, so several processes can
  share a home. Cookie values never reach a `Document`, the cache, a log, a repr or an
  error message.
- **Lifetime.** A pass expires with its check cookie (`cf_clearance`, `datadome`, `_px2`,
  `_px3`, `_pxhd`), otherwise with its longest-lived cookie, otherwise a day after its last
  refresh. Cloudflare remembers a passed check for 30 minutes by default (its
  documentation; site owners can change it), so on many sites a pass is short-lived.
- **Use.** A browser read on the direct route of a host with a pass adds the pass's cookies
  before navigating. Not for proxy routes (the check was passed from this machine's
  address), headless mode, adapter endpoints or hosts with `retry_on_block = false`. An
  `ok` read refreshes the stored cookies from the context (at most one write a minute when
  nothing changed); expired cookies are dropped and an empty pass is removed. A read that
  meets the check again on a host the pass's cookies were sent to removes the pass and
  says "The pass for <site> expired and was removed", naming the command. A check met on
  a host they were not sent to (a parent host of a host-only cookie) leaves it alone.
- **Cache.** A blocked result cached before a pass was made for its site is not served; the
  page is read again with the pass.
- **Evals** never read or write passes: the runner builds its engine without a store, and
  the eval job context disables them in any engine.
- `hearth passes` lists site, created, expires and last used; `--forget <site>` and
  `--forget-all` remove passes.

### Settle

Chrome normally waits for `DOMContentLoaded` before settling. A deferred script can hold
that event while a visitor check is already on screen. After 2.5 s of pending navigation,
the reader can inspect a short page asking for a button interaction. It returns early only
when an HTTP response and a snapshot confirm a visitor-check form or an interactive
PerimeterX check. Other pages keep their original navigation deadline. On a local fixture
with a held deferred script, the original reader returned `error/timeout` in 30.03 s.
With 0.80 s remaining the HTTP 200 document was interactive and already showed the form.
The same fixture returned `blocked/waf_generic` in 3.48 s with the observation enabled.

Sample `document.body.innerText.length` immediately after `domcontentloaded`, then every
250 ms while loading or 100 ms once complete.

- Settled when the length is unchanged within 1% for three samples and either
  `readyState` is `complete` or 2.5 s have passed since settling began. Hard cap 8 s.
  The 2.5 s is spent once per read: the wait after the scroll pass counts from the same
  start instead of granting a second one. `readyState` stays `interactive` until every
  image, font and frame has loaded, so one stuck request holds it: on
  `article-pg-startupideas` a 1x1 tracking pixel from a host that never answered kept a
  7,212-word static essay waiting 2.6 s before the scroll pass and, because that wait
  restarted, 2.6 s after it, while the twelve scroll steps took 0.2 s.
- A visible main region containing only navigation, breadcrumbs or punctuation stays
  pending within that cap. Readable headings and Unicode prose keep the short static
  path. This prevents a stable SPA shell from being captured before its article arrives.
- A visible in-progress result message, main-content skeleton, or explicitly named
  empty live list, price or time slot keeps sampling within the same window. An explicit
  empty result can finish normally. The captured DOM determines a short `incomplete:`
  warning that names the missing content in the reply header. Partial text remains
  available. Incomplete reads are kept out of the page cache and are ineligible as
  reference reads for HTTP first.
- A spinner with no role, label or text keeps a page pending within the 8 s cap too: a
  displayed element of at most 160×160 px that animates without end (`document.
  getAnimations()`, iterations infinite), outside page chrome and dialogs, while the main
  region shows under 500 characters of its own text. A larger endless animation is
  decoration, and a spinner below an article that is already there (a feed that never
  finishes) does not hold the read. Found 2026-11-19: a Weights & Biases report showed
  three pulsing dots beside a maintenance notice; the notice counted as readable text, the
  text was stable, and the report was read as 26 words in 5.0 s. With the rule: 811 words,
  settled in 5.3 s. A short page with a small endless animation that is not a spinner (a
  pulsing "live" dot) is held to the cap; none is in the eval set.
- A page whose only text is a loading placeholder ("Loading ...", "Loading…", "Please
  wait.") stays pending within the 8 s cap: the whole body, the main region, or a shown
  `role=status` region of at least 50×20 px (a screen-reader-only status does not count)
  saying only that. The status rule applies only while the page shows under 500 characters:
  an article with a loader below it that never clears (a comments or feed widget) is not
  held to the cap. Redoc API references show "Loading ..." until their OpenAPI file is
  parsed; the text is stable and the document complete 0.2 s in, so the read used to stop
  on the placeholder. Measured 2026-11-19 on first visits to Docker Engine API reference
  versions (repeat visits are fast and read whole either way, so each version was read
  once by one side): the previous code returned "Loading ..." as `ok` on 6 of 7 (v1.41-v1.47;
  v1.44 read whole), this rule read all 5 tried (v1.40, v1.48-v1.51) whole, 16,549-18,352
  words, settling in 1.0-1.2 s. A
  placeholder still showing at the cap is reported, not returned (Block detection,
  `not_rendered`).
- If the page is a recognised automatic interstitial ("Just a moment…"), keep waiting up
  to 15 s for it to clear on its own. Waiting is all that is done; nothing is clicked.
  Since 2026-11-26 an interstitial answered with HTTP 403 or 429 and its vendor's marker
  (`cf-mitigated: challenge`) is not waited for: it is the refusal itself (Failing fast,
  Certain refusals). The wait remains for other statuses.
- Then one scroll pass for lazy content: viewport-sized steps to the bottom, at most 12
  steps and 4 s, a short re-settle, then back to the top. Each step waits for two animation
  frames so scroll handlers and intersection observers can paint, bounded by 100 ms when
  frames are unavailable. Unobserved hidden content in the viewport, transformed reveal
  candidates and virtualized article streams retain a bounded 150 ms observation window
  per step, so debounced reveals are observed before leaving the viewport. Comments and
  discarded controls do not trigger this grace; navigation/footer content does in full mode.
  Static pages avoid that fixed delay.
  Final quiescence shares the scroll time cap. Text/height growth or scroll-triggered
  content requests require at least 600 ms of stability after loading completes. The
  post-response part of that wait follows only document, XHR and fetch responses that can
  carry a body: scripts and styles apply on load (their text shows up as growth), and HEAD,
  204/205 and `content-length: 0` replies carry nothing to render. Unknown and failed
  responses keep it. One fewer stable sample is needed on either side of the pass, never
  both unobserved: before it for a loaded page taller than the viewport, because the final
  quiescence repeats the window; after it when the pass was inert (no tracked request, no
  text or height change, no placeholder section). Without reveal tracking, each step
  scrolls, waits for two frames and tests the bottom in one evaluation. Streaming
  connections and requests marked `Next-Router-Prefetch: 1` do not hold this wait: the
  latter prepare a future navigation, as observed on Tailwind docs. Neither request type
  is changed or blocked. Tall sections with little text relative to their height get a
  nonrenewing 1.3 s observation window for timer-based lazy content. This includes headings
  with skeleton children; decorative sections cannot hold the pass for its full cap.
  Empty or whitespace-only `pre` elements do not count as loading prompts.
- During initial settling, an explicit empty-results message can precede the page's
  data. If its main frame has a same-origin GET fetch or XHR in flight, keep sampling
  within the existing settle deadline. Allow up to 600 ms for its callback to draw the
  rows while the empty message remains visible.
- In a virtualized article stream, retain rendered articles with stable DOM IDs during
  the scroll pass. Numbered, heading-only placeholders extend the bounded pass to at most
  32 steps / 8 seconds, within the caller's deadline. Restore only matching placeholders
  in the final snapshot,
  within the same document. This preserves Discourse posts removed on return to the top;
  only the page's own scroll behavior can load additional posts. Retention is capped at 128 articles
  and 20,000 nodes. `virtualized_content_limit` warns when those limits are reached or the
  virtualized stream has not reached its current bottom, including content appended during
  final quiescence. This is a bounded read, not an assertion that an infinite thread is complete.
  Hidden-style and DOM-depth checks still apply.
- `wait_for` (a CSS selector) is honoured within the timeout when the caller supplies it.

**Glance.** A read marked as a glance (`request_context.glance`; the pages a deep search
reads to order its results, and an `evidence` call's reads) keeps the stability rule with
both waits cut to 2 s, skips the scroll pass, and its render is not written to the page
cache, so a later scrape reads the whole page. It can hold less than the page: what loads
only on scrolling is missing. What a glance reads whole by the route a scrape takes, a site
API's answer, a PDF or data file, or a trusted host's plain reading, is cached as usual
(section 10, Evidence for a question, Caching), unless the glance's short deadline cut an
optional request of the read (an adapter's companion request that ran out of the time its
deadline left it, `RequestBudget.lost_optional`).

**Where the time goes** (2026-11-18, 74 HTML eval cases read live with per-sample
tracing). Before the scroll pass, 42 pages had stable text but were not yet `complete`;
waiting for the load event took them a median of 0.53 s, and six never reached it within
the grace (`article-pg-startupideas` and five ad-heavy news and blog pages). On the 31
pages the scroll pass left unchanged it took a median of 0.33 s (steps 0.12 s, final wait
0.11 s); on the 35 where it set off requests or growth, a median of 1.9 s, nearly all in
the final wait and mostly for third-party ad and analytics requests.

Counting the load grace once per read was then checked on 71 pages read live with the old
and new code alternately. It changed one: `article-pg-startupideas`, whose scroll pass went
from 2.72 s to 0.32 s and whole read from 6.3 s to 4.1 s. On the five other pages that
never finished loading, requests set off by the scroll held the final wait to its budget
under both versions. Across the 71, the paired median change was 3 ms in settling and 0 ms
in the scroll pass; no case lost recall or structure, and word counts differed only where
repeated reads of one version differ too (a metered paywall, a comment widget, a donation
footer).

Skipping the scroll pass on pages that look static was measured and not built. With no
scroll listener on the window or document, no frame, shadow root, reveal candidate or
lazy image with alt text, and no live `IntersectionObserver` (counted with DevTools'
`queryObjects`), 8 of the 74 pages qualified. On seven the pass takes 0.18-0.75 s once
the grace is counted once; on `math-distill-momentum` the pass and its final wait
collected 3,704 more characters, figure text built from data fetched during the pass.
Counting observers alone took a median of 0.1 s and up to 4.4 s on ad-heavy pages.

Ending the load wait early when nothing still loading can change the text was built and
removed. The page can say so: no script, stylesheet or frame request in flight, no child
frames, every image still loading already sized, no `load`, `pageshow` or
`readystatechange` handler registered (DevTools' listener list). But the only two traced
pages whose load waited on nothing but images and fonts, `article-pg-startupideas` and
`article-fowler-microservices`, both register a `readystatechange` handler, and rendering
when `readyState` turns `complete` is an established pattern, so the rule could not fire
safely on either.

`Diagnostics` records `navigation_ms`, `settle_ms` (initial quiescence), `scroll_ms`
(including reveal tracking and final quiescence), `snapshot_ms`, and `extraction_ms`.
The eval retains these measurements and reports their medians per category. An unmeasured
phase is absent/unknown, never a synthetic zero. Contexts remain fresh per scrape; a warm
page pool is unnecessary for the measured static-page target and would add state-isolation
complexity.

Child frame snapshots are read at most two at a time, completing parents before their
children. This avoids serial waits on busy sibling frames while preserving nested content
and the same request admission and cleanup rules. Each child must have an owner in the
captured parent tree. Hidden frame branches are skipped only when the distiller's existing
visibility rules would discard them; absence of a layout box alone is insufficient.
Computed-style checks are batched, unknown visibility is retained, and details, tab panels,
accordions and semantic reveal protection carry across nested frame targets. This avoids
reading large discarded frame trees without limiting readable embedded content.

### PageSnapshot

The ordinary public browser read can add rows to the snapshot after settling. A table
with an indexed, scrollable row window can be read in overlapping viewports. The read
uses the remaining page deadline, the existing scroll budget and the virtual scroll
step limit. A row stays attached to its index. Changing values at an already seen
index invalidate the extra capture. The reader restores the scroll position and
keeps the original headings and displayed markup. For a DataTables widget, it can
also use the rows already held by the widget in the current filter and sort order.
That expansion requires every displayed row to agree with the corresponding data
row and the data to cover the widget's reported total. Neither path clicks a control
or calls an endpoint itself. Captures keep the added rows for offline replay.

The reply reports known partial coverage using declared row counts, an associated
visible result range or an associated pager or scroller. A pager or virtual window
can establish that a read was partial without establishing the total. The end of an
infinite scroller's currently loaded extent does not establish the end of the list.
A rendered data slot with no rows and evidence of expected data receives a
`Table not captured` warning.

`DOMSnapshot.captureSnapshot` with computed styles `display, visibility, opacity,
position, font-size, font-weight, white-space` and DOM rects. The decoder turns the
flattened string-table format into a typed, immutable tree:

```python
@dataclass(frozen=True, slots=True)
class Node:
    tag: str  # lower-case element name, "#text" for text
    attrs: Mapping[str, str]
    text: str  # for text nodes
    rect: Rect | None  # None means the node has no layout box (not rendered)
    styles: Mapping[str, str]
    children: tuple["Node", ...]
    shadow_root: bool
    frame_url: str | None  # set on the root of an iframe document
    input_value: str | None  # bounded public text/date state when captured
```

A snapshot also records the URL, final URL, HTTP status, response headers, title,
viewport and scroll size. It serialises to JSON (zstd-compressed on disk). The public
browser decoder uses live radio and option state and retains short text and date values
for eligible visible fields. Older captures can still supply explicit markup state.

The snapshot reply is read from Playwright's implementation object (`engine/cdp_reply.py`),
not through the async API's `CDPSession.send`. That method passes every reply through a
wrapper that rebuilds each dict and list in Python on the event loop; a CDP reply is plain
JSON, so the pass only copies it. Measured on 2026-11-18 with real Chrome at load average
3: 0.10 s for a 2.4 MB snapshot, 0.23 s for 7.9 MB, 0.72 s for 24 MB (1.3 s at load 14),
and loop stalls of up to 2.8 s in a local load run at load average 40-47, during which the
daemon answered nothing. The stalls also expired five 2 s context closes at once, and each
expiry aborts the shared Chrome with every read in it. A test against the real wrapper pins
the Playwright behaviour this relies on; without the implementation object the public
method is used.

DOMSnapshot omits styles for subtrees whose layout is deferred by
`content-visibility: auto`. Their hidden descendants are recovered with
`DOM.getNodesForSubtreeByStyle` per deferred root and `DOM.describeNode` per match. These
read-only queries are pipelined, at most 32 in flight, rather than sent one after
another: Stripe's 13 deferred roots and ~120 hidden nodes took ~360 ms sequentially and
~90 ms pipelined, with identical Markdown.

### Distill

Input: `PageSnapshot`. Output: a `ContentTree` of block and inline nodes. `mode="full"`
skips steps 3 to 7.

1. Drop non-content elements: script, style, template, noscript, svg, canvas, form
   controls, embeds. Kept: a disclosure button (`aria-expanded`) whose label is a heading's
   text (`<h4><button aria-expanded>Models</button></h4>`) or that holds a link. Swagger UI
   writes each operation's method, path link and summary inside one, so petstore.swagger.io
   read as its tag names alone, without one of its 20 operations
   (`docs-swagger-petstore`). Bare labels stay out: the eval captures hold 386 labelled
   disclosure buttons after chrome removal, on 28 pages; none holds a link, three are PMC
   section headings, and the rest are controls ("Newest", "Code", "Sponsor", "English
   (US)", "Share", like counts). Keeping every disclosure button added such words to 20
   cases. Swagger's model names are bare labels too and are not read.
   Public reads can add up to five labelled current selections before the data they
   scope in either mode. A displayed table, result list or price must be retained.
   The control must point to that data or share its local container. A collapsed
   listbox also needs a visible trigger that shows the selected option. A collapsed
   radio group can supply its checked choice when its visible disclosure names the
   panel and agrees with the group's label. A link in the filter column must point
   to the neighbouring results region. Controls in or bound to an individual
   result item stay with that item. Search fields, account forms, chrome, and fields
   without a distinct label contribute no selections.
2. Drop what is not rendered or not visible. Exception: content inside `<details>`, tab
   panels and accordions is kept, because a reader can reveal it.
   A ticket link's displayed time and a dated hours tab's time or closure are content.
   So are open times written as a group of buttons (`engine/open_times.py`): an enabled
   button whose label starts with a clock time, followed by at most four words (a seating
   area, a service, a price), when two or more stand under one parent, bare or each in a
   wrapper that shows nothing else. Each becomes a list item where it stood, in page order.
   Resy's venue page (`fw-pizzeria-north-beach`, 2026-11-26) writes each open table as
   "11:30 AM" over "Dining room"; the reading kept the headings "lunch" and "dinner" and
   none of the 14 times. A lone time button, a disabled one, a control ("Notify") and a
   longer label stay out: BBC News writes each video as a button "0:18 Robert Pattinson
   asked about...", the only clock-led buttons in 297 stored snapshots. On the 107 eval
   captures no reading changed, in either mode.
   A table of weekdays showing only today's row keeps every day (Place pages, Hours
   behind a click).
   Explicit split-price parts and accessible amounts that agree with the visible digits
   keep their decimal point. A graphical star rating can use the control's rating label.
   Repeated cards with independent title links and price, rating, address or time evidence
   are grouped as separate Markdown items in document order. Each item keeps the facts
   from its own DOM subtree and any explicit sponsorship label.
3. Score each block for boilerplate from independent signals and remove blocks over the
   threshold: landmark tags and ARIA roles (nav, banner, contentinfo, complementary,
   dialog, menu); `position: fixed|sticky`; geometry (narrow side columns, top bars,
   page-bottom regions); link density; weak class/id hints (cookie, consent, newsletter,
   share, related, breadcrumb, promo, sidebar). A class that names a part the element has
   or lacks (`with-sidebar`, `has-toc`, `no-nav`) is not a hint: docs.docker.com's API
   reference index sits in `div.reading-layout.with-sidebar`, whose operation links (link
   density 0.70) plus the "sidebar" hint removed 13,091 of the 13,336 characters in its
   `<main>` and left 19 words (`docs-docker-engine-api-v157`). A box with no size has no
   position: content in a closed `<details>` reports an empty box at the origin, which is not a side column
   (a results table of model links inside one was dropped). "cookie" and "consent"
   also count inside longer names, since consent managers name themselves that way
   (`CybotCookiebotDialog`: fixed, and 40% of an ACM page's text).
4. On a page that declares itself an article (Open Graph `og:type=article`, an
   `article:published_time`, a schema.org article type), remove the lists of other
   stories and the unmarked menus around the text (`engine/story_lists.py`). Step 3 keeps
   them: "More from...", "Most popular" and "Latest posts" carry no landmark, and each
   headline brings a teaser, so link density stays low. A story list is three or more
   teaser cards to pages of the same site, where a card is a short block that is mostly
   one headline link (set as a heading, beside a picture, or half its words). A menu is
   eight or more links into the same site that make up most of their block.
   Some blogs reprint whole posts under a recommendation heading. A heading marked
   for suggested posts followed by consecutive articles with distinct post IDs
   identifies those reprints. The first different sibling ends the run. Kept on
   purpose: a list written between the article's paragraphs or inside the container the
   site names as the article body; a digest, whose items link part of a sentence; reader
   comments; further reading that points away from the site; a short row of topic tags.
   A block that holds the page's title is never removed. The title is the `<h1>` the
   document title repeats, or else the first one: some sites set every headline of a
   module as `<h1>` (33 on one ctvnews.ca article), so an `<h1>` alone does not mark it.
   When no article text remains beside the lists, nothing is removed: the page is a
   section front. A page that does not declare itself an article (documentation, a
   forum, a repository, a listing) is not touched. Measured on Scrapinghub's 181 archived
   articles (`evals/reader-comparison/independent-articles.md`): precision 71.6% to
   77.9% with recall unchanged at 98.5%, F1 82.9% to 87.0%; 58 pages gained and none
   lost. Those pages are from 2019, so 42 of the same articles were fetched again on
   2026-11-17, one per site: 22 still served the article, and on those precision went
   from 63.3% to 69.6% with recall unchanged at 98.5%. On hearth's own 129 cases no
   score changed and 11 pages lost only such lists.
   On any page, a side list goes too (`engine/side_lists.py`): a block outside the text
   column (the deepest element holding 55% of the page's text) whose box lies wholly to
   its left or right, whose text is more than 60% link text, and whose links go to three or
   more other pages of the same site with four or more words each on average (titles, not
   labels). A Blind thread (`forum-blind-sd-tips`, 2026-11-19) kept "Most Read" and "Hot
   in Software Engineering", six cards each, every card one link to another thread: their
   column (600 of 2,540 pixels at x=1,892) carries no landmark, hint or fixed position and
   is a little too wide and too far left for step 3's narrow edge column, and the page is
   a forum, which step 4 leaves alone. After: 1,112 words to 995, every needle kept, both
   lists gone. Kept on purpose: anything inside the text column, short labels beside it
   (crates.io's category tags, which a first version without the word rule removed), links
   to other sites. On the 129 eval captures no Markdown changed; on 328 stored snapshots
   (the eval captures and the article-comparison sets) three changed, each losing only a
   list of other stories beside the article: IGN's "Recommends", CBS News's "CBS News
   24/7", IndieWire's "Must Read".
5. Choose the main container: `<main>`, `[role=main]`, a single `<article>`, or the
   densest text block by score. Use it only if it holds at least 55% of the remaining
   text; otherwise keep the whole de-chromed body. Recall is preferred over precision:
   losing a comment thread is worse than keeping a stray link.
   Before the chrome rules, pages a site appended while the reader scrolled are removed
   (`engine/appended_pages.py`). TechCrunch scrolls on from a story into the next ones,
   each a wrapper holding its own `<h1>` and `<main>`, and moves the address and title to
   the last (`news-techcrunch-k8s`). In the capture of 2026-11-16 the appended story held
   58.5% of the text and was taken as the main container: the story asked for was lost
   (0 of 10 needles, 1,968 words of another story); on 2026-11-19 the three stories split
   the text, none reached 55%, and all came back (5,041 words) under the last one's title.
   A document has one main region, so when a page has several, the first that holds a
   tenth of the page's text is the page's, and a later one goes with the wrapper it came in
   (its outermost ancestor that does not hold the first) when that wrapper has its own
   `<h1>`. Regions inside embedded frames are other documents (Medium's embeds carry a
   challenge page's `role=main`), and AP News's empty `role=main` header strip is under a
   tenth. When pages were removed, the document's title is the Open Graph title, which the
   appended pages did not change. After: 1,206 and 1,207 words, all ten needles, title
   "Four years after its release, Kubernetes has come a long way | TechCrunch". Its `<h1>`
   sits above its `<main>`, so the reading starts at the body and the headline is in the
   title line. No other eval capture changed; of 328 stored snapshots one other changed,
   digg.com's Stadia story, which lost the feed of other stories set as a second
   `role=main` section below it (1,982 words to 1,302).
   What is left can still hold two separate main regions (neither inside the other,
   both with text, the later one without a headline of its own): then none is the main
   container and the ordinary choice reads both (`distill._select_main`). This rule came
   first (2026-11-19, digg.com's story and feed, and the stored `news-techcrunch-k8s`
   capture); the removal of appended pages above now handles both of those pages before
   it, and it remains for a later region that is not another page.
6. In the selected container, match the page’s Open Graph title to a single visible
   headline and locate its enclosing prose. Outside that story, remove identifiable
   publisher controls such as news tickers, archive directories, link-heavy sidebar
   widgets, account dialogs and customer-service notices. Keep discussion, citations and
   technical examples. Ambiguous headlines leave the selection intact.
   In a photo gallery, slides and their shared controls can repeat the caption in full
   and shortened forms. Drop marked copies when the rendered image description already
   carries their text. Keep the photo, distinct captions, linked credits and rights notices.
7. On a page that declares itself an article and names the container of its text
   (`itemprop="articleBody"`, or a class or id such as `post-content`, `article-body`,
   `entry-content`), remove what follows that container in the selected content
   (`engine/article_tail.py`): related stories, author boxes, tags, share rows, sign-up
   and subscription prompts, site footers. Kept: reader comments, notes and references
   (`doc-*` roles, `footnotes`, `references`, `bibliography`), code, frames, the page's
   title, and a paywall prompt, which says the text stops short (Substack's
   `div.paywall` after the post, `article-bytebytego-caching`). The named containers
   must hold two thirds of the page's running text: snopes.com names an empty ad slot
   `post-body` between its paragraphs, which says nothing about where the story ends.
   Measured on Scrapinghub's articles split by hash into 121 development and 60 held-out
   pages (`evals/reader-comparison/independent-articles.md`): on the development pages
   none of the reference text lay after the named container; precision rose from 80.1%
   to 82.3% there and from 80.0% to 80.6% on the held-out pages, with no page losing
   recall. On hearth's own 129 cases eight pages changed, all articles and news, and no
   score changed.
8. Report `main_confidence` and warn when distillation removed most of the visible text.

### Markdown

Recognized ARIA grids retain their rows and column labels as Markdown tables. Group
headings stay attached to their subheadings. The reader drops blank checkbox rows
hidden by the current table filter on SWE-bench. A displayed
tooltip button inside a cell can carry the value or its unit, as on Anthropic's
pricing page, so the reader keeps its text. Main mode keeps
the compact numeric citation summary on a Scholar profile alongside its
publications, without the rest of the navigation rail.

Rules the emitter must satisfy (each has unit tests):

- ATX headings; minimal escaping; at most one blank line between blocks.
- Links as `[text](absolute-url)`; tracking parameters stripped; empty and `javascript:`
  links reduced to their text. A `tel:` link is reduced to its label too, so a label that
  does not show the number gets the number after it ("Call Us (510) 555-0134"): a
  plumber's only number on thumbsuprooter.com was in such a link and the reading said
  "Phone" with nothing after it (2026-11-26). An icon link with no label adds nothing.
- Items of a flex or grid row are separate boxes. When the markup puts no space between
  two inline items whose touching characters are letters, or a letter and a digit, the
  reading puts one there (`engine/inline_text.py`); never in code, never between a digit
  and a digit or a currency sign ("$" "19" stays "$19"), and not in scripts written
  without spaces. victorymed.com drew "Saturday" and "9:00 am – 5:00 pm" as two flex
  items and the reading said "Saturday9:00 am", which a question for Saturday did not
  match. Of 477 stored snapshots (the 107 eval captures, 181 archived articles, 93
  product pages and 96 follow-up captures) 62 readings changed, each only by such spaces
  ("serdev1.0.229" to "serde v1.0.229" on crates.io, "PrevioususeRef" to "Previous
  useRef" on react.dev, "ViewSpecSheet PDF" on Newegg, "tomorrowShipping" on Walmart);
  3 of the 181 articles changed, and no eval case's scores changed.
- Fenced code with the language taken from the element's class; whitespace preserved
  exactly; line-number gutters removed; fence longer than any backtick run inside. A gutter
  is named as one (`line-numbers`, `gutter`...) or is a list inside the code block whose
  items are exactly 1, 2, 3...: CSDN's `ul.pre-numbering` printed "1 2 3 4 5" after its code
  (`i18n-zh-csdn-distlock`). A code block inside a heading is inline code, since a heading
  is one line: Swagger UI's version badges are `<pre>` elements in its title, once emitted
  as fences inside the `#` line. A kept disclosure button (Distill, step 1) is one line, a
  paragraph of its own when it holds blocks: `POST [/pet](...) Add a new pet to the store`.
  A line laid out as a block (`display: block`, `flex`, `list-item`...) with no newline
  text before it starts a new line (`engine/code_lines.py`): pydantic.dev's highlighter
  draws each line as a block `<span class="line">` and the text alone ran every line
  together ("ConfigDictclass User"). An empty line block is a blank line; newline text
  already there is not doubled; `::before` boxes, positioned overlays and gutters open no
  line. A `<br>` inside code is a newline (habr.com draws code lines with them), except
  one that ends a line block, which a browser does not draw either (Slate's empty-line
  placeholder). On the eval captures this also split the run-on code of React, Stripe,
  Tailwind, FastAPI and habr.com pages into their lines; no case's scores fell.
- GFM tables keep one copy of each source cell. A column can go when every occupied slot
  belongs to the same source cell in an adjacent column. Empty columns go too. A cell
  covering several remaining columns names their one-based range. A rowspan reserves
  its column on subsequent rows. A dedicated symbol column joins its numbers when the
  cells share their vertical extent and no heading or value needs that column separately.
  Layout tables are unwrapped. Rows with no text are omitted. In a
  LaTeXML table the rows above the first rule that spans the table are the header and
  are joined per column (`BM25 / DL 19`); LaTeXML's own `<thead>` guess is not used,
  because it takes a first data row for a header.
- Nested lists, ordered-list start values, task lists, definition lists, `<details>`.
- Math: TeX recovered from MathML annotations and KaTeX/MathJax data, emitted as
  `$…$` and `$$…$$`.
- Diagrams: an agent cannot see a picture, but an SVG diagram carries its words. An inline
  `<svg>` at least 200×100 px with three or more distinct text labels becomes one
  `Diagram text: a · b · c` line where it sits; smaller or label-poor SVGs (icons, logos)
  are dropped. Text inside the SVG's `<style>` and `<script>` is not drawn and is not a
  label: Mermaid writes its theme as a `<style>` in every diagram, which led the line with
  a stylesheet on FastAPI and GitLab documentation (842 instead of 1,197 words on
  `docs-fastapi-sub-dependencies`, 5,635 instead of 6,265 on `docs-gitlab-architecture`). An inline SVG with only definitions or metadata at its top level contributes
  no diagram text, even with a full-size layout box. For `<img>` SVGs of that size, the
  page's own fetch reads the SVG it already loaded (bounded to 3 s and 12 images, through
  normal request admission) and
  the labels follow the image. Measured: the Kubernetes components diagram, previously
  absent, now yields "Kubernetes cluster · Control Plane · Node · kubelet · … · Scheduler".
- Screenshots: `screenshots=true` (CLI `--screenshots`) saves the first screen and up to 12
  visuals (figures, images, SVG, canvas, video at least 200×120 px, outermost only) as PNG
  files under `$HEARTH_HOME/shots/<time>-<url hash>/` and lists them with their captions in a
  `## Screenshots` section, for agents that can view images. Charts and dashboards that text
  cannot carry (Our World in Data's life-expectancy chart) and diagrams (Kubernetes
  components) render correctly from the hidden background window. Capture uses at most half
  of the remaining deadline. Folders older than 7 days, then the oldest beyond 500 MB, are
  removed before each capture. A read with screenshots skips the document cache, since its
  files are per read.
- Images: `images=true` (CLI `--images`) emits content images as `![alt](url)`, and an
  image with empty or missing alt text as `![](url)` (it was dropped before 2026-11-30, so a
  caller who asked for images lost every undescribed one); a 1-pixel image stays out. Otherwise
  images with descriptive alt text (three or more words) appear as `[Image: alt]`, and so
  does a figure-sized image (200×100 px or more) that is not a link, whatever its alt:
  a section whose whole body is one chart must not read as empty. Linked images of that
  size with a short alt are ad banners and logos and stay out. An `[Image: alt]` line is
  left out when its words (three or more) are already within 150 words of the image in
  the text, or an earlier image said them (`engine/image_alts.py`): a caption that repeats
  the alt, a lead photo whose alt is the headline, the same photo five times. Only nearby
  words count, so a picture keeps its line when its alt merely appears somewhere else on
  a long page; a linked image keeps its line, since the link leads to the picture
  (`math-wiki-fourier` links each figure to its File: page, `long-wiki-ww2` each flag to
  its country). On Scrapinghub's 121 development articles 34 of 169 image lines were left
  out; precision rose from 82.3% to 82.8%, and from 80.6% to 81.0% on the 60 held-out
  pages. On hearth's own cases nine pages changed, each losing only repeated image lines.
- Images off by default; when on, only images with alt text and a real size.

### Repository homepages

A GitHub repository homepage (`https://github.com/<owner>/<repo>`, with or without a
trailing slash; no query, no other tab) is a rendered page like any other, read in the
browser or over HTTP first, so it costs no API quota. The REST API was rejected for it:
a homepage needs four requests (`/repos`, `/readme`, `/contents/`, `/releases/latest`)
out of 60 an hour for the whole machine, shared with the issue, pull request and README
routes, and on 2026-11-19 another job on the same machine had left 12 of the 60. Read as
any other page, the homepage was mostly file table: pola-rs/polars was 4,148 tokens,
2,600 of them the table with a commit message and links per row, the README last and the
About box missing.

`engine/github_repo.py` builds the reading from what the page itself carries. GitHub's
code view embeds its data as JSON (`<script type="application/json"
data-target="react-app.embeddedData">`): the About box (`sidebarAboutData`: description,
website, topics, stars, forks, watchers, licence, archived, fork parent, release and tag
counts), the default branch, the commit count and the top-level tree. Two facts are only
in the markup the script draws: the latest release (a link to
`/<owner>/<repo>/releases/tag/<tag>` holding a `<relative-time datetime>`) and the time
of the last commit on the default branch (`relative-time` inside
`data-testid="latest-commit"`); the archive date is the banner's text. A plain HTTP read
has the payload but not those two, so its header gives the release and tag counts and no
last commit; it never says "none" unless the page data counts no release. The README is
the `markdown-body` article (a plain-text README is a `div.plain` inside
`SharedMarkdownContent`) taken from the page's own distilled tree, so its Markdown is
the page reading's, word for word; the payload's rendered README is used only when the
page has no such element. The reading is, in order: `# owner/repo`, the description, a
list of facts (homepage, topics, licence, stars, forks and watchers, default branch with
commit count and last commit date, latest release with its date and the release and tag
counts, archived on, fork of, mirror, template), the README (or "This repository has no
README."), then `# Files at the top level of <branch>` with the names on one line,
folders marked `/`, and one link to browse them. Nothing else from the page: navigation,
the latest-commit box, the file table's commit messages and dates, the sidebar's
contributors and languages. `Document.meta` gains `repository`, `default_branch`,
`license` and `stars`. The page is read as before when the payload is missing or does not
validate, when the payload names a README the page does not show and carries no rendered
copy, or when `mode="full"` asks for the whole page.

Measured on 2026-11-19 on 12 repositories (polars, fastapi, transformers, black, flask,
awesome, next.js, linux, nocode, atom (archived), a fork, a repository without a
README), replaying one browser capture of each through both versions: 59,866 tokens
before, 37,863 after; the README's first prose sentence moved from 1,724-26,780
characters into the page to 240-930 (fastapi's About description is that sentence, at
19); README recall against the README endpoint's file was 1.0 before and after on all
eleven with a README; About facts the API states were present 49 of 104 times before and
100 of 104 after. The four still missing are the API's `pushed_at` on four old
repositories, which is not on the page: their last commit on the default branch is older
than their last push (atom: last commit 2022-11-22, pushed 2023-01-03).

**The top level at a ref** (`/tree/<branch-or-tag>`) carries the same page data under the
folder route's name (`codeViewTreeRoute`, path `/`, with the homepage's overview), so it
reads as the homepage does, with the names under `# Files at the top level of <ref>` and the
browse link at that ref. Its commit count and last commit are the ref's (flask's tag 3.0.0
counts 5,173 commits, main 5,566), so when the ref is not the default branch they move from
the default-branch line to their own: `- Showing tag 3.0.0: 5,173 commits · last commit
2023-09-30`.

**Folder pages** (`/<owner>/<repo>/tree/<ref>/<path>`, `engine/github_tree.py`). Read as
any other page, a folder was furniture around a table: `pallets/flask/tree/main/src/flask`
was 204 words in the browser, its 21 names inside rows that repeat a commit message and an
age under "Repository navigation", "Directory actions" and "Latest commit", and 83 words
over plain HTTP, each name three times. A folder of more than 1,000 entries
(DefinitelyTyped's `types`, 8,582) came back as 1,000 table rows (112,307 characters) and
did not say the rest were left out. The folder route of the page data holds the path, the
ref (name, branch or tag, commit), the entries in the page's order with their kind, how
many there are in all (`totalCount`; the page lists at most 1,000) and the folder's README
(`readme.richText`). Where a ref ends in the URL is the page data's to say, since a ref may
hold slashes. The reading is: `# owner/repo/path`, the folder and repository and the ref
with its short commit, `# Files in <path>` with the names on one line (folders marked `/`,
at most 200 as on the homepage, then `and N more`), a line saying how many entries the page
itself left out when GitHub truncated the folder, the URL pattern for opening an entry, and
the README (the page's own `markdown-body` element, else the page data's copy) or "This
folder has no README.". `Document.meta` gains `repository`, `folder` and `ref`. The page is
read as before when the data is missing or does not validate, when it names a README the
page neither shows nor carries, and with `mode="full"`. A file page (`/blob/`) is the GitHub
adapter's (section 6): the file's own text from `raw.githubusercontent.com`.

Measured on 2026-11-19, live captures replayed through main and this design (words as
hearth counts them, characters of Markdown):

| Page | Before | After |
|---|---|---|
| flask `src/flask` (21 entries, no README) | 204 words, 5,236 chars | 47 words, 612 chars |
| uv `crates` (92 entries, README) | 1,258 words, 38,970 chars | 428 words, 6,988 chars |
| cpython `Lib` (191 entries) | 2,334 words, 77,531 chars | 217 words, 2,994 chars |
| DefinitelyTyped `types` (8,582 entries, 1,000 on the page) | 1,064 words, 112,307 chars, no notice | 245 words, 4,532 chars, 200 listed and the rest counted |
| flask `/tree/main` | 318 words, 5,682 chars | 253 words, 2,262 chars (homepage reading) |
| flask `/tree/3.0.0` | 414 words, 6,897 chars | 284 words, 2,994 chars (homepage reading) |

On the three folders under 200 entries the names line is exactly the page data's names, in
order (21, 92 and 191); the README Markdown is the page's own element, identical line for
line with the before reading on uv's `crates`. Over plain
HTTP the page data and the README element are in the markup, so the plain reading equals
the browser's (uv `crates`: identical README; flask `src/flask`: 47 words, which HTTP first
counts as thin and hands to the browser, which reads the same). The eval cases
`code-github-folder-flask` and `code-github-folder-uv-crates` pin folders at tags.

### Product pages

A readable product page starts with the facts the shop supplies, a short source line,
then its ordinary Markdown. The HTML readers use the same extraction. A schema.org
`Product` or `ProductGroup` must describe the page's main item. Evidence includes a
`WebPage.mainEntity` reference, the item's URL or a name matching the page heading or
title. On the same host, two product URLs can spell the slug differently and still end
in the same item identifier. A product's SKU can also match a whole identifier in the page
path, an item query parameter or the page's labelled SKU. A same-site canonical link or a
recognized catalog route can identify another URL for the same item. Conflicting item
selectors and distinct catalog IDs rule out an alias.
The reader also recognises scoped product microdata and product Open Graph tags.
Article, search and collection pages keep their ordinary reading. A customer review
can accompany an independently identified product. An embedded review box, a matching
card heading among several products or a price tag alone cannot establish that identity.
A list of product videos can accompany the item even in a capture with no product
declaration. A known product route then keeps its heading
and reports `product_price_missing` when there is no attributable price. If the reader
finds a Product declaration but uses the heading or another source instead, its warnings
include a fixed reason such as `product_data_unused:url_mismatch`.

The reading includes name, price with any declared currency, availability, seller, brand,
rating, written reviews, ratings count and description when supplied. A declared offer
range keeps its bounds. When sellers of the same product agree on amount, currency and
condition, the facts give the shared price once. The offer with the product's SKU takes
precedence, followed by a seller whose name matches the site's name or hostname label.
If prices differ, this offer supplies the price, seller and stock. Other sellers' bounds
are computed within each currency and condition. Availability enums appear in plain words
with the shop's original token in parentheses. Unattributed conflicting offers, distinct
variants and offers nested under an aggregate keep their individual labels. The reading
shows up to five individual offers with an omission count. A displayed current price can
supply a missing offer price. If it conflicts with a single comparable declared price,
the reading shows both and warns `product_price_mismatch`. A declared product with no attributable price
warns `product_price_missing`. The reader never adds up prices or chooses a cheapest
seller. A shop's structured availability belongs to its offer.

A shop's buy box can come before the item's heading in the document: Newegg draws its right
column, with the current price, before the item's h1 (2026-11-26), so the heading's section
held no price and the reading said "No identifiable price". When no declared offer price and
no price in the heading's section exist, the current-price element of the page's own product
price or buy box supplies the price, anywhere on the page, if it shows exactly one amount.
Other sellers' rows, related-item carousels, financing and protection plan amounts are not
read this way.

The facts never deny a price the text under them shows (`engine/text_price.py`, 2026-11-30).
Manufactum's pen and japan-messer-shop's knife declared no usable price, wrote theirs as
Europe does ("69,50 €", "386,00 EUR", which the labelled reader above does not take), and
the facts said "No identifiable price on this page" above a text showing it. When no
declared, labelled or buy-box price exists, the item's own block is read: the text after
its main heading, up to the next h1 or h2 and within 600 characters, without links, struck
prices, page chrome, `aria-hidden` copies, related-item lists and shipping costs. Exactly
one non-zero amount there is the price, printed as written with its unit or qualifier
("3 235 грн/пог.м", "ab 12,90 €"; a text of up to 40 characters holding it is printed whole)
and marked "(read from the page text)", with "page text" in the source line; nothing is
converted. Two different amounts are not chosen between. Without one, a reply whose text
shows any amount says "None in the page's product data; prices in the text below are not
verified as this item's" and keeps `product_price_missing`; only a reply whose text shows no
amount at all still says "No identifiable price on this page".

The distiller keeps the accessible price when adjacent `aria-hidden="true"` siblings draw
the same currency and digits. Separate whole and fractional spans sometimes rely on CSS
for the decimal point. Different amounts, currencies and two ordinary price spans survive.
The connected reader retains `aria-hidden` on the redacted body so the same rule applies.
Only the product parser receives the separate copy containing the offers' JSON-LD.

On catalog item pages the reader matches the purchase controls for Amazon, Walmart,
Target, AliExpress and eBay. A visible delivery or pickup message belongs to its own labelled
block. The reader preserves the page’s wording and keeps a conditional option separate.
The displayed delivery area or store is the reader's own place and is withheld (below): the
`Location` and `Store` facts say that the page chose one and show the marker. An
independently identified Amazon or Walmart item can coexist with customer-review markup. In
that case the shop’s own item supplies the product identity.
Public search pages show the same withheld location above their results, including filtered
searches, Walmart browse pages and Target category pages.

Public shopping reads expire after at most 60 seconds, including older cache rows.
Two public Amazon reads 7 minutes 16 seconds apart on November 20 showed the same
buy-box cutoff decreasing from 2 hours 19 minutes to 2 hours 12 minutes. Connected
results remain uncached. A Firecrawl result identifies the remote reader in the header.
Shopping content from a remote reader or a dated copy also carries that attribution
in the Markdown. When the page states a location, the note quotes it: Firecrawl's or the
archive's own place, not the reader's.

#### The reader's own place

A shop answers pickup, stock and delivery for a store or ZIP it chose for the reader: from
the network address on the public route, from the account's saved place through the owner's
browser. On 2026-11-26 a public Target product page said "Pickup at <store>" and "Ship to
<ZIP>" in its facts, a Walmart product page's facts carried a `Location` of city, ZIP and
store, and a Best Buy search page's filter showed a ZIP. A store's name or a ZIP near the
reader says where the reader is, and a reply goes into an agent's context, its queries and
its files. So on a catalog shop's product, listing or search page (a product route in
`connected_browser/shops.toml`, the shop's `search` path, a Walmart browse or Target category
path, or one of the shop's `listings` paths such as Best Buy's `/site/searchpage.jsp`) the
place is replaced by a neutral marker before anything reads the page
(`engine/own_place.py`), and the words around it stay:

- `[the reader's own store is withheld]` for a store: "Pickup at [the reader's own store is
  withheld]" then "Ready tomorrow", "Only 2 left at [...]", "Out of stock at [...]".
- `[the reader's own place is withheld]` for a delivery or shipping ZIP or city: "Ship to
  [the reader's own place is withheld]".
- Through the owner's browser a delivery place keeps that read's `[the account's saved
  delivery location is withheld]`.

What decides it, in order:

1. **Structure.** An element marked as a store or location widget in its id, class, data
   test id or aria-label: `places` in `connected_browser/identity.toml` (store selector, my
   store, store locator, ship to, location picker, ZIP code and the like) and each shop's
   `places` in `shops.toml` (Target's ZIP and store buttons, Walmart's intent center,
   fulfilment banner and address flyout, Home Depot's header store and ZIP buttons, Amazon's
   location block, Best Buy's "get it fast" filter). Such a widget shows the place without a
   lead, so a piece of its text that is a place (capitalised words and postal codes filling
   the piece, up to a separator or a word such as "Open" or "Update") becomes the marker;
   "How do you want your items?", "Your store" and "Select Store" stay.
2. **Words.** A line (an element of inline content, up to 100 characters) in which a lead is
   followed by a place: "Pickup at", "Pick up at", "Pickup from", "Ready ... at", "In stock
   at", "Out of stock at", "Only 2 left at", "Available at", "Your store", "My store",
   "Store:", "Check nearby stores", "Stores near", "Ship to", "Shipping to", "Deliver to",
   "Delivering to", and a promise that ends in a postal address ("arrives tomorrow to
   <city>, <ZIP>"). A place is a run of capitalised words and postal codes, with the numbers
   and small words between them ("Mall of America"); an option ("Ship to Home", "Pick up at
   Store"), a seller's domain ("Walmart.com"), a shop's or a country's name ("Shipping to
   United States") and a run of labels are not places. A sentence is read whole, as the
   identity pass reads it.
3. **Labels.** An aria-label, title or alt that names the place ("Ship to location:
   <ZIP>", "Store: <store>", "change <store> selected") is dropped.

Behind it: the product facts' `Location` and `Store` (`engine/shop_fulfillment.py`) are the
place by what they are, so one that still holds a place is replaced whole; a product call's
row keeps "Only 2 left" and gives the store as the marker (`products/rows.py`), and its note
names only the chain ("Target; the store and ZIP are not shown"); a shop's page gets no place
facts block; the static article reader leaves shop pages to the snapshot readers.

Where it runs: on the public routes in `from_snapshot` (the browser tier, HTTP first, the
served-HTML, refusal, still-loading and recovery readings, and offline evals), before the
detector, the distiller and the product and card parsers, so the reply, an `-o` file and the
cache never hold the place; a product call applies the same pass to the snapshot its cards
come from. On the owner-browser route, in the identity pass after the account's identity
(`connected_browser/identity.py`). The public reply counts what it withheld as
`own_place_withheld:N`, the owner-browser reply in `connected_browser_identity_omitted:N`; N
counts places replaced and labels dropped.

What stays: every page that is not a catalog shop's product, listing or search page, and on
such a page a place named for another reason ("Made in <city>", a seller's domain). A store
locator the caller asked for (a shop's `/sl/` page), an article naming a city, a restaurant's
address and its place facts, a job's location, an event's venue and a listing's address are
untouched. Tested each way on synthetic pages (`tests/unit/engine/test_own_place.py`,
`test_connected_identity.py`) and live on 2026-11-26 on the public route: a Target product
page's header ZIP and store buttons, its "Pickup at <store>" line and two labels became
markers (5); a Walmart product page's intent center, banner and address flyout (city, ZIP,
store and the store's street address), its two "Pickup from <store>" lines and their labels
(13); a Target search page's header and every card's "Only N left at <store>" (24); a Best
Buy search page's filter ZIP (1). A Walmart store page, a city's Wikipedia article, a
restaurant's site (its place facts keep the address), a job posting, a conference page with
its venue and a Redfin ZIP page read the same words with and without the pass (628, 12,075,
112, 1,989, 357 and 5,816). Not withheld: the place in Firecrawl's or an archived copy's
reading, which is theirs; the page's own scripts and data attributes, which stay in the
snapshot but no reader renders; shops outside `shops.toml`; a place a page states only
inside a long sentence.

When a navigation from a non-home path lands at the same site's bare root, home or
index page, Hearth ignores known tracking parameters. If the destination has no
functional query or fragment, Hearth returns `not_found` with
`home_redirect` evidence. A named shop item that merely changes its product slug remains
readable. When a product or article detail path lands on a same-site catalogue or article
index and the page title names that listing, the listing is returned with one warning
that the requested detail page was not returned. The reader compares the requested and
observed final URLs. A canonical slug change, a generic title alone, or a destination
query or fragment that could identify an item is insufficient. The landing page cannot
establish whether the item is available elsewhere. Stronger evidence of a visitor check
or login still determines its own status.

**A redirect to the site's own error page** is `not_found` (`error_redirect`), and the
evidence names the address the read was sent to. On 2026-11-30 two Caltrans pages
(`dot.ca.gov`, a Sitecore site) answered `302` to
`/Configuration/Error-Pages/Error-404-Page?item=<the requested path>`, which answered 200
with the title "Content Not Available" and 64 words (a notice and six links); the browser
and plain HTTP both returned it as `ok`, so the caller was told a gone page had been read. The rule
(`detect.error_landing`) applies when the final path differs from the requested one, the
page is short (under 350 words), and the requested path does not itself name an error page
(`/docs/http/404` is an article about the status). Then either a final path segment names
a missing page as a whole (`404`, `410`, `notfound`, `pagenotfound.aspx`,
`Error-404-Page`), or the final path names a generic error page (`error.aspx`,
`errors`) or a title part says the content is missing ("Content Not Available", "Page not
found"), and the page's text uses none of the words of the requested address's last
segment (three letters or more). A page titled "Not available" that was not redirected
stays a page, and so does a redirected one that talks about what was asked for. A cached
`ok` copy that meets the rule is read again. Both Caltrans addresses now answer
`Status: NOT_FOUND (error_redirect)` in 8.2-8.8 s of daemon time from a cold home (10.2-10.4
s for the whole command), of which 4.2-4.3 s is the look for an archived copy that every
gone page gets (Copies, section 5); before, the first answered `ok` in 4.4 s (6.5 s).

On 2026-11-19 ordinary Chrome reads of Walmart item 10450114 and Amazon item B09B8V1LZ3
returned full product pages as well as visitor checks. The Walmart milk's visible price
was $3.62. Its original Markdown omitted that price while retaining prices for other
items. The page's own Walmart state identified the canonical item, USD 3.62, its seller
and separate rating and written-review counts. The Echo Dot's page paired its item ID
with USD 44.99 and displayed $44.99 alongside a $79.99 list price. Both readings use
only data already in the document. WooCommerce's Bulbasaur declared GBP 63.00 and
Adafruit's METRO 328 declared USD 17.5000, matching their displayed £63.00 and $17.50.
Peak Design's Everyday Backpack declared USD 299.95 in JSON-LD while displaying $223.89
on sale and $279.95 regular. The reading labels the disagreement.

### Place pages

A page whose own schema.org data (JSON-LD or microdata) describes a business or a place
starts with that data's facts, then its ordinary Markdown (`engine/place_facts.py`,
`engine/place_hours.py`, `engine/place_types.py`). A place is a top-level item of type
`LocalBusiness` or any of its subtypes (`Restaurant`, `Store`, `MedicalClinic`,
`AutoRepair`, `Library`, `GovernmentOffice`...) or a civic place that publishes hours
(`Park`, `Museum`, `CityHall`...); `Organization` alone is not one. The block gives the
name and type, address, phone (or a contact point's), the week's hours in one line with
one part per distinct schedule and consecutive days as ranges ("Mon-Thu 8:00-20:00 ·
Fri-Sat 8:00-18:00 · Sun 13:00-18:00", from `openingHoursSpecification` or the
`openingHours` text), dated special hours with their dates
(`specialOpeningHoursSpecification`, or a regular entry with `validFrom`), rating with
its scale and counts as stated, price range, coordinates, departments that state their
own phone or hours (costco.com's pharmacy), and one closing line, "*Place facts from
this page's own structured data (JSON-LD).*". Times are printed as given; following
Google's structured-data guide, 00:00 to 00:00 is "closed" and 00:00 to 23:59 "24
hours". A day the data does not list is not shown, and nothing is computed. Under the
first hours shown, "Read by hearth on Thursday, 2026-11-26 (UTC)" names the weekday of
the capture: the capture time is a field of the snapshot, so the reader stays a pure
function of the page and never reads the clock. A chain's page with several places gives
the first five and a count. A product page keeps its product facts instead, and a page
whose data declares an article type (a plumber's blog post carrying the plumber's
`LocalBusiness`) is left as it was.

**A garbled block is worse than none** (second round, 2026-11-26). costco.com's older
warehouse page (`warehouse-143.html?storeId=10301`) opened with "**Place** Store", no
address, no phone, and hours of "Su; Sa; Su; Su; Sa; Su; Mon-Fri. 9:00am - 8:30pm; ...
Sun. CLOSED". Its microdata has no name (the line showed the type word), an empty
`address` beside a `location` that holds the address and phone, `<time>` elements whose
`datetime` is "Su " with the hours only in their text, and five department scopes that
hold only a name, inside accordion headers, with each department's hours and phone in
the accordion's panel, outside the scope, where microdata assigns them to the store. So:
a block is shown only for a place with a real name, never a schema type word ("Store",
"LocalBusiness"), and an address or a phone; an empty address falls back to the
`location`; a telephone that is a list of different numbers is not the place's one; a
property in a department's own section, the largest container around that department
that holds no other (`engine/place_micro.py`), belongs to the department; and a `<time>`
whose `datetime` holds no time gives its text. Hours written as text in the data ("Mon-Fri.
9:00am - 8:30pm", "Sun. CLOSED", as well as schema.org's "Mo-Fr 09:00-17:00") are read
into days and times (`engine/place_hours_text.py`). Two lists for the same days (the
store's member and non-member hours) are two schedules, "Hours" and "Hours, second list",
never one week holding both; split shifts that do not overlap share a line. A line that
is not days and times is shown under "Hours as written", on its own. Departments are
separate lines under the place, each with its name, phone and hours, at most six and a
count. That page's microdata names no place, so it now has no block; costco.com's
current page (`mountain-view-ca-143.html`) carries JSON-LD and keeps its block.

**Closures first.** The block's first lines after the name are a stated temporary or
permanent closure ("Status, as the page says"), the data's dated special hours, then
"Special hours, as the page writes them": on a page about one place, short lines under a
heading about hours, holidays, closures or today that name a holiday or a date and say
closed, open at, or a time (`engine/place_closures.py`). Under a closures or today
heading every dated line counts; under an hours heading a line must name a holiday or
start with "Today". A heading is kept in front when the line does not say on its own what
it is about ("UPCOMING CLOSURES: November 21, 26 · December 3, 9-11, 17, 24-25", "Store
hours:" and "Pharmacy hours:" over two "Today - Closed" lines). At most six lines and a
count. The reader does not decide what today is; a page's "Today" line is quoted as the
page's. Before, on Thanksgiving, sjpl.org's block gave only the regular week while the
page said "Today: Thanksgiving Holidays / Closed until 8:00am Saturday", and costco.com's
gave no "Thanksgiving Day: Closed"; both lines now come first. A news item that mentions
a holiday, under a heading about something else, is not one.

**The page's text when the data is silent.** statebirdsf.com's data has only the address,
while its footer, which the reading leaves out as site chrome, lists "HOURS", "UPCOMING
CLOSURES" and a phone link. The facts read the whole page as drawn, footer included
(`engine/place_text.py`): when the data has no hours, the lines under the page's own
"Hours" heading are added as "Hours, as the page's text writes them"; when it has no
phone and the page's `tel:` links all name one number, "Phone, from the page's link". The
closing line then says "and, where marked, its text". On a page with several places the
text speaks for none of them and is not used.

**Ratings as the page states them.** A rating is shown only as the data states it and
says so: "Rating 4.3 out of 5 · 1600 reviews (from the page's own data)", with the source
named when the data names it ("(Google, from the page's own data)"). Expertise.com's data
gave 4.91 from 260 reviews for a plumber whose text shows only Yelp 4.9 (238), Google 5.0
(20) and Angi 5.0 (1): when the page's text gives a figure for a named review site, an
aggregate whose source the data does not name is left out. Ratings the data attributes to
a review site (a `Review` whose author is an organization) are listed as "Ratings by
source"; a person's review never is. Nothing is added up or averaged.

On 2026-11-26 the local tasks' replies dropped exactly these facts on pages that carry
them: sjpl.org's King Library page answered "hours address phone closed Thanksgiving
holiday" with the holiday line alone, and its weekly hours and phone came back only on
a second, full read; its JSON-LD `Library` held all of them. Of the pages read that
day, the library, costco.com's Mountain View warehouse, Restaurant Guru's Ramen Danbo,
Vanity Fur, State Bird Provisions and Victory Medical's clinic now open with the block; CareNow's clinic page
has no structured data, and its week is only in the app's own page data
(`__NEXT_DATA__`, Sitecore fields `sundayOpen` and `sundayClose`), which no rule reads.

**Hours behind a click.** A table whose rows name three or more weekdays, with some
rows shown and some hidden, is read whole (`engine/schedule_rows.py`): Restaurant Guru
hides six of its seven opening-hours rows until a click, and the reading had an
"Opening hours" heading over "Thursday 11AM-11PM" alone. The parts the shown rows also
hide (a short day name beside the full one) stay out; hidden rows of any other table
(a filter's, a pager's) stay hidden. `<details>`, tab panels and accordions were already
kept (Distill, step 2): costco.com's pharmacy hours are in a collapsed MUI accordion
and were in the reading. None of the 107 eval captures has such a table and no eval
reading changed. On the same 477 stored snapshots no reading gained a place block, a
hidden row or an app line.

**An empty search or map app.** A store locator or map app read before anything was
searched shows a "no results" line or only its controls, and that read as an answer:
walgreens.com's 24-hour locator for Denver said "No locations within 50 miles of
"denver, co" match your search.", cvs.com's said "No result found", and a tester nearly
reported that Denver has no 24-hour pharmacy; quickmap.dot.ca.gov read as its menu and
map legend (2026-11-26). When a successful read has fewer than 200 words, a "no
results" line (no results, locations, stores, matches...) and a locator address
(`store-locator`, `storelocator`, `/find-a-`) or a visible field for a place (location,
address, ZIP, city), or fewer than 150 words, a canvas or frame covering a quarter of
the viewport and such a field, its first content line says that the page is an app that
shows results after a search is entered, that hearth entered nothing, that its quoted
"no results" line is not an answer, and where to read next (`engine/empty_app.py`). The
read stays successful with the warning `empty_search_app`. An address that already
carries a typed search (`q`, `query`, `search`...) is left as it was, since its "no
results" can be the answer, and a site-wide search box is not a field for a place.

### Job posting pages

A page that is one job posting starts with that posting's own facts, then its ordinary
Markdown (`engine/posting_facts.py`, `posting_data.py`, `posting_panel.py`,
`posting_text.py`). The block's first line is `**Job posting** <title>`, or `**Job posting,
expired** <title>`; then a status line when the posting is closed, employer, place, remote
or telework, employment type or work schedule, pay, pay scale and grade, posted, open and
valid-through dates, and one closing line naming its sources ("*Posting facts from this
page's own JSON-LD, Overview panel, text.*"). Every line is something the page states, in
this order of sources: the page's `JobPosting` data (JSON-LD or microdata); a labelled
overview panel; the head block under the posting's heading; the posting's own pay
sentences. Each line says where it came from when sources differ, and nothing is merged,
added up or estimated:

- **Pay** from the data gives its currency, bounds and unit ("USD 250,000-280,000 a
  year (the page's data; its head block agrees)" when the head block's "250K-280K
  Annually" has the same bounds); an `estimatedSalary` is "the job site's estimate", and
  so is a head-block amount the page marks as estimated. A panel's salary keeps its label
  ("$169,279 - $197,200 per year (the page's Overview: Salary)"), even beside a data value
  that states only its low end. Each sentence of the posting that states a range or a
  ceiling with a pay word is its own quoted line, and so is a pay label over an amount
  ("Annual Salary: $320,000 - $405,000 USD", Greenhouse): Expedia's page on SimplyHired
  states "The total cash range for this position in Seattle is $184,500.00 to
  $258,000.00." and, separately, "up to $295,000.00, which is the top of the range", while
  its data and its job-site chip say 184,500-295,000; all three stand apart. At most four
  sentences and a count.
- **Dates**: `datePosted` and `validThrough` as dates; with no posted date in the data, a
  head-block label ("Posted 6 Days Ago") becomes a date counted back from the read's own
  capture time, shown with the label and the read date. A panel's "Open 11/24/2026 to
  12/01/2026" gives the open and closing dates.
- **Open or expired**: a posting whose page says it expired or closed ("The job you are
  trying to view has expired.", "no longer accepting applications") in its first lines or
  head block, or whose valid-through date is before the read, says so in the block's first
  line and status line, and the read gains the warning `posting_expired` with a header note
  quoting the page.

The panel is the page's first drawn group of `<dl>` fields with at least two posting
labels (salary, pay scale and grade, work schedule, location, remote, closing date);
usajobs.gov writes each field as its own `<dl>` inside an "Overview" `<aside>`. The
reading drops that column as a side rail outside the text column (Distill, step 3), so
replies had no salary, grade or dates (2026-11-26); the panel is read from the snapshot
for the block only, and the body text of this and every other page is unchanged. Only
asked-about labels are kept: the panel's contact e-mail and a recruiter's name, phone or
e-mail never enter the block. The head block is the lines under the posting's heading up
to the first long paragraph; the posting's own part of the page ends at the first heading
about other jobs ("Similar Jobs", "More jobs at", "Our Most Similar Jobs"), so builtin.com's
three other jobs' "NNK-NNK Annually" lines never enter the block.

**What decides a posting.** One of three things: the page's data holds exactly one
`JobPosting` (the same one may be repeated in JSON-LD and microdata) whose title is the
page's `<h1>` or title, and the data declares no article type; or the address is a
posting on a board employers host their jobs on (Greenhouse `/<token>/jobs/<id>`, Lever
and Ashby `/<token>/<uuid>`, SmartRecruiters, Workday `/job/`) and its text states pay or a
closing; or the address names a job (`/job`, `/jobs`, `/careers`, `/positions`...) and the
page says the posting expired or closed. Tested as postings (2026-11-26, live): Built In
12401179, usajobs.gov 894055300 and 894157300, SimplyHired's expired RN posting and its
Expedia posting, an Anthropic posting on job-boards.greenhouse.io. Tested as not postings,
with no block: Anthropic's careers landing page (only `FAQPage` data), the Greenhouse
board's front page (no `JobPosting`), the usajobs.gov and SimplyHired search result
lists, the BLS Occupational Outlook page on software developers' pay, a recipe page
(`Recipe` data), the stored news articles of the eval set and the stored Newegg and Walmart
product pages; a synthetic page with two `JobPosting` items is a list and gets none.

**A board's front page.** When a read lands on the front page of a board that `offers`
with kind `job` and an employer reads in full (Greenhouse, Lever, SmartRecruiters:
`boards.greenhouse.io/<token>`, `job-boards.greenhouse.io/<token>`, `jobs.lever.co/<token>`,
`careers.smartrecruiters.com/<token>`) and the text read links to fewer postings than the
page says it lists ("634 jobs"), its first content line says so: "This board lists 634
jobs and the text read holds 50 of them." The read gains the warning `board_list_not_read`
(`engine/job_board_line.py`). The cached reading stops there; the daemon adds the call that
reads the whole board as the caller can make it (`daemon/documents.py`): for a session that
lists `offers`, "`offers` with kind `job` and employer `anthropic` reads the whole board
(CLI: `hearth offers job "<role>" --employer anthropic`)."; for any other caller,
"`hearth offers job "<role>" --employer anthropic` reads the whole board."; nothing when
the offer kinds are not installed. Until 2026-11-30 every caller was told to call `offers`,
also under `core`, `small` and `research`, which do not list it.
The call spells an employer as a board token, so a token that is not plain lower-case
letters and digits gets no line; Ashby is left out because a large Ashby feed passes the
reader's cap.

Measured on 526 stored snapshots (the eval captures, 181 archived articles, 93 product
pages, 96 follow-up captures, the focused-read pages and the place and posting pages read
for this work): only the six posting pages and the board's front page changed, each only
by the block or the line in front of an identical body.

### Dates

A model reading a page needs to know "as of when" to judge how fresh it is. Every HTML
read (`engine/page_dates.py`, parsing in `engine/dates.py`) records in `Document.meta`
when the page says it was published (`published_time`) and last changed
(`modified_time`), whenever the page states it in a machine-readable way. The header can
also report a date the page explicitly labels in its text.

**Sources, per field, in order of trust.** The first source that states the field decides
it; nothing is averaged.

1. JSON-LD (`<script type="application/ld+json">`): `datePublished` (else `dateCreated`)
   and `dateModified` of the page's main item. Items are found at the top level, in arrays,
   in `@graph` and under `mainEntity`; a type may be a list or prefixed (`schema:Article`).
   Article-like types (Article, NewsArticle and its kinds, BlogPosting, TechArticle,
   ScholarlyArticle, Report, SocialMediaPosting, DiscussionForumPosting, Question) are
   preferred over page types (WebPage, CollectionPage, FAQPage, QAPage, ProfilePage and the
   like); other types (WebSite, Organization, Comment, VideoObject) never count. When an
   item's `url`, `@id` or `mainEntityOfPage` names the page (its URL, final URL or
   canonical, ignoring scheme, fragment and a trailing slash), only such items count.
   Malformed JSON is ignored.
2. Meta tags, by `property`, `name` or `http-equiv`, case-insensitively. Published:
   `article:published_time`, `citation_publication_date`, `dc.date.issued`,
   `dcterms.created`, `prism.publicationdate`, `parsely-pub-date`, `sailthru.date`,
   `citation_online_date`, `dc.date`, `date`. Changed: `article:modified_time`,
   `og:updated_time`, `og:article:modified_time`, `dcterms.modified`, `last-modified`,
   `revised`. The earlier name in each list wins. `prism.publicationdate` (Nature) and
   `og:article:modified_time` (martinfowler.com) were added from the eval pages.
3. Microdata: an element with `itemprop` `datePublished` (else `dateCreated`) or
   `dateModified` (the `datetime` of a `<time>`, the `content` of anything else) that sits
   in no item or in an item of the types above, and `<time pubdate datetime>`. Any other
   `<time>` is not the page's date.

Within one source, values that cannot mean the same moment are no value, and the next
source decides: a listing states a date per entry, none of them the page's (Stack
Overflow's question list states fifteen). An embedded frame's markup is not the page's.

**Values.** ISO 8601 at the precision the source gave: `2014`, `2015-05`, `2024-05-01`,
or a timestamp to the second with the page's own offset (`2026-11-02T14:30:00+00:00`; `Z`
is written `+00:00`, fractions are dropped). A timestamp without a zone is stored without
an offset (`2026-11-12T14:05:59`, ISO 8601 local time) and never assumed to be UTC; for the
checks it may be anywhere from UTC-12 to UTC+14, and a date any instant of that day. Accepted
formats: ISO 8601 and its reduced forms, `2017/04/04` and `2015/05` (Highwire `citation_*`),
`2016 Jun 3` (PubMed), HTTP dates, Go's default format (`2026-08-16 13:47:16 +0500 +0500`,
Hugo), and JavaScript's `Date.toString()` (`Wed Jul 11 2018 04:30:17 GMT-0400 (...)`).
Other formats are ignored in metadata. The textual date labels described below also accept
English month names.

**Checks.** A date before 1990 (placeholders such as `0001-01-01` and the 1970 epoch) or
more than a day after the read is dropped, and the next source is asked. A time of change
that is certainly earlier than the publication is dropped.

**The server's `Last-Modified`.** The design first used it as the time of change when the
page states none and it is at least a day older than the read (servers that build pages on
request send "now"). On the eval captures it would have supplied the update time of 8
pages. Three docs.python.org pages carry the same second (2026-10-26 15:01:55), a site
build, so "What's New in Python 3.12" (released 2023) would have read "Updated:
2026-10-26"; ruanyifeng.com's article dated 2014-05-22 would have read "Updated:
2026-01-23" with no change shown on the page; WCAG 2.1's is five days before the date the
document states (6 May 2025); the other three (the Rust book, GitHub Next, a Lobsters
listing) state no date to compare with. Nothing in one response separates a rebuild from
an edit, so it is kept apart under its own name, `http_last_modified`, with the same
conditions (no stated change, a day old, not before the publication), and is not shown as
the page's update.

**What the caller sees.** `meta` carries the keys as above (JSON output shows them as
they are). The document header gains one line when the page states a date, days only:
`Published: 2016-03-15 · Updated: 2017-11-29`; `Updated` is left out when it is the
publication day, and there is no line when the page states neither. The day is the one in
the offset the page wrote: Ars Technica states `2015-08-26T01:00:56+00:00`, which its own
byline shows as Aug 25 in US time.

For text and Markdown, an explicit Published, Updated or Effective label near the start
can supply a date, and so can a Published, Updated or Reviewed label in the page's
closing lines (the latest of them) and a heading in the opening lines that is a date and
nothing else ("26 November 2026"). A date the page states wins over metadata that differs
from it by more than a day; metadata fills a date the page does not state. cdc.gov's
metadata said 2026-05-12 while its footer says "Updated: August 18, 2025", and an
evidence line labelled the ECB's reference rates 2026-03-23 under a "26 November 2026"
heading (2026-11-26). Re-reading the 119 eval captures offline changed no header date. The first physical page of a PDF is checked for an edition label below
its table. A title or opening declaration can state a tax, fiscal or other reporting
period. A bounded period that ends before the requested period is flagged in the header.
An effective date with no end has no expiry inferred for it. Evidence source headers
carry the same dates and flag. A successful cached read opens with its age, and each
cached evidence source gives its age on its own heading.

**Read paths.** The browser snapshot keeps `<script>` text, every attribute and the
response headers, so it needed no new capture; the browser-free reader (HTTP first and its
rescue) builds the same tree with script text as unrendered text, and both go through
`from_snapshot`. The optional public-HTML reader drops `<script>` in its own parser, so it
reads the dates from the same layout-free tree; without JSON-LD it would report Medium's
last edit as the publication (Medium's `article:published_time` is the edit time). A cached
document keeps what it was read with; one cached before this change holds the raw meta
value, which the header parses again and shows only when valid. Adapters and the video tier
write the dates their APIs give into the Markdown (arXiv's submission and update dates, a
video's upload date), not into `meta`, so they have no header line; PDF and Office reads
carry no dates.

**Measured** (2026-11-18, the 87 HTML eval captures re-read offline,
`evals/tools/page_dates_coverage.py`; main before, this design after):

| Category | Pages | Published | Changed | Either | `http_last_modified` |
|---|---|---|---|---|---|
| article | 16 | 8 → 12 | 0 → 10 | 8 → 13 | 0 |
| docs | 18 | 2 → 2 | 0 → 4 | 2 → 5 | 3 |
| forum | 2 | 1 → 1 | 0 → 0 | 1 → 1 | 1 |
| i18n | 8 | 1 → 7 | 0 → 7 | 1 → 7 | 1 |
| long | 5 | 0 → 1 | 0 → 1 | 0 → 1 | 2 |
| math | 4 | 0 → 2 | 0 → 2 | 0 → 2 | 0 |
| news | 7 | 6 → 7 | 0 → 7 | 6 → 7 | 0 |
| paper | 4 | 0 → 3 | 0 → 1 | 0 → 3 | 0 |
| spa | 5 | 0 → 1 | 0 → 1 | 0 → 1 | 1 |
| table | 4 | 0 → 3 | 0 → 3 | 0 → 3 | 0 |
| code, error, protected, wall | 14 | 0 | 0 | 0 | 0 |
| all | 87 | 18 → 39 | 0 → 36 | 18 → 43 | 8 |

Two of main's 18 publication dates were wrong: Medium's `article:published_time` is the
last edit, so the Airbnb post of 2019-04-16 read as 2026-03-27 and the Netflix post of
2011-07-19 as 2018-09-20; JSON-LD now outranks it. The values of 28 pages across ten
categories were checked against the page's own byline or footer where it shows one (23
pages) and against the stated values otherwise. Two remain that the page states but that
are not the first publication: docs.docker.com writes the last commit into
`article:published_time` (published and changed 2026-08-16), and postgresql.org writes the
documentation build of its 2026-11-12 release; main reported both too. Extraction takes
1 ms at the median and 17 ms on the largest page (56,585 nodes); the offline eval's scores
and Markdown are identical to main's on all 129 cases.

### Block detection

Evidence: HTTP status, response headers, final URL, title, visible text, DOM markers.

After specific wall and missing-page checks, a final 4xx or 5xx with a short notice is
an `error` carrying the status and, when available, the short visible message. An
otherwise unmarked 403 retains its `blocked` classification. A substantial 5xx article
can still be read with a status warning. When main text is measured, both the page and
the extraction need at least 350 words for that exception. HTTP probes can still defer
400, 405 and 415 to Chrome for negotiation.

A successful HTTP status can also carry a request validation notice. For a rendered
reading under 60 words, the complete extracted text (up to 400 characters) must open
with “Invalid” and a field name, give the received value, and state what that same
field must be. The resulting `error_page` quotes the original message. An article
mentioning an invalid value, a list of help links or a search with no matches supplies
insufficient evidence for that verdict.

A short browser-verification notice is a passable `waf_generic` block with an empty
body. A check title can accompany the verification and redirect instructions, as on
NCBI Bookshelf. A rendered page can also consist solely of the verification sentence.
A generic loading message alone still follows the loading-placeholder rule.

A site's own check page titled as one (`detect.SECURITY_TITLE`: "Security check", "Security
verification", "安全验证", and "Weryfikacja bezpieczeństwa", a Polish shop's JDM Shield)
whose text, under 80 words, says the check is running or automatic ("Checking your
connection", "This process is automatic", and the same in Polish) is that `waf_generic`
block too. On 2026-11-30 such a page was returned `ok` with 12 words ("Verified. All done.
This process is automatic and takes a few seconds."): its script solves a proof of work,
shows "Verified" for 700 ms, then posts the answer and loads the page. The settle sampler
flagged a check only by English title phrases, so the read ended on that screen. It now
also flags a page with such a title that shows under 600 characters of text, so the
existing bounded wait for a check that clears itself (`challenge_max_s`, 15 s; a glance's
2 s) applies; a check that does not clear in that time is reported as the block above.

An HTML page that rendered no text at all, with nothing else the caller asked for (no
image in the Markdown, no screenshots), is an `error` of kind `not_rendered`: "The page
rendered no text", with the loading placeholder's next step. On 2026-11-30 a shop's
product page with an empty body (its markup held only a hidden bot-check container) was
returned `ok` with 0 words. A page with a few words stays `ok` with `thin_content`; none
of the 312 stored browser snapshots has an empty screen.

An article excerpt retains its Markdown and gets `possible_paywall` in the reply header.
An explicit subscriber cutoff or a subscription offer in the restriction panel can identify
a preview even after a long opening. Below 1,000 words, Hearth also checks for a drawn
paywall container or a publisher-declared restriction paired with a blurred, teaser or
unfinished article body. The declaration can come from article-tier metadata or the
article’s JSON-LD. When only a named part is restricted, Hearth checks its class or ID
against the clipped region. A metered article can be delivered in full, and hidden
comment walls can appear on free wire stories. The page snapshot already carries the
metadata and layout needed to distinguish those cases.

Amazon returned HTTP 200 and a generic title with an instruction to continue shopping,
one visible submit button and a footer. Its 18 words previously counted as an ordinary
page. On HTTP 200 or 403 a short instruction to press, tap or click to continue, one
form with a single visible submit control, and a challenge-specific action path or
verification title establish an interactive `waf_generic` block. A normal redirect,
consent or landing form needs more than a Continue button to meet this rule. The body of
a confirmed wall is empty and the reply names `hearth unlock <url>` where available.
All 105 pre-existing stored browser snapshots kept their status and block kind when
replayed. The seven protected and four wall evals also kept their original verdicts.

A blocked read enters the existing recovery ladder. In the fake-provider CLI test an
eligible button check reached Firecrawl, returned labelled Markdown and accounted for
one simulated credit. An opt-out read returned the block. A provider echo of the same
short challenge remains blocked. Unlock runs its two verification reads with browser
recovery, browser HTTP recovery and paid fallback disabled. A real-Chrome loopback
fixture verified that a person's simulated click stored a pass and a later ordinary
read returned the protected content.

| Status | Kinds | What the caller is told |
|---|---|---|
| `blocked` | `cloudflare_challenge`, `datadome`, `perimeterx`, `akamai`, `waf_generic`, `http_401`, `http_403`, `http_429` | The site requires a human-operated browser. Do not retry. Open it in the person's own browser. |
| `login_wall` | — | The content needs an account: a short page with a sign-in title, a password field, or a 401 that shows one or names an authentication scheme (`WWW-Authenticate`). A 401 HTML page with none of these is the site's edge refusing the reader, `blocked` (`http_401`), and its next step says the page's full address, the one the site links to, may read. A service's JSON or text 401 still needs an account. |
| `consent_wall` | — | Content is withheld until a consent choice is made. |
| `not_found` | `http_404`, `http_410`, `error_page`, `home_redirect`, `error_redirect` | HTTP 404 or 410, a redirect to the site's home page or to its error page (both above, before Block detection), or a short page that only says the page was not found, whatever its HTTP status. The message must be in what was read, or the whole page must be short (under 350 words): a long page whose extraction failed is not an error page because an example error body is printed in it (`{"message": "page not found"}` in docs.docker.com's API overview). |
| `unsupported` | `pdf_no_text_layer`, `pdf_encrypted`, `binary` | Saved file path, when there is one. |
| `error` | `dns`, `tls`, `refused`, `timeout`, `error_page`, `not_rendered`, `invalid_pdf`, `parser_killed`, `pdf_page_range`, `browser_refused`, `policy_refused` | The underlying error in one line. `browser_refused` and `policy_refused` are refusals inside hearth (Chrome's own block, hearth's host policy; Browser tier), never called a network fault. For `dns` the next step says the name did not resolve and names the same address without (or with) `www.` as worth one try; no other host is asked by itself. `error_page` is a short page that only says something went wrong (Medium serves one with HTTP 200). `not_rendered` is a rendered page whose content, or whole visible text, is still only a loading placeholder when reading stops (see Settle), or that shows no text at all: its script had not drawn the page, and returning the placeholder as `ok` would read as an empty page. |
| `ok` + warnings | `thin_content`, `possible_paywall`, `distill_low_confidence`, `pdf_partial`, `pdf_time_limit`, `pdf_pages_without_text`, `pdf_ocr`, `archived_copy`, `open_copy`, `own_place_withheld:N` | Content returned with the warning on top. `own_place_withheld:N` counts the reader's own store and place a shop page stated, withheld (Product pages, The reader's own place). `archived_copy` and `open_copy` add a `Read instead:` line with the URL that was read, and a note with the capture date or the DOI (see Copies). `possible_paywall` identifies a likely subscription preview as described above. `pdf_partial` adds a line naming the pages read (or, for a read with a query, searched) and the `first_page` to continue with. `pdf_ocr` adds a line saying how many pages were read by OCR and that their text may misread characters. |

**An error screen drawn over a served page** (`engine/served_html.py`). Medium's article
`article-medium-airbnb` came back `error` (Medium's "500 Apologies, but something went
wrong on our end", 32 words, title "Medium") in that day's live run of all cases. Read on
2026-11-19 with a cold hearth home each time, three seconds apart: three reads of the
article, one of another Airbnb post on `medium.com` and one of the Netflix post on
Medium's custom domain (`netflixtechblog.com`) were all whole in the browser, and each
plain HTTP answer (hearth's own client, HTTP 200, 197-263 KB) held the article (the
browser-free reading of the Airbnb article: 3,320 words). Read in one warm home, the same
article showed the error screen once in six reads, and twice in eight in a second run. In
each such capture the document had answered HTTP 200 (a Cloudflare cache hit) and its
inline `window.__APOLLO_STATE__` script, sent with the HTML, still held the whole article
(73,398 characters), while the visible page was the screen alone: the page's own scripts
replaced the article after the response arrived. What made them do so is not visible to
the reader (no request of the page is logged). So when a rendered read is an error page by
its own words (`error`, `error_page`) although the document answered 2xx, the main
document's response, which Chrome already holds (`Response.body()`, within 3 s and the
4 MiB HTML cap), is read without a browser as HTTP first reads a plain answer (lxml, then
`from_snapshot`) and under its checks: an HTML 200 answer with no refresh, rate limit or
challenge, and an `ok` reading of 50 words or more. It is then the reply, still tier
`browser`, with `meta.html_source = "served_html"`, `meta.error_screen` (the evidence), the
warning `script_error_screen` and the header line "Chrome showed an error screen once the
page's scripts ran (...). This is the page as the server sent it, read without running its
scripts: content they draw may be missing." No second request is made. A site that is
really down sends the error in the response too, and the error stands; a page judged
missing (`not_found`) is left alone. Such a reading never counts as a browser reading in
HTTP first's comparisons. An eval capture keeps both the screen (the snapshot) and the
response, and the manifest marks it, so the offline replay reads the same response. In the
second warm run both error screens were answered this way: 3,320 words, all ten of the
case's needles, no anti-needle, its heading and link checks passed. The page's title in
that reading is the served HTML's `<title>`, which Medium sets to "Medium".

A cached reading belongs to the reader code that made it. The cache key holds a short hash of
the reader's own source (`cache.reader_epoch`, every Python file under `engine/` and the
shop catalog and widget markers it reads, `connected_browser/catalog.py`,
`identity_markers.py`, `identity.toml` and `shops.toml`, hashed once per process in about
17 ms), so an update that changes how pages are read does not answer from readings made by
the old rules: a shop page cached before the own-place rule, with the reader's store in it,
is not served. On 2026-11-26, right after an update, a library page came
back "Cached · 2 h old" without its new facts block and a store locator without its "search
app" line; with `fresh` both read correctly. Entries made by other code are left to expire.

`cf-mitigated: challenge` is the definitive Cloudflare signal. A `blocked` result is
cached for 10 minutes so a loop of retries does not hammer the site. So is a `not_found`
that is the site's own answer (HTTP 404 or 410; `cache.ttl_not_found_s`): on 2026-11-19 a
looping script asked for one missing file through the live install every 1.4 s for 19
hours, and every call was a request to the site. A page hearth only judged missing from
its text (`error_page`, served with another status) is read again each time, because that
judgement has been wrong before. A remembered failure says so in its status line
("remembered, 3 min old; fresh=true asks the site again").

A check a person can pass (`cloudflare_challenge`, `datadome`, `perimeterx`, `waf_generic`,
which is detected only from a human-verification prompt, and every `consent_wall`) gets a
next step naming `hearth unlock '<url>'`, for the agent to relay. Not a bare 403, a rate
limit, a login wall or an Akamai reference page (a refusal with nothing to pass), and not
for a host whose policy forbids retries or a reader that cannot use a pass (headless, not
macOS). The hint replaces the detector's generic advice. Advice written for one site
(Reddit's API credentials, the lasting fix there) stays first and unlock is added as the
second option. The hint is added at read time, never cached.

Successful HTML and PDF documents with fewer than 50 content units carry `thin_content`.
Each Han, Kana or Hangul character counts as one unit; other text uses whitespace-separated
words. Document word statistics use the same rule, so unspaced CJK articles are not thin.
Plain text, JSON, XML and adapters are naturally short and exempt. Warnings appear in the
rendered document header and crawl/batch indexes; thin results are not cached, nor are PDF
reads that stopped at the time limit (`pdf_time_limit`), since a later read may get further.

## 6. Adapters

An adapter is `match(url) -> bool` plus `fetch(ctx, url, options) -> Document`.

Shop pages use the HTML reader in section 5. Its Amazon and Walmart fields come from
the product document already served to the ordinary reader.

| Site | Endpoint | Output |
|---|---|---|
| Hacker News items | Algolia `items/<id>` API | Story and full comment tree |
| Stack Exchange questions | Stack Exchange API 2.3 with bodies (300 requests a day without a key) | Question, answers by score, accepted answer marked |
| GitHub | raw content for blobs, REST API for READMEs, issues and pull requests (unauthenticated); repository homepages and folder pages are rendered pages (section 5, Repository homepages) | File as fenced code, a Markdown file as the document it is (front matter fenced as YAML); issue or PR as a thread |
| Hugging Face model and dataset cards (`/<owner>/<name>`, `/datasets/<owner>/<name>`) | Hub API `api/models/<id>` or `api/datasets/<id>`, then the card's `raw/main/README.md` | Repository id; kind, task, library, last update, downloads and likes; licence, access gate, languages, base model, training datasets, tasks, size, formats, papers, parameter count and tags; the README without its front matter |
| npm packages (`npmjs.com/package/<name>`, and the registry's own `registry.npmjs.org/<name>` and `/<name>/latest`) | registry API `registry.npmjs.org/<name>/latest`, the README through jsDelivr | Release version, date, license, repository, dated weekly downloads and the project-page README |
| PyPI projects (`pypi.org/project/<name>/`, and the JSON API's own `pypi.org/pypi/<name>/json`) | JSON API `pypi.org/pypi/<name>/json` | Release version, first file upload, license, repository, optional PyPI Stats weekly count and the project-page description |
| arXiv papers (`/abs/`, `/pdf/`, `/html/`, any version) | arXiv API (Atom) for metadata; for full text, arXiv's LaTeXML HTML edition from `/abs/` and `/html/` links (the PDF when no HTML edition exists) and the PDF from `/pdf/` links; OpenAlex for citations | Title; authors, arXiv ID, dates; subjects by name, comments, journal reference; abstract, PDF, HTML, arXiv DOI and journal DOI links; author notes; abstract; "Cited by" count and the 15 most cited citing works, each line marked `Cited by:` (before the full text, so it fits the first page of output); full text with sections, TeX math (display equations as `$$` blocks with their numbers), figure captions and the paper's references |
| Reddit threads | OAuth API (`oauth.reddit.com/comments/<id>`) with an application-only token from `[adapters.reddit]` `client_id` and `client_secret` in config | Post and the full comment tree as nested Markdown with author, score and time |
| Research records | OpenAlex works and authors, arXiv search, European Patent Office Linked Data and publication XML, SEC submissions and ownership XML, Open Library editions | Dated records identify the index, edition or filing. Citation counts stay with the indexed version. Patent records distinguish filing from publication and reproduce claim 1. Ownership filings keep amendments, transaction dates, prices, quantities and transaction codes. [Routes, fields and limits](../src/hearth/engine/adapters/README.md#research-records) |
| Official public records | NWS, NHTSA, CPSC, DailyMed, PubMed, ClinicalTrials.gov, EDGAR, Treasury, BLS, Federal Register, Nasdaq quotes and earnings calendar, and the SEC insider report | A dated, identified record with selected fields, an outline and the publisher data URL. The [adapter reference](../src/hearth/engine/adapters/README.md#official-public-records) lists supported URLs, limits and attribution. |

Official readers take over the main view of a matching record. A missing API record,
including HTTP 404/410, leaves the ordinary page eligible. The Federal Register also uses
its adapter for full-page reads. Screenshots, specialized views and unrecognized filters
keep their ordinary behavior. A 429 starts the shared endpoint cooldown. If the original page is on that same host, the reader
returns the refusal immediately. An anonymous SEC, NWS or Open Library authorization refusal identifies
the optional file setting `[official_sources] contact`. Forecasts are cached for at most
five minutes and active alerts for at most thirty seconds.

For periodic SEC filings, search reads the issuer directory and the issuer's recent
submissions. An exact accession in the SEC's XBRL Assets series can confirm the fiscal
label when the calendar alone leaves it uncertain (section 10, Primary records in search).
All three reads use the same identified SEC adapter and host pacing.

**Finance records.** Twelve finance tasks run with the general tools on 2026-11-26
answered nine. A quote question took four calls and its focused replies dropped the
price and the 52-week range; "the five largest companies reporting next week" took seven
calls and ended with a stale row and no sort by market cap; "insider transactions in the
last 90 days" took eight calls, one SEC filing at a time. Each has a publisher record that
answers in one read. The Nasdaq quote page (`/market-activity/stocks/<symbol>`, `/etf/`,
`/funds-and-etfs/`) is a page of widgets the browser reads in 6 to 7 s (858 words for
MSFT, 1,149 for SPY); the page itself requests `api.nasdaq.com/api/quote/<SYMBOL>/info` and
`/summary`, which answered a plain `hearth/<version>` request in 0.2 to 1.2 s. The quote
read takes about 1.5 s because the host's ordinary one-second spacing separates the two
requests; a calendar or the SEC report reads in under half a second. The reading
keeps Nasdaq's own labels and values, leaves out a field the record lacks and names it,
and computes nothing: on 2026-11-26 (a market holiday) the summary records of COST and
MSFT carried no P/E, forward P/E or EPS entries, so those replies say so. The earnings
page requests `api.nasdaq.com/api/calendar/earnings?date=`; the reading sorts its rows
by market cap, largest first, states the record's own date and row count, and keeps the
largest rows inside the field budget (47 of 306 rows on 2026-10-29) with the count
of those left out. The SEC's issuer report at `/cgi-bin/own-disp?action=getissuer&CIK=`
is HTML (53 KB for NVIDIA's first 80 lines) served to a plain request in 0.4 s; it has
no price column, so the reading names the Form 4 listing that has prices. Its owner list
supplies each reporting owner's relationship, joined by exact name, or by the owner CIK
in a self-filed accession when the list shortens the name ("Teter Tim" for "Teter
Timothy S."). None of these requests carries the optional SEC contact. A refusal or an
unexpected payload leaves the ordinary page read in place. Quotes are cached for at most
a minute, calendars and insider reports for at most an hour.

`hearth/finance_records.py` names those addresses for a plainly financial question
(quote or valuation figures, an earnings date, a named day's or week's calendar, insider
transactions). Symbols come only from the question's own words or the SEC's ticker record
passed in by the caller. A named week returns its five weekday calendars, more than the
three addresses allowed otherwise, because three days cannot answer for a week. With only
bare capitalised tokens for symbols, a quote record needs a share-price word (stock,
shares, market cap, P/E, dividend, EPS, 52-week, quote): on the 90 real-task questions the
word "price" alone had named records for PCE, BEA, URL, LG, TV and ASIN.

`evidence` without `urls` reads them (`daemon/evidence_answer.py`; 2026-11-26): it begins
reading the named records when the call begins, lists them first, marked `[Primary source]`
and titled as the publisher's own record, and counts them toward `pages`, so web results
fill the remaining places; the search still runs. A search restricted to one site gets
none, and a question the helper names nothing for reads exactly as before (it names
nothing for any of the 90 real-task questions, nor, since the call rule of section 10,
Publisher records named by the question, for any of the 63 hard-task questions). Company
names are not resolved: no cached
copy of the SEC ticker record exists, and reading it on each call would add a request.
Asked live: insider transactions at NVDA read the SEC report first in 5.7 s, MSFT's price
and market cap the Nasdaq quote record in 2.9 s, the December 1 calendar Nasdaq's in 3.3 s.
Cut to passages like any page, the records lost what was asked: at 4,000 characters the
insider report showed its header and none of its transaction rows, and at 5,000 the quote
showed its last sale but not the market cap two lines below it, which the reply then took
from a third party. A record the call added this way (not any primary source) is shown
first and whole when its reading fits about 2,500 characters (`evidence_records.py`); a
longer one keeps its first lines, a table's header and first rows newest first as the
adapter writes them, and says how many rows it left out. The rest of the reply's room goes
to the other sources as before. Asked again: the MSFT quote record whole (market cap, and
"Not in Nasdaq's summary record: P/E ratio, forward P/E, EPS"), 4,010 characters in all
against 1,608; the NVDA report's first 13 transactions and "18 more rows of this record
left out", against none.

**Publisher records for evidence** (2026-11-26). The records section 10 (Publisher records
named by the question) reads have these views; the addresses are in
`adapters/public_records.py` and the readings in `adapters/public_views.py` unless named.

- OpenAlex author records give total citations and works beside the h-index
  (`works_count` and `cited_by_count` added to the select). "h-index and total citations"
  asks for both; the view had the h-index only.
- ClinicalTrials.gov's study search accepts `filter.geo=distance(<lat>,<lon>,<n>mi)`
  (`official_queries.studies`), the registry's own search by distance.
- openFDA drug label (`api.fda.gov/drug/label.json` with `search`,
  `sort=effective_time:desc`, `limit=1`). Read as JSON, the apixaban label was 297 KB and
  the rows view cut each section to a line, losing its NSAID warnings. The view gives the
  effective date, version, labeler and whether it is the original packager, application
  numbers, set ID and the DailyMed address of the label of record; then the twelve sections
  a label question asks about (boxed warning to overdosage, the first 1,500 characters of
  adverse reactions) as paragraphs of about 900 characters at most, each named by its
  section; then the sections it leaves out, by name. Like a patent's XML it is exempt from
  the 4,950-character field cap: 36,279 characters for apixaban. The newest apixaban label
  by effective date was a repackager's (Aphena, 2026-09-24); `openfda.is_original_packager`,
  present only on the maker's label, selects E.R. Squibb's of 2026-08-17.
- openFDA drug enforcement reports (`/drug/enforcement.json`, sorted by report date): the
  match count and the data's update date, then one line per report, newest first (report
  date, class, status, firm, product, reason, recall number), 15 shown and the rest counted.
- USGS event service (`earthquake.usgs.gov/fdsnws/event/1/query`, `format=geojson`, the
  documented time, magnitude, box, circle, `orderby` and `limit` controls). Read as JSON,
  the rows view showed 6 of 20 events in 2,500 characters with epoch-millisecond times,
  and the read went to the browser. The view gives one line per event (magnitude, UTC time,
  place, depth, review status, event link), 25 shown, and says when the query's `limit`
  may hide more. Cached for five minutes.
- ECB reference rates (`data-api.ecb.europa.eu/service/data/EXR/D.<CUR>[+<CUR>].EUR.SP00.A`,
  `format=jsondata`). The value and its date sit in different parts of the SDMX structure.
  The view gives each currency per euro with its dates, newest first, the reciprocal
  marked as computed, and the ECB's own note (2.15 pm C.E.T.) with "not a live or trading
  quote". Cached for an hour, like the recall reports.
- openFDA drug shortage reports (`/drug/shortages.json`, sorted by update date): the match
  count, then status, update date, presentation, company, availability, reason and first
  posting for each report (`adapters/public_lists.py`).
- An openFDA search that matches nothing answers HTTP 404 with `NOT_FOUND`, "No matches
  found!", and was shown as a broken request (`NOT_FOUND (http_404)`, "Review the request
  parameters"). For the label, recall and shortage records it is read as the answer:
  "openFDA has no drug shortage report matching this search", with a line to check the
  search's names before concluding no record exists. Any other 404 stays a failure.
- PubMed's search (`eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi`, `db=pubmed`,
  `retmode=json`) reads the summaries of its PMIDs (`esummary.fcgi`) in the same record and
  lists PMID, publication date, journal, title and DOI in the search's order. A failed
  summary read leaves the PMIDs.
- GitHub's latest release of a repository (`api.github.com/repos/<owner>/<repo>/releases/latest`):
  tag, name, publication date, the notes' address and their opening. The anonymous API
  quota and its cool-down apply.
- ClinicalTrials.gov's search list gives each study's phase, lead sponsor, status, last
  update and, for a search by distance, the site nearest the asked point with its city and
  status (`adapters/study_rows.py`); it accepts the registry's facets (`aggFilters`). The
  tester's rows had dropped the update date and the sites ("Fields left out to fit").
- A label's head line names its generic and brand names as labelled parts, which the
  evidence check reads; the ECB record gives the cross rate of two currencies, computed and
  marked so.
- A league's scoreboard (`site.api.espn.com/apis/site/v2/sports/<sport>/<league>/scoreboard`,
  optional `dates=YYYYMMDD`; ESPN's public JSON, no key): one line per game with the score or
  the matchup, ESPN's status ("Final", "5:40 - 1st Quarter") and the start in UTC and Eastern
  time. Read as JSON it was 270 KB, and ESPN's own page shows Pacific times without naming
  the zone. Cached for a minute (`adapters/public_now.py`, as are the next three).
- Freddie Mac's survey file (`www.freddiemac.com/pmms/docs/PMMS_history.csv`, weekly since
  1971, oldest first): the latest week first, five weeks of 30- and 15-year averages and the
  week a year earlier.
- The Fed's target-range table (`federalreserve.gov/monetarypolicy/openmarket.htm`): the
  current range, the date of its last change and the page's own "Last Update"; the range
  sat under about 3,500 characters of prose and a passage reader cut it out.
- The FOMC calendar (`.../fomccalendars.htm`): the next meeting, the last one held and the
  later ones, read from the text of the year sections; a release date ("Released November
  18, 2026") and a lone day beside a two-day meeting are not meetings.
- The Federal Register's document search (`www.federalregister.gov/api/v1/documents.json` with
  an agency, a term, a type and publication-date bounds): the count and the window, then
  date, type, title, document number, agencies and link, newest first; an empty window says
  "No document matched this search in this window" (`adapters/public_lists.py`, as is the
  next one).
- GitHub's repository search (`api.github.com/search/repositories`): owner/name,
  description and stars, as ranked.

**Federal Register full text.** The dated record gives docket identifiers, RINs and CFR
references wherever the API supplies them. Its `body_html_url` points to the document's
HTML fragment. The fragment provides standard headings, paragraphs and table cells, with
numbered and linked footnotes. The source XML uses Federal Register-specific tags for
headings, table grids and note references. The HTML can use hearth's Markdown emitter
directly after removing presentation controls and joining codified section numbers to
their titles. The record retains the official published PDF link.

The second request uses the same publisher host, document number and publication date
with the same admission, pacing, deadline and user agent as the first. The reader keeps a
successful body with the record and caches the combined Markdown. A record with no body
says that the full text was unavailable and remains eligible for a later read. An inline
read with no query gives the text length and the first headings. An identifier lookup can
answer from the record, and other queries select passages from the document with the record's
citation in front. Section numbers and offsets address the combined Markdown, and
`save_to` writes it in full.

Without Reddit credentials the adapter does not run and Reddit pages come back `blocked`
with a suggestion that names the config keys. Measured on 2026-11-14: the rendered page
shows "Prove your humanity", and `www`, `old` and `api` `.json` routes return 403 to an
honest user agent.

When an adapter's endpoint fails for a reason about the endpoint rather than the page
(any HTTP status other than 404 or 410, a timeout, a network error, or a payload the
adapter cannot parse), the router continues down the ladder (direct, then browser) within
what is left of the request deadline. An `ok` page from those tiers is returned with the
warning `site_api_unavailable`. Any other outcome returns the adapter's own failure
document, because it is the more accurate report: an anonymous API quota that ran out
(GitHub allows 60 requests an hour, Stack Exchange 300 a day) says when to retry.
Measured on 2026-11-17 with the Stack Exchange quota used up: of the question pages whose
browser read finished, 46 were read and 1 met a challenge (decision 8 expected a
challenge on all of them), and 120 more ran out of the deadline the API had already
spent, which the cool-down below prevents. A 404 or 410 from the endpoint is the site's
answer about the page; it is returned as `not_found` with no second read.

An endpoint that says it is out of quota is not asked again for a while. The engine (one
per daemon) keeps a cool-down per endpoint host, such as `api.stackexchange.com` or
`api.github.com`, started by HTTP 429; a 403 with `x-ratelimit-remaining: 0` or a
`retry-after` header (GitHub); an HTTP 400 whose JSON body names `throttle_violation`
(Stack Exchange; other 400s do not count); an adapter's own "quota exhausted" error; or
three timeouts in a row from one host with no answer between them (one slow answer on a
busy machine must not switch an API off). It lasts as long as the server says
(`retry-after`, `x-ratelimit-reset`, Stack Exchange's "more requests available in N
seconds" or `backoff`), at most one hour, otherwise ten minutes; the first request after
it asks the API again. While a host cools down, every adapter request to it fails at once
with the remembered failure and no network request, so the fallback above reads the page
and an unreadable page still reports the quota. A 404 or 410 never starts one. The key is
the endpoint host, not the page host: GitHub blobs come from `raw.githubusercontent.com`,
which has no such quota, and keep working while `api.github.com` cools down. Measured on
2026-11-17 while reading several thousand pages: with the Stack Exchange quota used up,
56 Stack Overflow pages in 15 minutes ended in `timeout`, because the adapter spent most
of the 30 s deadline (it gets up to 60%, and sleeps for the `backoff` the API asks for)
before the browser could start; every GitHub issue page also spent one refused request.

**README HTML.** READMEs open with raw HTML: a centred logo inside a link, a row of
badges, a `<p align="center">` tagline. Measured on 2026-11-19 over 26 readings (eight
PyPI and four npm packages, eleven GitHub README endpoint readings, three Hugging Face
cards), 15,944 of the characters in their first 1,500 characters were inside HTML tags
(48-90% for fastapi, httpx, typer, polars, transformers and black on PyPI), 46,407 in all.
Every reader that returns a README or a project description as Markdown (GitHub README
endpoint and Markdown files, PyPI Markdown descriptions, npm READMEs, Hugging Face cards)
passes it through one pure function, `adapters/readme_html.py`, before the shared
Markdown cleanup. HTML blocks are found by CommonMark's rules (a block tag starts one that
runs to the next blank line; a tag alone on its line starts one outside a paragraph), so
Markdown between `<div align="center">` and `</div>` lines stays Markdown; each block goes
through the page reader's own emitter, and inline tags in Markdown paragraphs become
Markdown links, emphasis and code. Fenced, indented and inline code are never touched.
With images off, an image inside a link or a heading is a badge or a logo and goes (with
the link or heading it leaves empty); any other image becomes a Markdown image, so the
rule for Markdown images decides (a figure alone on its line keeps `[Image: alt]`).
`<details>` keeps its content with the summary as a bold line; comments go. After: 96
characters in tags in the first 1,500 and 212 in all, every one a `<br>` the table
emitter writes inside a GFM table cell, as it does for rendered pages. Recall of the
original's visible words (markdown-it's rendering of the source, alt text excluded) was
at least 0.999 on every reading before and after; no word was lost. A PyPI description
typed `text/markdown` with parameters (`; charset=UTF-8; variant=GFM`) is Markdown, not
reStructuredText. reStructuredText descriptions keep their `.. raw:: html` blocks.

**A registry's API address reads as its page.** An agent asked "the latest version of torch
on PyPI" scraped `https://pypi.org/pypi/torch/json` itself. Read as a file, that document
is 895,757 characters of raw JSON whose `version` key sits after the project description:
the first 30,000 characters held no version, so the agent asked `changes` next. On the
answers eval of 2026-11-19 a `scrape` followed by `changes` answered 7 of 30 version
questions, and the eval daemon's log shows those scrapes of `pypi.org` and
`registry.npmjs.org` going through the browser tier. The package's latest-metadata address
(`pypi.org/pypi/<name>/json`, `registry.npmjs.org/<name>` and `/<name>/latest`, scoped names
too) is now the adapter's reading of that package, with `Latest version:` on its first
lines. One version's metadata (`/pypi/<name>/<version>/json`,
`registry.npmjs.org/<name>/<version>`, which library sync reads directly) is unchanged.
PyPI's project document lists every file of every release, and aiohttp's was 9,472,099
bytes (2026-11-20), over the direct reader's 5 MB cap for JSON: the adapter failed on it,
the project page fell to the browser with `site_api_unavailable` and the API address
failed outright. The PyPI endpoint is now read under a 32 MB cap (botocore 3.9 MB, numpy
3.8 MB, torch 0.9 MB the same day).
Measured with the eval's agent, system prompt and model on ten such questions (section 10,
Version questions in one call).

The `changes` tool (section 8, Package changes) reads PyPI, npm and GitHub releases through
the same `FetchContext`, so it shares this cool-down and the admission and pacing above.

Hugging Face: the rendered card keeps the licence and paper tags inside buttons, which
the reader drops as controls, and a dataset page opens with rows of its viewer (45,000
characters for a 3,500-character card). The API states them as data. The browser reads
the page instead when the API does not serve the repository (private, renamed, or a
two-part path that is not a model), when its answer is not a repository, or when the
README answers anything but 200 or 404 (a gated repository refuses its files while its
page still shows the card). A repository with no README returns its metadata. The card's
front matter is not repeated, so evaluation results recorded there (`model-index`) are
not in the output. File, commit, discussion and viewer pages are not cards and render in
the browser.

arXiv: the PDF loses math, structure and captions, so the HTML edition is read first (math
arrives as MathML with its TeX source). A `/pdf/` link asked for the PDF, so it reads the
PDF; the header still links the HTML edition. The title, author and abstract blocks LaTeXML
repeats are removed by class with nesting-aware matching; the author block's notes ("Equal
contribution") are kept, its affiliations and e-mail addresses are not. LaTeXML lays out
display equations as tables; the emitter writes each row as a `$$` block with its number as
`\tag{n}`, and writes numbers typeset as math (`$3.5$`) as plain text. Citations are optional: an
OpenAlex failure leaves them out rather than failing the paper. Semantic Scholar was
rejected because its anonymous pool answered 429 to every request on 2026-11-16. Measured:
"Attention Is All You Need" 5,664 words with 136,431 citing works in 1.7 s; PagedAttention
12,229 words in 2.4 s. Re-measured 2026-11-16 after the PDF-link and author-note fixes: the
`/abs/` link 6,471 words, the `/pdf/` link 6,554 words, every eval needle of both cases on both.

**US car sources.** The `hearth.cars` registry contains fixed provider families for retail
inventory, classifieds, enthusiast and salvage auctions, official records, history report
menus, value guides and manufacturer terms. Providers construct and validate public addresses
and project documents into field-level claims. Each claim names its publisher, locator and read
time. A VIN can join offers when its checksum passes. Auction appearances keep distinct IDs.
Platform ratings, cash asks, bids, completed sales and guide estimates carry separate fields.

Car research uses an internal original-public scope. It starts with a fresh browser context
or the single public NHTSA recall API call. The reader ends at a refusal and blocks
client-initiated replacement navigations and non-read browser methods. HTTP redirects must
stay within supported publisher forms and pass the ordinary gate. The scope bypasses cache
reuse and disables passes, connected reads, recovery transports, copies and paid reads.
The NHTSA investigation archive is the sole saved-binary input. The reader validates the
fresh publisher ZIP and calls the bounded local projection before parsing, reconciling its
case count with the model page when both exist.

## 7. Policy

Host concurrency caps and pacing apply to page navigations and direct fetches. Browser
sub-resources (scripts, styles and images) do not acquire scheduler slots: they load
as part of the page, as in a person's browser. Every sub-resource still passes
`gate.allows()`, including host deny rules; being unpaced never exempts it from policy.

Sites publish robots.txt and sitemaps for machines. During a map, these files can start
without the built-in interval or jitter, with at most two in flight per unruled host.
A matching host rule retains its full pacing. An explicitly configured default interval
or jitter still applies, including a value equal to the built-in default. Cooldowns and
service floors apply to every start. Pages, redirect destinations, inventories and bulk
jobs keep their ordinary pacing.

Every process also loads `~/.config/hearth/policy.toml`, independent of `HEARTH_HOME`.
`HEARTH_POLICY_FILE` can select another machine policy file. It contains only `[[policy]]`
tables in the same format below. An absent default file means no machine rules; an explicit
`HEARTH_POLICY_FILE` must exist. An unreadable or invalid file stops startup with its path,
table index and field, without echoing input values or unrelated settings. Hosts must be
bare hostnames or IP literals; `deny_subdomains` contains individual labels such as `api`.
Both policy-bearing files must be regular files no larger than 64 KiB. Symlinks and special
files are refused before reading, with descriptor checks protecting replacements during
open and a bounded read protecting growth. CLI commands and `doctor` report policy-file
errors on one actionable line and exit 2; home policy defaults use the same safe diagnostics.

The most specific home rule is combined with every matching machine rule. A deny in
either layer wins (including denied subdomains), the longest interval and lowest concurrency
win, and `retry_on_block = false` or `fallback = false` in either wins. Unspecified home rule values use the home
defaults before composition. A more specific home rule cannot relax a machine restriction.
Constructor/environment settings cannot replace the machine layer.

For egress, matching machine pins take precedence over the most specific home pin,
then the job default. Multiple different matching machine pins are a conflict and fail
closed; a more specific home pin cannot relax them. Each destination is evaluated,
including redirected URLs and browser subresources. A pin changes the transport, never
the URL/private-network admission rules. Fixed proxy endpoints may be explicitly local
for owned fixtures without permitting private destination addresses.

Every admission rechecks both files and reloads changes, preserving active requests and
pacing state. The recheck compares file stamps (`lstat`) directly, without the reload lock
or a thread hop: a browser page admits each subresource twice, and serializing those
checks behind one lock held script-heavy pages' requests for tens of milliseconds each.
Reads and reloads of changed files run off the event loop under the lock; an unreadable
stamp takes that path too. Daemon request validation reuses loaded settings.

Private-network admission resolves each host once for concurrent checks and reuses the
answer for 5 s. A page load checks the same few hosts hundreds of times within a second or
two (170–380 lookups per page on Vue, MDN, React, Anthropic and AWS docs before, 5–19
after). Chrome resolves independently and caches answers for up to 60 s, so a fresher
pre-check would not make the browser's own connection fresher; main-document connected
addresses are still verified from Chrome's response. Failed lookups are not reused.
Route selection (`resolve_target`) resolves afresh and checks the addresses it returns. Invalid or unreadable changes refuse admission until repaired. Health
includes a SHA-256 hash of canonically serialized effective policy: machine rules, the
home/environment/constructor rules after settings precedence, and all policy defaults.
Clients compare this hash during daemon reuse and on every service request before side
effects, including requests from long-lived clients. A long-lived client (an MCP server
lives as long as its session) computes the hash with the code it was started with, so a
settings field added to a hashed section later is left out of the hash while it holds its
default (`_LATER_FIELDS` in `config.py`, guarded by a test). Without that, an update makes
every running client take the daemon for a foreign one and stop it on each call, which took
a working install down on 2026-11-18. For the same reason a field whose default changed is
hashed as its old default while nothing sets it (`_LEGACY_DEFAULTS`):
`[browser_recovery] enabled` is true by default and hashes as the earlier `false` when
unset. An unset `enabled` and `enabled = false` therefore share a hash; a changed config
file reaches the daemon at its next admission, but a value set only in one process's
environment does not reach a daemon another process started. Health also retains loaded
file paths, absence, sizes, mtimes and content hashes. A source-identity change still replaces the daemon
so it watches the client's files for later edits, even when their current rules are equal.
A daemon that takes longer than a second to answer health is busy, not gone: the client
keeps asking for up to 12 s (29 late answers in one hour of heavy use on 2026-11-18, the
longest 17 s) and reports it as unavailable only after that; it is never replaced. `hearth doctor` reports the daemon's
loaded effective hash, file identities and counts.

**A client that outlived an update never stops a healthy daemon.** A client stops the daemon
before it starts a replacement, and a client whose code is older than the installed code
cannot judge the daemon: it disagrees for reasons that have nothing to do with the
configuration. Two rules hold it off, measured with real processes on 2026-11-18.

- *The daemon decides who may stop it* (`daemon/stopping.py`). A stop request is honoured
  when the person asked (`hearth daemon stop`), when the daemon is out of date itself (the
  installed code changed, or its policy could not be loaded), or when the client runs the
  daemon's own code and presents another fingerprint or other policy files. The client
  proves its code by sending the build that computed its fingerprint. Any other request,
  including every request of a client from before this rule, is refused with 409 and the
  daemon keeps serving; the client's own call fails. A session from before the rule with
  another fingerprint called three times: three failed calls, the same daemon process.
- *A client that holds older code lets the installed code decide* (`daemon/stale.py`). It
  notices by comparing the code it loaded at start with the files (`LOADED_BUILD`). It then
  never stops, starts or cleans up a daemon itself: a child process running the installed
  code, with the client's environment, brings the daemon up as a new client would and
  returns the fingerprint to present. The answer is remembered while the installed code
  and the client's policy files stay as they are, so the first call after an update takes
  about 7 s and the following ones 0.07 s. If the installed code gives no answer, the call
  fails with a sentence that says to reconnect hearth in that session. A session that
  outlived an update which changed the fingerprint kept working: the installed code replaced
  the outdated daemon once, and the next three calls reached the same daemon.

What stays possible: a client from before these rules that calls while no daemon is running
starts one, cannot use it and discards it, as its own child. And the health answer must keep
its fields: clients reject a field they do not know, so a new one cuts every running client
off (a test pins the list).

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

- Defaults for every host: 1 s between navigations plus up to 0.5 s jitter, 2 concurrent
  requests for single scrapes. Crawl and batch use the adaptive defaults above.
  Explicit policy defaults and effective home/machine host rules are hard caps;
  a host capped at one request never ramps above one. Their effective bulk limits
  are included in the daemon policy identity. Pacing state lives in the daemon, so
  it holds across all sessions. Bulk queue time does not consume the page's fetch
  timeout, except in an `evidence` call, whose reads end on the wall clock.
- A positive `Retry-After` on HTTP 429 pauses the exact hostname for the stated time.
  On any other status it pauses the responding address (including its query, excluding
  fragments) for the stated time. The host waits 2 seconds after one active address,
  then 4, 8, 16 and 32 seconds after two through five distinct active addresses. Two
  seconds exceeds the default 1-second interval plus up to 0.5 seconds of jitter.
  With hour-long replies and no successes, the ninth distinct address raises the delay
  to 512 seconds. The host never waits past the latest active reset in this sequence.
  HTTP 2xx with no positive `Retry-After` clears the host backoff and starts a new sequence.
  Individual address deadlines and HTTP 429 pauses still hold. Browser feedback uses
  main-document responses only. Already active requests can still finish.
  The daemon drops expired address entries on cooldown lookups or response feedback and
  keeps at most 4,096 active addresses across all hosts. If the table is full, a new
  address's wait is enforced on its hostname for the stated time so capacity pressure
  cannot cause an early retry.
  If the applicable pause reaches or exceeds the time left for a request, hearth immediately
  returns `blocked (rate_limited)` with the address or host that asked to wait, the UTC reset
  time, seconds remaining and advice to use another source or come back after the reset.
  It sends no request and stores no new page-cache entry for that refusal. An adapter can
  still use an unpaused endpoint. Shorter pauses wait at admission. A new `Retry-After`
  also wakes requests already waiting there so they can check their deadlines.
  Ordinary pacing, including a robots crawl delay, still queues normally. When host wait
  took at least 90% of a timed-out read and site work at most 10%, the next step is to
  use another source or wait for the host queue to clear.
- Single page reads use the page deadline. Evidence uses the call's remaining wall time.
  Batch pages can wait until the batch's wall-clock deadline because their page budgets
  exclude queue time. A crawl has no such batch deadline, so each page uses its own
  remaining fetch budget to decide whether to wait. Discovery files use their own read
  limits. A crawl that cannot read robots.txt ends before fetching pages. A map can
  still return links from its start page when discovery is paused.
- Existing cache and admission rules apply. An eligible document or retained table file
  can answer during a pause. Fresh reads, screenshots and explicit connected-browser
  reads follow their usual cache rules. Crawl consults robots.txt before the page cache,
  and discovery files have no document-cache lookup.
- A request marked urgent (an `evidence` call's plain request beside a render; section 10,
  Evidence for a question) starts before requests queued for the same host that are not.
  Concurrency and spacing still apply to it; it only goes first in the queue.
- Site-specific rules are user config, not repo defaults.
- Fallback is a retry and cannot relax machine policy. Its unconditional public-address
  guard applies even when `allow_private_hosts` permits ordinary fixture reads.
- Private-network guard: after DNS resolution, refuse loopback, RFC 1918, link-local and
  metadata addresses, on the first request and on main-frame redirects. `file://` is
  available from the CLI only (`--allow-local`), never through MCP.
- Crawl respects `robots.txt`. A single `scrape` is a user-directed fetch and does not.

## 8. Interfaces

Forwarding CLI commands and the MCP server send arguments and the caller's working
directory to the installed daemon. The daemon applies the tool's input model, reads
or writes files, and produces the finished reply. Rendering and filesystem output
formatting run in worker threads. The CLI prints the reply and uses the daemon's failure
flag for its exit status. Local-only CLI commands, such as an explicitly allowed
`file://` read, still run locally.

A request verifies the daemon once per attempt and uses the fingerprint from that
health check. A change between check and request receives the existing policy refusal
and triggers a verified retry. An open MCP process uses the existing installed-code
verifier to follow a daemon replacement.

### MCP tools

A dotted host or bracketed IP followed by a path (`host.example/page`) defaults to HTTPS
in MCP and CLI address arguments. The resulting URL goes through the usual admission checks.
A dotted name without a path is left alone: `notes.md`, `main.py` and `archive.zip` are file
names and registrable domains at once, and a caller who meant the file must not be handed
that site. A host with a port and no scheme is also left alone.

| Tool | Arguments | Returns |
|---|---|---|
| `scrape` | `url`, `max_chars=30000`, `offset`, `mode="main"`, `fresh=false`, `fallback=None`, `browser_recovery=None`, `browser_http=None`, `browser="auto"`, `timeout_s=None`, `save_to`, `section`, `query`, `images=false`, `screenshots=false`, `first_page=1` | Bounded header (resolved URL, title, status, provenance, dates and warnings), then Markdown, a JSON record list as one line per record (paged by record with `offset`), a large JSON object as fields by path, or an XML preview (section 8, JSON records). `query` selects passages, named JSON values, or matching rows from CSV/XLSX downloads; with a row query `offset` continues the matched rows. `save_to` with a `.json` path writes a JSON answer's exact body; `save_to` of a CSV, XLSX, zipped or gzipped data address writes all its rows, or with `query` every matched row (CSV for a `.csv` path, which MCP accepts for scrape). `browser_recovery` overrides the browser recovery setting (on by default) and `browser_http` the HTTP reading setting (off by default); `browser="auto"` permits the configured login and visitor-check fallbacks and `browser="public"` disables them; `browser="connected"` explicitly selects the uncached granted browser and requires MCP opt-in; `timeout_s` is a hard cap (CLI `--timeout`); with `section`, only that section and its breadcrumb; `first_page` reads a long PDF's window of pages from that page |
| `offers` | `kind`, `destination`, `max_price`, `sort`, `limit` (10 for listings, 5 otherwise), hotel `distance_m`, car and home `radius_mi`, home `beds`, `baths`, `features`, and the kind-specific fields below | Dated travel quotes and calendars, US car listings, one-car checks, vehicle comparisons and model records, US homes for rent, for sale and recently sold, one product's store prices or the products of a kind, and job postings. The reply names its sources, observations and gaps. |
| `mcp` (CLI) | `--tools core\|small\|research\|all` | Starts a stdio MCP connection with the selected catalog. Defaults to `[mcp] tools`, whose default is `core` (Tool sets below). |
| `setup` (CLI) | `--dry-run`, `--quick`, `--register` | Prepares the reader and optional search service, runs doctor and offers to add an agent entry. Dry run prints manual commands. |
| `doctor` (CLI) | `--quick` | Local health, tool sets of supported user-level agent registrations (and one line when the home pins a set other than the default) and live per-engine canaries. Quick mode reads the enabled engines from SearXNG without sending a search. |
| `recovery reset` (CLI) | — | Deletes idle kept recovery profiles and reports busy profiles skipped; MCP reads use the configured profile mode |
| `outline` | `url`, `mode="main"`, `fresh=false`, `section`, `first_page=1` | Header, then numbered headings with estimated token sizes (subsections included). Past 80 sections only the upper levels are listed, each with its count of hidden subsections; `section` lists one section's subtree |
| `library_add` | `url`, `limit=200`, `max_depth=3` | Crawl index of the new mirror generation, then the library summary |
| `library_search` | `query`, `site`, `limit=10` | Ranked sections: heading path, `file:first-last` lines, source URL, snippet |
| `library_list` | — | Live mirrors with root URL, pages and size, and the budget |
| `library_sync` | `dry_run=false`, `pages_each=60`, `project` | The dependency plan for the named project folder (default: the server's working directory, named in the reply), each mirror made, and the library summary |
| `batch_scrape` | `urls` (1–100), `max_chars_each=8000` (at most 30,000), `query`, `fallback=None`, `out_dir` | One outcome per URL, including completed pages at the batch deadline. The shared `query` selects passages or matching CSV/XLSX rows. `out_dir` saves whole pages and an index. The call fails (CLI exit 1) only when no URL was read; the reply names each URL that was not, with its reason (one blocked Yelp page made a batch exit 1 although the other page was read, 2026-11-26). The reply is bounded to 60,000 characters, as `batch_search`'s is (2026-11-30: 50 pages of 8,000 characters made 415,471). A batch that fits prints what it did before. One that does not opens with a line saying how many pages were shortened and that `out_dir` writes them whole, and gives the pages in order an equal part of the room still left, a page needing less keeping all of it: what one page leaves goes to the pages after it. A shortened page keeps the most text that fits its part, found by searching its text limit between one that fits and one that does not, since text is cut at paragraph and line ends and a page's length moves in steps; its paging line says where it stopped. The first version shrank the limit by the overshoot, at most eight times: on twelve docs.python.org library pages (`hearth batch-scrape --no-fallback` of asyncio, json, re, os, sys, pathlib, typing, logging, subprocess, sqlite3, datetime and collections, default 8,000 each) it stalled on such steps, and the reply was 43,837 characters, nine pages of 4,546 to 4,968, three (json, sys, collections) with no text and no note, and about 16,000 characters unused. The same command now gives 59,603 characters, every page 4,546 to 5,093 with its paging line; each of the twelve needs more than an equal part (asyncio, the shortest, 5,848), so all twelve are counted as shortened. A page whose part holds no text after its own lines may take the least text (200 characters) from the room of the pages after it while each of them keeps room for its address and status, so the caller's first pages get text first; a page left with no room keeps its address and status and the line "Its text was left out to fit this reply. Scrape this URL to read it." (100 pages of 30,000 characters: the first 74 with 729 to 735 characters, the last 26 left out, 59,581 in all). 50 pages of 8,000 characters make 59,998, each 1,168 to 1,209. With a query, the twelve pages at 30,000 each took 0.88 s to fit against 0.27 s for the unbounded reply (one rendering of os.html with a query takes 69 ms). The final reply of the streamed batch (`daemon/rendered_batch.py`) and one rebuilt by the client after a broken transfer (`batch_recovery.py`) use the same renderer. `max_chars_each` stops at 30,000, `scrape`'s default page size and the most `search` and `evidence` take |
| `search` | `query`, `max_results=10`, `time_range`, `site`, `lang`, `categories`, `scrape_top=0`, `max_chars_each=6000`, `deep=false`, `fallback=None` | Numbered results with title, URL, snippet and dates, followed by engine health. `lang` is SearXNG's language code (`uk`, `de-DE`, `all`), the same option as CLI `--lang` on `search`, `batch-search` and `evidence` (section 10, Language). Matched publisher records are marked `[Primary source]`. Raw JSON also gives each result's engine names. `scrape_top` adds passages or CSV/XLSX rows matching the search query; its reads take `fallback` as `scrape` does (None follows `[fallback.firecrawl] enabled`, `false` refuses a paid read; CLI `--fallback/--no-fallback`). With `deep`, completed reads report status and length, a matching page passage and available publication date. |
| `evidence` | `question`, `max_chars=4000` (1,000–30,000), `pages=5` (1–5), `wait_s=None` (6 s when unset; 1–30), `time_range`, `site`, `lang`, `urls` (up to five; skips the search) | Citable passages and search snippets from multiple results, strongest evidence first, within one whole-reply limit. For CSV/XLSX the question selects rows by their values and column names. Shows the read method, publication and update dates when available, and reasons for unread pages (including `enough sources` on early return). The shared `wait_s` budget starts at search completion, or at receipt of the page-read request for supplied URLs. Left unset, it may stretch for a top-three result still being read and for hearth's own pacing between supplied URLs (section 10, Waiting for the first results and Pages the caller names); a `wait_s` the caller sets is a hard limit. Supplied URLs whose readings fit the reply together are shown whole. A result listed twice is read once (section 10). In any-site mode, supplied URLs can use the connected profile. Run `hearth evidence "<question>"` from the CLI. |
| `batch_search` | `queries` (1–10), shared search options (`deep` and `fallback` included) | Ordered query sections, each with results/errors, engine health and passages for its own query, bounded to 60,000 characters |
| `map` | `url`, `search`, `limit=500`, `save_to` | A count line (found, under the asked path, listed), discovery notes (a sitemap cut at a limit, sitemaps not read, where the path's URLs came from), then up to 100 URLs inline; more as a summary by folder with a 50-URL sample, every listed URL written to a named file in `~/.hearth/out` or to a new, non-hidden `save_to` document (.md, .markdown, .txt or .json) |
| `crawl` | `url`, `out_dir`, `limit=25`, `max_depth=2`, `include`, `exclude` | Index of written files, or a job id if still running after 100 s. Without `include` the crawl keeps to the start URL's folder after redirects (`["/*"]`: the whole site), and the reply counts the same-site links it did not follow (Crawl scope, section 4) |
| `crawl_status` | `job_id` | Progress or the final index, with the same scope line |
| `changes` | `target` (also `python`, `node`, `go`, `rust`, `postgresql`, `kubernetes`, `php`, `ruby`), `since`, `max_chars=6000` (1,500-30,000) | Without `since`: the current version and its date, the previous release and its date, the source and one line naming the call that gives the notes. With `since`: header (package, current version and its date, releases since `since` and how many have notes shown, sources), the releases newest first with their GitHub release notes inside untrusted-content delimiters, what was cut to fit, and one line on what was not available. A runtime's name: its release record and where it writes its notes; see Package changes below |

**Tool definitions are kept lean.** A session pays for every tool definition on every
turn: on an agent run of 2026-11-19 a two-turn question cost about 16,800 input tokens with
hearth's tools against about 5,500 with two built-in web tools, and the definitions were
most of the difference. So the listing drops what no caller needs (`tool_schema.py`): the
`title` pydantic writes for every property and argument object, and `default: null` on
optional arguments. Both are annotations; the schema a call is validated against is
untouched. The instructions for the signed-in browser are in `scrape`'s description only
when `connected_browser.allow_mcp` is on. Together: 14,526 to 11,525 characters of
descriptions and schemas across the fourteen tools (21% less).

A second round (2026-11-30) followed one rule: a schema keeps what a model needs to form a
valid call and what a validator checks; a description sentence goes only when the same
listing already says it, when the reply that needs it says it, or when local transcripts
show it unused. For a tool built from an input model, every call the listed schema allows,
the full schema allows too; `offers` lists the union of its kinds' arguments, and a call
that does not fit its kind gets that kind's reply.

- Schemas: an argument whose default is null is listed by its type instead of
  `anyOf [type, null]` (leaving it out is the same call, and the daemon still accepts an
  explicit null); `default: false` and `default: 0` go (an option off unless set); `type`
  goes beside a string `enum`. Numeric and enum defaults, bounds, formats and types stay.
  Measured with Claude Code's `/context`, one `{"type": "string"}` argument costs about 13
  tokens, the `anyOf` with null about 12 more, a default about 7, and prose about one token
  for every 2.2 characters.
- Descriptions and instructions: what a reply says when it matters (the unlock steps,
  `Read instead`, the next PDF window, the outline's next call and hidden levels, repeated
  batch passages, primary-source marks, the library hit format, `changes` without
  `since`, a crawl's job id), what another description or the instructions already say
  (the `changes` cutoff advice, `fallback` and `deep` on the batch and search tools,
  `scrape(url, query)` for a known URL, the routing line, `save_to`/`offset`, outline,
  library_add), bounds the schema states (`1-10`, `up to five`, `1,500-30,000`), and the
  two scrape options no recorded call used (`browser_recovery`, `screenshots`: none in
  2,568 scrape calls across 272 local agent transcripts). The evidence sentence on the
  owner's browser is listed only in any-site mode, as `scrape`'s signed-in text is.
- `offers`: per-kind detail that a wrong call's reply returns (the car_check identity rule,
  the car_compare count, hotel-only `distance_m`, what each topic covers) is left to the
  reply. "Travel needs destination and start" and car_model's `topic` stay: without them a
  car_rental call put the airport in `origin` and a car_model call left out the topic.

Tokens a turn with no tool called (`fixed_cost.py`: Sonnet 5.5, Claude Code print mode,
590 tokens with no server), and the listing's characters (descriptions, schemas and
instructions):

| Set | Before (`79ed4d5`) | After | Characters before | Characters after |
|---|---:|---:|---:|---:|
| `all` (15 tools) | 7,911 | 6,052 | 15,901 | 11,275 |
| `research` (7) | 6,049 | 4,644 | 11,792 | 8,410 |
| `small` (4) | 3,519 | 2,733 | 5,929 | 4,026 |

`research` then still listed `offers`; the same day it lost it and `core` became the default
(Tool sets below). The tool set's own share fell by a quarter in each set (7,321 to 5,462, 5,459 to 4,054,
2,929 to 2,143). What remains is mostly what the rule keeps: `offers` is 1,200 to 1,300
tokens for 38 typed arguments, its enums and the per-kind lines a first call needs, and the
numeric and enum defaults cost about 7 tokens each (24 in `all`). `evals/tools/tool_calls.py` checks that a model still writes valid first
calls from the listing: 34 synthetic prompts covering every tool and every offers kind,
each call validated against the registered input models and never executed. Sonnet 5.5
wrote 31 valid first calls to the expected tool from the old listing and 33 from the new.

**Tool definitions across updates.** `tools/list` makes a read-only request for the
selected tool set. It gives a listening daemon up to 150 ms to answer and falls back to
the packaged declarations if the daemon is missing, slow or unavailable. The same
declarations serve the packaged and daemon catalogs and load without the browser or
reader engine. A tool call starts or follows the daemon through the normal lifecycle.
Tool calls pass the argument object through to the installed validator, so an added optional argument can work before a host refreshes its
copy of the catalog. The MCP spec permits a tools-list change notification. In the
pinned Python SDK, legacy change notifications go to the session and newer protocol
versions deliver changes through subscriptions. Hearth uses a short reply note when a
catalog the host already listed changes, naming the affected tools once per revision.
Refreshing the list shows the installed definitions. A host that caches definitions can
reconnect to refresh them. Code changes that keep the catalog the same add no note.

**Tool sets.** The default is lean, and the priced-offer tool is not part of it (a maintainer
decision of 2026-11-30, after an outside review and that day's measurements). `offers` is
the largest single definition (38 arguments, about 1,200 tokens). On 50 public questions of
the neutral benchmark a model answered 45 with all fifteen tools and 44 with the four of
`small` (one run moves by one), at a median of 16,574 input tokens a question against 8,262.

| Set | Tools | Tokens a turn | The set's own share |
|---|---|---:|---:|
| `core` (default) | `evidence`, `scrape`, `search`, `changes`, `batch_scrape` | 3,010 | 2,390 |
| `small` | `evidence`, `scrape`, `search`, `changes` | 2,763 | 2,143 |
| `research` | `core` and `batch_search` | 3,349 | 2,729 |
| `all` | all fifteen, `offers` included | 6,082 | 5,462 |

Tokens a turn with no tool called (`fixed_cost.py`, Sonnet 5.5, Claude Code print mode,
2026-11-30): 620 with no server in this run, 590 in the morning's run whose `all` and `small`
totals are in the table above; the shares of `all` and `small` are the same in both. `core`
is `small` and `batch_scrape`, which reads several known pages in one call for about 250
tokens. `research` was these six and `offers` until 2026-11-30: the tools called across 203
sessions in the November 23 graded panels. `outline`, `map`, `crawl`, `crawl_status`, the
four library tools and `offers` are listed only in `all`. To use `offers` over MCP, select
`all` (`hearth mcp --tools all` or `[mcp] tools = "all"`); `hearth offers` on the command
line is unchanged. On the `core` listing Sonnet 5.5 wrote a valid first call to the expected
tool for all 10 of the `evals/tool-calls` prompts whose tool `core` lists, and for 9 of them
on the `all` listing (`evidence-question` began with `search`), one run each.

Known tools outside a connection's set return a one-line error with the command for
reconnecting with all tools. A tool has the same definition in every set that lists it.

A registration selects a set with `--tools`; without it, `HEARTH_MCP__TOOLS` in its
environment, then `[mcp] tools` in the home's `config.toml`, then the default `core`
applies. Each of the four sets is a valid value in all three places. Setup writes no
`--tools`. `hearth doctor` prints the set of each user-level registration and says when the
home pins a set other than the default. A home whose file cannot be read at start lists
every tool for the session; its calls report the error. Profiles share the same daemon and
policy, and the health contract stays compatible with already-running clients.

Code from before 2026-11-30 accepts only `all` and `small` in `[mcp] tools` and defaults to
`all`. Checked by running `origin/main` at `7d3dd7aa`, as an older checkout started on a home
and as a session started on that code whose files were then replaced by this change:

- A file that says `tools = "all"`, a file with no `[mcp]` table, or no `config.toml`: an
  older checkout lists fifteen tools and its calls work. It never reads `core`.
- A session started on the older code keeps its listing and its calls work after the update,
  also once the file says `core` or `research`: its client asks the installed code
  (`daemon/stale.py`) instead of reading a value it does not know.
- A session on the older `research` set lists six tools after the update; its next reply
  names `offers` as changed, and an `offers` call is refused as outside the set.
- An older checkout started on a home whose file says `core` or `research` lists fifteen
  tools, and its calls fail (`Daemon reply failed (ValidationError)`). While older
  checkouts share a home, select those sets with `--tools` or `HEARTH_MCP__TOOLS`; `core`
  needs no pin.

Each registration starts a separate stdio server
with a fixed catalog, which follows the current MCP requirement that the list offered by
a server cannot depend on connection state. Claude Code refreshes its tool catalog on a
list-change notification. In Codex CLI 0.170.0, refreshing ordinary MCP servers on that
notification requires `features.mcp_tool_list_changed`, which defaults off. Hearth applies
a changed selection the next time the client starts the server. [MCP tools spec](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)
· [Claude Code dynamic tool updates](https://code.claude.com/docs/en/mcp#dynamic-tool-updates)
· [Codex CLI 0.170.0 feature defaults](https://github.com/openai/codex/blob/rust-v0.170.0/codex-rs/features/src/lib.rs#L1747-L1752)

On the November 23 paired run, Claude Code with Sonnet 5.5 used 6,732 input tokens for
a one-turn prompt with `all` and 4,870 with `research` (then seven tools, `offers`
included), without calling a tool. The
interleaved panels scored 87/90 and 54/63 with `all`, and 89/90 and 55/63 with `research`.
Answering input fell by 3,992 tokens per everyday question and 7,033 per hard question.
Both arms called only tools from the research set.
[Comparison runner](../evals/real-tasks/README.md#compare-web-tools)

Historical comparison of `all` and `small` on November 19:

What one turn costs, measured 2026-11-19 with the answer harness: the input tokens of a
question answered without a tool call (Sonnet, Claude Code print mode, the harness's system
prompt; three runs each, identical) minus the same with no MCP server (919 tokens):

| Server lists | `tools/list` characters | Instructions characters | Tokens a turn |
|---|---|---|---|
| All fourteen tools (default) | 11,697 | 920 | 5,731 |
| The four, full instructions (measured only) | 6,263 | 920 | 3,273 |
| The four, their own instructions (`small`) | 6,263 | 631 | 3,182 |

Characters are the compact JSON of the `tools` array and the `instructions` string as the
server sends them. The four descriptions were also searched for sentences that steer an
agent towards a tool the small set does not list: there are none (the only hits are
"library" meaning a software package in `changes`), so no description is shortened.

Measured with agents the same day: one run, the same Sonnet agent and system prompt, each
question asked of both arms in rotating order, each arm with its own fresh home; 107
questions (20 SimpleQA, 18 latest-version, 24 documentation-site, 25 named-page, 20 news),
graded with the SimpleQA rubric:

| Arm | Correct | Wrong | None | Mean turns | Mean input tokens | Median / mean s | Cost |
|---|---|---|---|---|---|---|---|
| All tools | 105 | 2 | 0 | 2.23 | 16,843 | 7.5 / 9.8 | $1.64 |
| `small` | 106 | 1 | 0 | 2.19 | 10,751 | 7.7 / 9.3 | $1.50 |

Paired: 105 questions right in both, none right with all tools and lost with the small set,
one (a SimpleQA question) right only with the small set, one wrong in both. The one-answer
difference is noise. The small set read 6,092 fewer input tokens a question on average
(median 5,098; 36% less) and cost 9% less; time did not change (paired median difference
0.0 s). Neither arm called a tool outside the four.

Long pages are read like files at an offset: `outline` costs a few hundred tokens (the
14.8k-token asyncio tasks page outlines in ~250), then `section` (a number, exact title,
`A > B` breadcrumb, title prefix or fragment) returns one section with its subsections.
Headings inside code fences are not sections (a fence closes only on a run of the same
character at least as long, as in CommonMark); link and bold syntax is removed from titles.
Sizes are characters / 4. Video transcripts outline by chapter.

**Passages for a question.** The client first checks whether the question identifies a
table row. It compares the query to the row label, column labels and local section or
caption. A form number or other row identifier takes precedence over incidental mentions
in the other cells. A selected row carries the original headers, including subordinate
column and period lines, nearby table units, and adjacent continuation rows with empty
labels. Matching removes a trailing numbered note from the row label and recognizes
common written variants such as U.S. and United States. When two tables have matching
columns and different headings or captions, distinct values for the same named row can
both fit. Equal values can appear twice when the query explicitly names both scopes.
A query that names a column and requests a count can select the displayed cohort when
the capture contains at most that many rows. A heading can identify a numeric value
when the reader put both the label and value in the first line of a Markdown table.
If the question names an unambiguous age or duration column, the reader can keep
that column with its row labels.
A specific train number can likewise narrow a wide timetable. When a question selects
a station row with several train times, adjacent station rows from the same timetable
can use spare budget. Comparison tables keep the selected field heading and every
model's value. Grouped tables keep the subheadings that identify the row, and a latest
value can use the dates across multiple year tables under the same topic. A PDF form
label and adjacent price lines can be selected together, with the PDF's page marker
and fee labels where present.
When a PDF has a two-column exception table immediately after a form's general fee,
a query naming that form and matching specific conditions can return the exception
rows with the form name and page marker. In a PDF timetable with two service numbers
and a run of station names between clock values, the same pass binds the adjacent
times to each requested station and keeps the printed service labels and page markers.
It preserves source order and makes no inference about direction or missing cells.

The same pass keeps prices with their listing items, quantities with their labelled
fields, and a dated statistical summary with the requested figures. Short definition
labels and their measures, ranges and units compete as one passage. Recurring plan
cards can return each name with its displayed price and billing period. Vehicle cards
can keep a displayed total with its model, class, location and adjacent provider.
A grid of listing cards, list items that open with a link to the item's own page and
continue with short lines such as a price, a distance and a place, returns the cards
whose titles name the most words of the question, at least two or half of a short
question, as compact records: the title link, then the card's lines joined by middle
dots. Photo captions, carousel dots, "1 of 6" counters and a link repeated on most
cards (a button) are left out, and matching cards that do not fit are counted as
omitted list items. The grid replaces a table match only
when its cards name more words of the question. A stated amount or distance counts as
answering "price" or "miles" when a focused answer is compared with other passages.
An explicit price question reserves the amount from the product facts at the start
of the source before ranking the other passages. A request for a displayed or declared
price gives that label priority. Figure captions can carry the adjacent diagram text,
and a chart that labels multiple requested percentages can take precedence over a table
with weaker matches.
It fits matched rows before adding their neighbors and counts omitted rows or items next to the
`save_to` instruction. For a large table selected by its heading, the reply can retain
link labels without their destinations unless the question asks for links, then fit
whole rows in source order.

A question that asks for a list gets the list's rows from the top. "top 10 holdings",
"5 largest banks", "list of topics and intents", "topics list", "all fees" and "Table 3"
name a table when the listed noun appears in its heading, numbered caption or column
labels; the reply is that table's first rows (the counted number, or as many as fit),
and the other facts the question asks for are matched as before. The number in a count
is not a row name: "top 10" once returned only the row numbered 10 of a holdings table
(stockanalysis.com, 2026-11-26). A numbered caption ("Table 2: ...", even when it ends
with a period or was split for size) belongs to the tables directly below it, competes
with them as one passage and is never joined to the table above as its explanation.

Cards can also be written as separate lines: a photo line, badges, then a title link and
short lines such as an address, amenities, beds, baths and a price, up to the next
photo. Such a grid is selected by the fields a question names rather than by titles:
when most cards state two values the question asks for (a price, beds, baths, an area,
a street address), the cards whose named fields no other card's fields contain come
back as compact records. "2 bedroom" is matched against the beds a card states,
including a range such as "Studio-2 beds". Words alone never select such a grid, because
forum posts and issue timelines also open with a link (zumper.com, 2026-11-26).

A question asking for shares, counts, rates, amounts or prices is not answered by a
focused extract without a single number; it goes to passage ranking instead (a topic
mapping table was returned for a question about a figure's shares, nber.org w34255).

A compact structured reply can leave budget unused once its confident matches fit.
Named rows and distinct supported values get the room first. When a summary table
matches multiple requested numeric fields, nearby prose that states another requested
quantity or period can use the remaining room. A prose passage must match at least
two query terms and supply a new nonnumeric term. When the structured selection has no
confident match or no answer row fits, the client uses passage ranking. A focused answer,
such as a table row or labelled record, also yields to ranking when another passage
covers more of the question, or when the missing terms found across passages outnumber the
terms in the extract. A sentence that merely points back to the table supplies no
competing evidence. A competing table too large for the budget can contribute individual
rows with their column headings and adjacent units or periods. If no compact answer
takes precedence, the client shows a page that fits whole. On longer pages it ranks passages
by words and quoted phrases in their bodies, including parts of identifiers. Image alt
captions are not body text: a gallery repeating a product name is never a match.
Words common across the page carry less weight. The nearest heading can support a body match
in its own section. Its credit halves after 35 words, and a heading above more than half the
blocks gives no credit. A body match at the start can receive twice its lexical score for
selection. The multiplier falls to 1.05 at 3,000 characters. A passage cannot use this
bonus to pass a higher intrinsic score covering at least 25% more weighted query evidence.

When an unlabelled plain-text fence is too large to quote with its heading, the client
ranks passages from inside it. Blank lines separate prose paragraphs. Nearby short fields can form one
header, and an internal title can carry the opening lines below it. A printed table
or list can supply a row with its header. Matching a complete numeric or alphanumeric
reference takes priority over matches on its components: the lines that hold the
reference are placed first, the room left goes to passages that answer the rest of the
question, and a passage sharing only parts of the reference is not added. A reference
prefix can also identify a passage when the complete reference is absent. Excerpts retain the original
word positions for skipped-word counts. Tagged fences stay whole.

Short related blocks compete together. Introductions stay with examples and a short
connecting sentence can join two matches. A bold or colon label and the list items
directly below it are one passage, with its opening items as the fallback when the
whole list cannot fit: ranked in pieces, the 2026 tax-bracket list showed 37% and
skipped the rest as repeats (irs.gov in an evidence reply, 2026-11-26). A run of at
least three short lines in one section, at least half of them carrying a number (days
and their hours, a list of open times, a price list), is one passage with the label line
that opens it, and a run that opens a section is named by that section's heading: the
lines themselves rarely contain a word of the question (zoomcare.com clinic hours).
Sentences, settings and code examples are not such runs. When a PDF gives each printed
line its own block, lines that leave a sentence open are read as one paragraph, past
page numbers, page markers and floating "Figure N:" captions when the next line visibly
continues the sentence; a note mark after a sentence ("issue.[1](#footnote-1)") closes it.
"Figure 9" or "Table 3" in a question is matched as a phrase, since its number alone is
too short a word to match. A number the question does not write as money does not match
a money amount ("401(k)" is not "$401"), and a one- or two-digit part of a hyphenated or
dotted name is not a term of its own ("10" of "10-Q" matched milestone 10 in a filing).
Identical rows under identical column labels in one section compete once, so copies of
one table printed per period do not repeat the same row.
A table larger than the budget competes row by row, each row under its column
headings. A row whose first cell is empty continues the labelled row above it, up to
four lines, so a row of values never competes without the name it belongs to. A unit
or period line immediately above the table travels with it even when the reader
emitted a divider between the line and the column labels.
Of those rows, only the ones naming the most words of the question compete:
a word every row shares (a column label, ".com") would otherwise make every row a match.
The next passage earns
most of its value from query terms and phrases still missing. A new section gets preference
over another mention in one already shown. The floor for weak repeats uses the original
lexical scores. After direct matches have had their turn, a prose match can use spare
budget for one adjacent paragraph in the same section, trying the following paragraph
first. It must contain a sentence outside link labels and occur only once on the page.
These context paragraphs cannot pull in further neighbors. The reply shows the passages
in page order, with their headings, skipped-word counts, and the number
of source words shown. It names up to four omitted matching sections, excludes a root
enclosing the entire outline, and points to `save_to`. Later pages in the reply refer to the
earlier URL for repeated passages. With no match on a page longer than the budget, the
reply says so and shows a map of the page within 1,500 characters: each heading with the
first sentence or line under it, or the page start when the page has fewer than two
headings. It names the next step: ask with words the page uses, read one section, or read
the page in order without a query. Before, the page start filled the whole budget (30,182
characters for a Redfin list asked about days on market). A focused reply leaves out
lines that hold only images (photo captions, Markdown images) unless the question asks for
images; a line with an image and a link keeps both. On a product page (the reader wrote
product facts for it) cut to passages, the reply opens with at most a dozen lines whatever
the question: the facts' price, availability, seller, pickup, delivery and shipping fields,
then the page's own price, stock, seller and delivery, pickup or assembly lines from the
item's part of the page (before headings such as "Similar products" or "Customers also
viewed"), each as the page words it, without other items' cards, protection plans or
financing. When the record says in stock and the page says unavailable or not available, or
the reverse, the reply says availability is stated two ways and quotes both. Before, a
question about delivery fees on Lowe's and Home Depot grill pages skipped the price, the
"THIS ITEM IS OUT OF STOCK" banner and the assembly fee. On a job posting page (the
reader wrote posting facts for it) the reply opens with those facts; when the question
asks for pay ("pay", "salary", "compensation", "range", "hourly", "how much"), dates
("posted", "closing", "deadline", "still open") or place, and the facts hold it, the reply
is the facts and then only the posting's own matching passages, within 1,000 characters,
from before its first section about other jobs (`passage_posting_facts.py`): never a map,
the page start, or another job's lines, and never a "Nothing matched" or "does not
contain" line. builtin.com's Staff Backend Engineer posting asked "pay salary range" went
from "Nothing matched the query. Showing the page start." and 1,633 of 1,647 words to 880
characters holding "USD 250,000-280,000 a year"; a Greenhouse posting asked "salary range"
to 1,050 characters with its "Annual Salary" line. Other questions read the page after the
facts as usual. The reader's own first line about what a page is (an empty app, a board
whose list is not in the text) stays at the head of a focused reply that would leave it
out, when it fits. The pair measure below did not move (56.6% at 3,000, 67.9% at 6,000,
76.6% on the 107 longer pages at 30,000, mean sizes unchanged): its stored pages carry no
posting facts. On a place page (the reader
wrote place facts for it) the reply opens with those facts whatever the question, and
the passages come from the page after them; past half the budget only the first
place's lines and the closing line are kept. A question that names hours, a day, open
or closed (`passage_hours.py`) keeps each hours list on the page whole, with the short
label above it ("Hours of Operation"), beside any focused answer and ahead of ranked
passages, while they fit in 60% of the budget: a run of short lines in one section that
name at least two days and give a time ("Monday" over "8:00AM - 8:00PM", "Saturday 9:00
am - 5:00 pm", "Closed All Day"), or a table whose rows start with days. Before,
victorymed.com answered "hours Sunday" at a small budget with "Hours of Operation" and
"[… 19 words skipped …]", and sjpl.org's holiday line was a focused answer that left out
the regular week; a day name inside that holiday line is not taken for the list, which
is matched by position. Such a question, or one that names today or a holiday, also
keeps the page's closure notices, ahead of the hours lists: a short block that says
closed, closure or closing early and names a holiday or a date ("All DMV field offices
will be closed Thursday, November 26 and Friday, November 27 in observance of
Thanksgiving Day."). On a place page the block's own closure lines already lead the
reply. An address run (a street line, a "City, ST 12345" line, a phone
line and their "Address" or "Phone" labels) within six blocks of a chosen block in the
same section comes with it: walgreens.com's store page answered a question about its
Thanksgiving hours without the address and phone under the store's name (2026-11-26).
A value and the line that dates it are one passage
(`passage_stamps.py`): a short line with a date or time and "as of", "updated" or "rate
at", or holding little else ("2 PM MST Nov 26"), binds the short value line above it,
and a short label above a bare value ("Today's AAA California Avg." over "$5.3872" over
"Price as of 11/26/26"). Before, AAA's California page kept its label and its "Price as
of" line and skipped the price between them, and Xe's kept "Mid-market rate at 21:16
UTC" and skipped the rate.

The third round (2026-11-26, nine real-task runs and a fresh-facts re-run) made a reply
keep the thing asked for, or say plainly that the page does not have it:

- **A word the question names is found or stated absent** (`passage_literal.py`). A
  question of one or two words none of which is in the text read gets one line, "Nothing
  matched the query: the text read (3,837 words) does not contain "Wicked".", and the
  page map, never the whole page; before, fandango.com and an arXiv page ("Submitted on")
  said only "Nothing matched". Names, codes and numbers of a longer question that the page
  lacks get their own line ("[private text removed]": dor.wa.gov's table
  shows its first 100 rows, and the reply had shown Auburn and Bothell without saying
  so). Words are compared without punctuation ("type 'datetime' is"), with link labels
  and image captions counted as text and addresses not. A short question's word found
  only where ranking does not look (a caption) is shown with its neighbours. A quoted
  phrase the page prints counts only as that phrase in the passages shown; a phrase the
  page never prints keeps its words, because requiring every quoted phrase lost 2.8
  points of quotes held on the public pairs longer than the budget.
- **A row by its key** (`passage_row_keys.py`). A cell keys its row when the question
  writes its words as names, codes or numbers (capitalised, all capitals, holding a
  digit, or a number after such a word) and no other row of that column holds the same
  value: Wikipedia's S&P 500 list answered eight named companies with the four whose
  ticker the question also named, and now gives all seven listed rows and says MongoDB is
  not there. "King", the county of dozens of rows, keys none. Name keys apply to tables
  of more than twelve lines; a short table still shows whole. A full date the question
  names keys a row even inside a long answer cell. Ordinary words never key a row:
  allowing them ("object" in a Python-to-JSON table, "cache" leading a cell) replaced
  whole pages and lost 1.2 to 2.8 points on the pairs. A two-column question table whose
  first question is its header row keeps the answer row with an empty first cell, and the
  header stops at a sentence-long cell (dir.ca.gov's minimum wage FAQ: 2,693 characters
  with the answer, against the whole 12,332-character page).
- **A PDF fee around its form's name** (`passage_forms.py`): the G-1055 I-140 row prints
  the paper fee above the name, "if applicable" below it, then the online fee and the
  additional fees; they now stay with the name (972 characters; before, 21,422 with the
  row inside 5,191 skipped words).
- **A table named by its subject** (`passage_subjects.py`). A question naming a table's
  subject by at least two of its heading's or caption's words (half of them, or four)
  keeps the first table under that heading with an "as of" line just above it, within
  half the budget, ahead of ranked prose; a year table is filed under the sibling heading
  above it, and a table whose own caption names something else is not kept. Before,
  investor.vanguard.com's VOO reply skipped "Expense ratio" and federalreserve.gov's open
  market reply cut the target-range table.
- **A list item and its indented lines are one passage** (`passage_units.py`):
  vaneck.com's "- Total Net Assets" kept "$56.27B" and "as of November 25, 2026", and
  agentconfs.com's events kept their names.
- **Column labels written one per line** (`passage_column_runs.py`): up to eight short
  labels followed by values that fill whole rows, each with a number, are rebuilt as a
  table before the focused rules run, and a short table whose columns the question names,
  holding most of its words, is the answer (broadway.com's section prices, 852
  characters; before, four labels and a date). Columns named by a name the question
  writes ("Kafka", "Pulsar") are compared items, not fields. A "value" that names a
  queried word and holds no number is the next label, not a field's value
  (flightaware.com's "Date / Departure / Arrival / Aircraft" had been the whole reply).
- **Event items** (`passage_listing_items.py`): a question about times, dates, prices,
  free or places on a page with three or more sibling headings each opened by a bold line
  or a line with a time or price gets each heading with that line, lines saying free or a
  price, and the page's date heading (Pike Place Market, 1,750 characters against 11,735).
  The address of a link cut for size is not read as words: a calendar link's encoded
  "November 28" had outranked the items.
- **A page that was read is never shown as nothing.** A short label or value repeated on a
  later page of a batch is that page's own: airnow.gov Salt Lake City lost "Pollutant:
  PM2.5" because Fresno had shown it, and flightaware.com UAL1 showed "0 of 655 words"
  after DAL1. A focused pick showing no words is replaced by ranked passages, and the
  reply says so.
- **Dates and age.** A page's own dates win over metadata (Dates, section 5). A reply from
  the cache gives the copy's age on its "Passages for" line, and a question asking for a
  current, latest or in-effect value from a copy over a day old says so on the first line
  and names `fresh=true`.

The fourth round (2026-11-26, an events re-run and a local re-run on the merged build)
covered small pages at small budgets, where the asked line was still dropped:

- **A list's items keep their values** (`passage_value_items.py`). When a question asks
  for a price (price, cost, fee, from, ticket), a time (time, doors, start, kickoff) or a
  date (date, when, a month or weekday), runs of short lines in one section are cut into
  items at the line shape that opens the run and recurs (a weekday, a photo, a bold
  "WEEK 1", a link label left open over several lines), each item naming one page by
  one link; month lines ("December 2026") divide the runs. Each item becomes one record,
  its lines joined by middle dots, photos left out and one link kept. The items the
  question names by words, its month or its day come first, else the first items, within
  60% of the budget and with a count of the rest. Before, at 3,000 characters: msg.com's
  calendar showed filter labels and no date or time (145 of 1,273 words);
  theticketers.com kept Doja Cat and Ryan Castro without their times; broadway.com's
  schedule dropped every "from $544.00"; 49ers.com showed 28 words. A meeting calendar
  whose rows link a statement, a press conference and minutes is not cut this way: cut
  where its shapes recur, rows lost their month.
- **Every named day keeps a passage** (`passage_named_parts.py`): a question naming two or
  more days that head sections keeps the first block and its short list under each
  heading, within half the budget (seattlerefined.com's Sunday section had been skipped).
- **A table travels with its heading.** The reader now keeps a disclosure button that
  holds a heading (Bootstrap's accordion puts `<h5>Store Hours</h5>` inside the toggle),
  and a table shown after skipped words repeats its nearest heading: exploratorium.edu's
  museum and store tables both read "| Day | Hours |", and the store's Friday hours read
  as the museum's.
- **One word count.** The passages line and the absent line state the status line's
  total, and the part shown is scaled to it ("showing about 196 of 819 words"); the
  passages line had counted Markdown, link addresses and captions included ("of 1,273").
- **Absent means absent as a reader takes it.** Before a word is stated absent, a closed
  list of its ordinary forms is looked for: weekday and month names against their
  abbreviations, singular against plural, a number with and without its thousands
  separator, "&" against "and". When only such a form is printed, its passages are ranked
  as the match (dmv.ca.gov "Nov.", urgentcarelocations.org "Sun" had been called absent).
  A question asking for a price or a clock time on a page that states none gets one line
  saying so (msg.com's Jingle Ball page has its date and no price); a table of plain
  numbers under a title naming prices states a price (the fifth round, below).
- **A booking app says so** (`engine/empty_app.py`): a page under 200 words with a control
  asking to select or choose a date, time, showtime, theater, location, seats or tickets,
  and no price or clock time, opens with a line saying it is a booking app and that
  hearth made no choice (visit.exploratorium.edu's ticketing page). Re-read offline, 984
  distinct stored snapshots raised it on that page alone. Fandango's showtimes page is not
  such an app: with `?date=` it lists theaters and their times, so a film it does not list
  is stated absent.

The fifth round (2026-11-30, a twelve-task run on official statistics) covered a long
dated table read for its newest value. EIA's weekly gasoline page
(`LeafHandler.ashx?n=PET&s=EMM_EPMR_PTE_NUS_DPG&f=W`) is one table, oldest row first from
1990, written one line per month ("2026-Nov 11/02 4.153 11/09 3.995 11/16 3.805 11/23
3.642") and closed by "Release Date: 11/24/2026" and "Next Release Date: 12/1/2026".
`scrape --no-fallback <url> --query "latest week regular gasoline price"` on main
(`75fab5b`) returned "showing 4,381 of 4,381 words", the line "The text read (4,381 words)
does not contain a price." and the page from its navigation links down (29,598
characters, 7.2 s); the task agent's 3,500-character read held 1990, a query naming
"2026-Nov 2026-Oct" matched those months in every year, and only `offset=27300` reached
the answer (five calls). Now the same command returns 1,386 characters in one call (8.6 s,
both in a fresh home with Chrome starting): the title and column lines, the newest six
rows, the two release lines, "These are the newest 6 of 436 dated rows; the table runs
oldest first." and "430 table rows omitted.", and no absent line.

- **The newest rows of a dated table** (`passage_latest_rows.py`). A question asking for
  the latest value ("latest", "most recent", "newest", "current", "last", "this week",
  "this month", "this quarter", "this year") gets the six rows with the newest dates, at
  whichever end the table keeps them, under the up to three short title and column lines
  directly above the rows, with the page's own release or update lines ("Release Date",
  "Next Release Date", "Current release", "Last updated", "Last modified"; the four
  nearest the table) and one line saying these are the newest rows of N. At a small
  budget older rows go first, then the release lines, then the title lines. A question
  that names a year or a date is not a latest question (a named period wins, as in Dates),
  nor are "current dollars", a current account, the Current Population Survey or a last
  name. The answer is the reply, as a table row is; the rest of the page is one `save_to`
  away.
- **What a dated table is** (`passage_row_dates.py`). At least twelve rows in one place,
  more than a short table that shows whole: the rows of one Markdown table (three
  quarters of them, so a total row does not stop it) or consecutive one-line paragraphs
  of at most 300 characters in one section, each opening with a date written so it cannot
  be misread (an ISO date or month, "2026-Nov", "11/23/2026", "Nov 23, 2026", "November
  2026", "Q3 2026", a bare year), all in date order, oldest or newest first. The table's
  title and column lines and headings must share two of the question's other words (all
  of them when it has fewer): a changelog under "Date | Change" does not answer "current
  return policy". Not a dated table: a few dates in prose (not rows, not twelve in a run),
  rows out of date order, a date in a row's last cell. Of the 442 development pairs, one
  page holds such a table (Wikipedia's learning-to-rank algorithms by year), and none of
  their 1,326 replies at three budgets changed; the 44 stored focused-read cases give the
  same replies as on main (39 pass; the same five fail on main for reply size).
- **A full date written another way.** "regular gasoline price in the week of
  10/19/2026" on the same page returned the whole page and "does not contain "10/19/2026"
  and a price." on main; it now returns the "2026-Oct ... 10/19 4.284 ..." row with the
  title and column lines and "The row holding 10/19/2026, of 436 dated rows.", and the
  date is not stated absent. It is not a latest question. A date the page prints as asked
  stays with the row keys, which already find its row; a date no row prints is still
  stated absent.
- **A table of prices without a currency sign** (`passage_literal.py`). The line "does not
  contain a price" checks for a currency amount, a worded price or "free", and was said of
  that page of prices. It is no longer said when three consecutive lines hold a plain
  number (a decimal, or a number cell of a Markdown table) under a title, column or
  heading that names prices or money (price, cost, fee, fare, dollars, cents, USD, euros,
  $, €, £, ¥). What it was built for stays: msg.com's page with a date and no number, a
  rate table whose columns name no price, a ticket heading over a date.

BLS's Employment Situation summary (`--query "unemployment rate"`) and BEA's GDP page
(`--query "real GDP annual rate latest quarter"`: its quarter table has two rows) give the
same replies as on main, from the same stored copy and from a live read.

The sixth round (2026-11-30, a sweep of forty calls in eleven languages) covered questions
written in a script without spaces between words. `scrape --no-fallback
"https://bj.bendibao.com/zffw/201944/258719.shtm" --query "办理地点 地址 自助机"` returned
"showing 4,594 of 4,594 words" and the page from its navigation links down, and the
Japanese `--query "価格、在庫、送料、ペン先"` on pen-house.net's fountain-pen list (6,068
words, 33,526 characters; 価格 is on it 200 times, 送料 once, ペン先 three times, 在庫 not
at all) said "Nothing matched the query". Two causes, both measured on stored readings:
every query term needed a word boundary, so "地址" in "大厅地址" or "料金" in "料金相場" did
not match and only words standing alone between punctuation did; and the Chinese page,
4,712 Han characters and 13,080 of link addresses and other ASCII (17,830 characters),
fitted the 30,000-character budget, so it was returned whole.

- **Words inside a run of letters** (`passage_ranking.py`, `passage_literal.py`). A word
  of a script written without spaces matches without a word boundary, a word of a spaced
  script keeps its boundary, and a vowel sign is part of a Hindi word ("कर" is not a word
  of "करें"; `[^\W_]+` had cut "पासपोर्ट" at its vowel signs). Character pairs that are
  everywhere on a page weigh little, as a common English word does.
- **How long a page is** (`passage_budget.reading_size`). Whether a page fits the budget
  counts a Han or Kana character as one word, the status line's unit
  (`engine/content.py`), at six characters, the length of an English word with its space
  (this document's prose: 537,547 characters, 89,229 words). The budget itself stays in
  characters.
- **A heading that names the question** (`passage_headed.py`). A word of such a question
  that is a heading's, and is on at most a quarter of the page's blocks, keeps the text
  directly under that heading, up to 1,200 characters and half the budget: the text of a
  section rarely repeats its heading there ("## 办理地点" over the two offices). In
  English a section's own sentences carry the question's words, so this applies to words
  of scripts without spaces only.
- **Word counts** (`engine/content.word_count`) count a Chinese, Japanese or Korean
  character as one word, as the status line does, so a reply's "showing about N of M
  words" and "[… N words skipped …]" agree with it, and the "Passages for" line says so.
  Text without those characters gives exactly `len(text.split())`.

Measured with the reader on this branch: the Chinese command returns 3,198 characters
("showing about 858 of 4,593 words"), with the section under "## 办理地点" and its offices,
and no navigation link before it. The Japanese aircon page (`--query "ガス補充 料金 円"`,
910 words, under the budget) still shows whole, with the row "冷媒ガス補充（R32） |
20,000円〜". pen-house.net's question now matches: 12,164 characters, 98 products with
their list and sale prices, after the page's header row and the category links that
contain "ペン". Japanese Wikipedia's 東京スカイツリー (196,284 characters, `--query
"高さ 634 メートル"`) and Korean Wikipedia's 서울특별시 (323,844 characters, `--query
"서울 면적 제곱킬로미터"`) narrow to about 30,000 characters each, with "| 高さ | 634ｍ |"
and "| 면적 | 605.25 |" among the first rows. English Wikipedia's Heat pump (115,701
characters, no CJK character, `--query "coefficient of performance heat pump
efficiency"`) gives a reply identical to main's from one stored reading; an English page
quoting Japanese names (Tokyo Skytree) selects the same passages and counts its Japanese
characters as words.

Questions to `evidence` read words the same way (`evidence_query.words`: vowel signs
kept, a script without spaces in character pairs), and a page's word total uses the
passage unit, so a Chinese page no longer reported a negative count of omitted words.
On the sweep's three questions, from one set of search results and page readings rendered
by both versions: "東京 エアコン 修理 料金 相場" now quotes yen amounts ("基本料金8,800円〜",
"19,000円", "20,000円"; main quoted none); "दिल्ली में पासपोर्ट नवीनीकरण कैसे करें" leads
with passportquery.com ("# पासपोर्ट ऑनलाइन नवीकरण कैसे करें ?") instead of the wikiHow
page on United States passports, but live, where that page was not read in time, the
wikiHow page still leads, and the official passport service was not among the ten
results, which no rule here could change without guessing a country; "北京 港澳通行证 续签
办理流程" leads with the conditions list of m.bj.bendibao.com instead of a bare "办理流程"
line of bj.bendibao.com.

Filling a thin reply with the page's opening blocks, up to half the budget, raised the
quote held on the public pairs from 56.6% to 57.2% at 3,000 characters and from 67.9% to
71.0% at 6,000, and to three quarters 59.5% and 73.8%. It was not adopted: the gain came
from replies whose passages already answered every word of the question, and filling
them broke eight tests that keep one specific passage alone (the earlier page-start
build, measured in 2026-11 above, is the same trade); filling only replies that answer
under half the question gained nothing.

An
explicit `offset` conflicts with `query`. A `section` narrows selection before ranking.
File output and raw CLI JSON keep their existing contents.

**Structured reads.** For JSON and XML, `query` matches field names and values.
Complete string identifiers take priority over fragments. A match in the
record's own fields takes priority over a reference in a nested collection.
A glob such as `17.*-bookworm` matches a string field. The reply shows selected
fields with zero-based source paths. Arrays report the number shown, the number
received, and the match count when the budget or display limit leaves matches
out. Nested arrays keep their own counts and remain attached to their parent
record. A field the query names exactly, such as `parkIt`, is selected even when its
name holds a stop word. Records share the character budget, so long early records do
not leave later ones out; within a record the date and requested fields come first and
short values before long ones. Text over 900 characters, or over its share, is cut at a
sentence end and marked ` […]`; numbers, booleans and objects are never cut, and a
field that cannot fit is named in `(fields omitted: …)`. When a query names a field of
an official record's own API response exactly, the reply lists that field for every
record from the response, not passages of the written summary, and names a path for a
record that did not fit. A relative date window uses the document's fetch time. When a
collection has comparable dates, `newest` selects one record by default.
A standalone number after it can set the count unless that number identifies
a record family in the data. A supplied date field takes precedence over the
record's chronology, which favors dates such as publication, updates and
pushes over access dates. The reply names the date field used. Selected records
appear in source order. XML uses
element paths with repeated sibling elements shown as arrays. A `query` consisting
of a source path starting at `$`, such as `$.results["worker-app"][0]`, selects that
exact value within the character budget. If it is missing or too large, the reply
labels the issue and shows the available data shape. Malformed data keeps its text
rendering.

**JSON and XML records.** A JSON reply, and an XML list (below), shows the records, not a
shape with one sample (`data_reply.py`, `json_records.py`, `json_rows.py`, `json_object.py`). Public JSON APIs are
the most reliable sources an agent has, and hearth read them in about a second and then
showed a shape: in the real-task runs of 2026-11-26 the testers' first request was this
change ("nearly every scholarly task needed a local script"). The replies that showed it:

| Read | Before | After |
|---|---|---|
| OpenAlex works, five ranked papers with `select` | `$.results: 1 of 5 items (sample)`, key lists | 5 rows: title, year, citations, venue, first authors, DOI (2,623 characters) |
| OpenReview notes search, `limit=3` | `$.notes: 1 of 3 items (sample)`, one review's text | 3 rows, each with its paper's title and forum id |
| Crossref works list, `rows=2` | the minified body; "20 words" | 2 rows with title, DOI, authors, citations, date; the source's 3,526,429 total |
| NYC restaurant inspections (Socrata), 3 rows | the whole body, 3,401 characters | 3 rows with name, borough, street, grade, grade date, inspection date, score, violation code |
| Photon places, 5 results | the minified body | 5 rows with name, street, city, coordinates |
| Socrata catalog, empty `results` | `"results" : []`, read as "no complaints on record" | the sentence below, status ok |
| Crossref work by DOI, one object | a shape: title and one author, no citation count | its fields by path: title, authors, journal, dates, DOI, licence, citations |

- **Finding the records.** The records are the top-level array of objects, or the one array
  of objects that holds most of the document (by its JSON size), found under envelope
  objects at any depth: `results`, `message.items`, `notes`, `features`, a World Bank style
  `[metadata, records]` pair. An object around the list is a record itself, not an
  envelope, when it has more than 12 fields or a field that describes it (a title, name,
  description or abstract): Crossref's work holds 44 fields beside 73 references, which are
  65% of it, and `{title, authors: [...]}` is one paper. Under a records name (`results`,
  `items`, `hits`, `data`, `features` and the like) the envelope may hold 24 fields, since
  Algolia answers with 13 beside its hits. A list under a records name is the records
  whatever the metadata beside it weighs: OpenAlex's 463-character API-key notice made the
  metadata of a two-author answer three times heavier than its records, so in a batch of
  three author searches the third came back as raw JSON (2026-11-26 research re-run). A
  list of one large record (over 2,400 characters) is shown as that record's fields by
  path, as an object is.
- **One line per record**, in the source's order, each with its position (`[3]`), under one
  header line: `N of M records shown`, the total the source states (`meta.count`,
  `total-results`, `count`, `resultSetSize` and the like) and the paging controls it names
  (`page`, `per_page`, `offset`, `start-index`, a cursor or next link; a control over 300
  characters is named by path, because a cut cursor is useless). The record's name
  (`title`, `name`, `display_name`, `label`, OpenReview's `title.value`, then a `*_name` or
  `*title` key) leads the line. Without a question, the fields that say what the record is
  about come next, in the source's order: a `*description` or `*summary`, a `reason*`,
  `status` and `classification`. openFDA's recall rows started with city, state and event
  id, and the product and the reason came last or not at all (2026-11-26 live check). A list
  whose first field already names the record keeps its order. The other fields follow as
  `key: value` in the source's order, a value repeated in every record last. Nested objects
  are flattened by path (`primary_location.source.display_name`, GeoJSON `properties.name`).
  A list of values shows its first three and a count; a list of objects shows the
  members' names (a naming key, `given` and `family`, a nested name, else a link or id),
  "Josh Abramson, Jonas Adler, Jack Dunger and 45 more". Text over 160 characters is cut
  with `…`, and a note says so.
- **Times and dates.** In a field whose name says time or date (`time`, `timestamp`,
  `updated`, `created`, `modified`, `generated`, a name with the word `date`, `*_at`,
  `*Date`, and OpenReview's `cdate`, `mdate`, `tcdate`, `tmdate`, `pdate`, `odate`), an
  integer of 10 digits (epoch seconds) or 13 (epoch milliseconds) that falls between 1990
  and 2100 is shown as an ISO time in UTC to the second, and an eight-digit string that is
  a real day (openFDA's `report_date` 20261019) as `2026-10-19`. The header says once which
  fields were read so and from what ("Times in UTC (to the second), from epoch
  milliseconds: properties.time, properties.updated."), not on every row. USGS rows showed
  `properties.time: 1795157356340`. Any other number stays as it is: an id, a count or a
  price, a short or a 14-digit number in a time field, an impossible day. Milliseconds are
  dropped because OpenReview has five times a record; even so its readable times are 7
  characters longer each and push its paper records' authors off a three-record line. The
  fields-by-path view of one object reads its times the same way.
- **Field choice.** The lines of a short list share 2,000 characters, so five records with
  the reply's header stay near 3,000; a longer list gets 340 characters a record up to
  `max_chars`, enough for an arXiv entry's title, id, both dates and first authors, and a
  list that fits whole in lines of at least 120 characters does. Fields present in most
  records win; among them the fields that lead the line, then short values (judged by the
  typical value, so one long author list does not make the field long), then fields that
  say where a record is or which one it is (an address, street, place, city, zip, borough,
  a firm, company or agency, a top-level number or id), then the rest, and last the upkeep
  dates (a status, expiry, record, refresh, load or process date, a `last…` date,
  OpenReview's creation and edit times; a plain `updated` stays, since an Atom entry's is
  its revision). Austin's permits had left `original_address1` out to fit while keeping
  `statusdate` and `expiresdate` (2026-11-26 civic re-run). Then fields that vary (with
  four or more records) and fields of the record itself before nested ones, then source
  order. In lines under 400 characters a long description (cut at 160) no longer
  leads the choice, since it would fill half of every line: twelve arXiv entries keep their
  ids, dates and authors, and the summary is named as left out. It still leads the line when
  it fits, and with a question that names it. Once a field is refused for room, a field
  most records lack is not added. Fields empty in every record are named on one line, and
  so are the fields left out to fit; nothing is dropped silently. Other fields beside the records are named by path.
- **A question** that only names fields (`--query "grade inspection date"`) keeps this view
  and leads each line with the fields it names, in the question's order; a partial name or
  value match counts only for a word no full field name covers, so `record_date` does not
  answer "date" next to `grade_date`. British and American spellings match (`licence`,
  `license`). Those fields are cut only at a sentence end beyond 900 characters or their
  record's share, and the other fields keep the room they have without a question. When the
  budget cannot hold every record, records matching more of the question's words are kept
  first, still shown in source order with their positions. In the selection reply a
  question naming several keys ("Austin city, San Jose city population") keeps each key's
  best records as the CSV scan does, the first of each before a second of any, and names a
  key no record answered ("No record names: Fresno."). A question that
  picks records, an identifier, a quoted value, a glob, a date window or `newest`, or one
  that matches only values and no field name, keeps the selection reply above.
- **One large object** (over 2,400 characters) is shown as labelled lines of its leaves by
  path, lists capped with counts, within 3,000 characters: the object's own fields before
  nested parts, names and titles at any depth with them. When one object holds most of the
  document beside short scalars (Crossref's `message`), those scalars share a line and the
  labels are paths under it. With a question the fields it names come first. If the lines
  would show less than half of the leaves, the old shape view stays: such a document is too
  irregular for either view. A small object (up to 2,400 characters) is still shown whole.
- **An empty list is said in words**: "The source answered with an empty list ($.results):
  no record matched this request.", with the total the source states. The read stays ok,
  and the reply asks to check the request's filters before concluding nothing exists.
- **XML lists.** An XML document whose content is a list of repeated elements (an Atom
  feed's `entry`, an RSS channel's `item`, a sitemap's `url`, an API's repeated `record` or
  `row`) is shown by the same rows code on the parsed tree (`xml_lists.py`, `data_reply.py`).
  arXiv's Atom answer for twelve papers showed `$.feed.entry: 1 of 12 items (sample)`, and
  the tester saved the file to read the list. Element names are paths, attributes keep their
  `@` (`primary_category.@term`), and an element's text beside attributes is `#text`, which
  naming, dates and questions look past as they do OpenReview's `value`. A child element that
  repeats in some records is a list in all of them, so an entry with one author has the
  same `author` field as an entry with five. A list of link elements is named by their
  `@href`, Atom categories by their `@term`. The header gives Atom's `totalResults`,
  `startIndex` and `itemsPerPage`. Measured on that answer: 12 of 12 rows in 4,412
  characters with title, id, both dates, categories and the first three authors and a count
  (the rows take 3,597, about 300 each). A summary at its usual cut, as the brief asked, does
  not fit twelve rows near 4,000 characters (about 430 a row); with five entries it leads
  each line and the authors are named as left out. An XML document that is one record (Atom
  gives a lone entry no list) keeps the shape view, and a question that picks records keeps
  the selection reply. The arXiv listing adapter covers `https://export.arxiv.org/api/query`
  with `search_query` and `sortBy=submittedDate` or `lastUpdatedDate`; `http://` addresses,
  `id_list` and relevance sorting are plain XML and read as rows.
- **SDMX-JSON data messages** (`sdmx_json.py`). A message with data sets of series and
  observations and a structure whose dimensions list their values is shown as one row per
  observation: the label of each dimension that varies, the time period, the value, the
  unit (a component whose id or name says unit) and the attributes that vary; the
  dimensions and attributes with one value in every row are said once above the rows
  ("Same in every row: Measure: Hours worked; ..."). Both layouts are read, series keys
  (`"0:2:0"`) with observations under them and flat observation keys holding every
  dimension, in version 1.0 (one `structure`, under `data` or at the top) and 2.x (a list of
  `structures` that each data set names, data-set level dimensions, coded measures). A
  query selects rows by their labels and periods with the CSV scan's ranking; `offset`
  pages rows; a `$` path still reads the source value. The OECD's hours-worked reply showed
  the metadata and `data.dataSets: 1 object`, and with a question the dimension labels and
  no value; the agent joined two paths by hand (2026-11-30 statistics run). A key that is
  not a list of positions, a position past a dimension's values or a data set without a
  structure that names its dimensions keeps the ordinary reply.
- **Paging.** `offset` counts records in this view: `offset=20` shows records from position
  20, and the reply names the next one (`Next records: offset=25`). Past the end it says how
  many records there are. For a JSON or XML document without records, `offset` still pages
  raw characters.
- **Saving.** `save_to` (CLI `-o`) with a path ending in `.json`, for a source that answered
  JSON, or in `.xml`, `.atom` or `.rss` for one that answered XML, writes exactly the body
  received, without the front matter: before, `json.load` failed on line 1 of every such
  file, and so did an XML parser on arXiv's saved answer. MCP `save_to` accepts the three
  XML extensions. The reply names the file and its size in bytes. Other paths keep the front
  matter and Markdown.
- **Word count.** A JSON body's words are counted with its punctuation read as spaces:
  minified JSON has spaces only inside strings, and the 1,075-character Crossref list
  counted 20 words (now 101).

A site adapter's own view (OpenAlex without `select`, official records, Nasdaq, SEC, the
arXiv listing) is not JSON or XML content and reads as before.

The text reply bounds the document title, search result descriptions, and other
header lines separately from the content budget. A shortened field ends in
`(truncated)`. File output and raw CLI JSON retain the full metadata.

Measured 2026-11-18 on pairs the selector was not developed on: a query, a stored page
longer than the budget, and the text a search engine quoted from that page for that query
(749 pairs from public queries, 960 from a private query log that is not part of the
repository). Passages against the
page's first characters, which is what hearth returned before, at the same budget:

| Measure | First characters | Passages |
|---|---|---|
| A judge model, blind, 160 public pairs at 3,000 characters: which reply lets it answer the query better | 36 | 104 (20 the same) |
| Same pairs: the answer is mostly or fully there | 43.8% | 79.4% |
| The reply holds the engine's quote at 1,500 / 3,000 / 6,000 characters, public pairs | 45.7% / 59.9% / 73.0% | 47.7% / 60.6% / 70.6% |
| Same, the private pairs | 44.1% / 59.0% / 74.4% | 46.9% / 60.0% / 70.4% |

No reply exceeded its budget on 1,709 pairs at three budgets, and the slowest page took
14 ms. The quote measure is weak evidence: engines often quote a page's generic opening,
which says nothing about the query. An earlier build that multiplied a block's score by up
to five for being near the top held the quote more often (67.8% at 3,000 characters) and
the judge preferred it to this one slightly more often (71 to 54 on public pairs, 37 to 34
on the private pairs; the answer mostly or fully there on 73.1% for both). It showed page
furniture and returned little but the page start on some pages, so this build was kept for
its rules. That small gap is open.

Measured 2026-11-26 on the 442 public development pairs (pages of 8,000 characters or
more), before and after the list, caption, value-run, printed-paragraph, card, labelled
list, number and page-map rules above:

| Budget | Pages | Holds the quote, before | After | Median / mean characters, before | After |
|---|---|---|---|---|---|
| 30,000 | 335 that fit | 96.4% | 96.4% | 14,377 / 15,326 | 14,172 / 15,135 |
| 30,000 | 107 longer | 74.8% | 75.7% | 14,769 / 14,566 | 14,971 / 14,956 |
| 6,000 | 442 | 67.9% | 67.6% | 5,840 / 4,653 | 5,826 / 4,701 |
| 3,000 | 442 | 56.3% | 56.3% | 2,944 / 2,631 | 2,938 / 2,643 |

A page that fits the budget still comes back whole when no compact answer takes
precedence. Returning only its matching passages with their neighbours was measured on
the 335 fitting pairs and not adopted: the quote was held on 86.3% with two neighbouring
blocks on each side (median 8,245 characters), against 96.4% for the whole page. Keeping
the page's first 6,000 characters as well held it on 94.9% (median 10,677). The misses
included answers a lexical match does not reach, such as a ruff page's explanation of
per-file ignores and a Go page's sentence on nil maps. Fourteen replies from the real-task
runs of 2026-11-26 are checked offline by `evals/tools/focused_reads.py`; the four whole
fitting pages and one long comparison page among them are the size failures left.

The third round added fifteen such checks (`kind: batch` reads a batch-scrape reply) and
was measured on the same 442 public development pairs, before and after its rules:

| Budget | Pages | Holds the quote, before | After | Median / mean characters, before | After |
|---|---|---|---|---|---|
| 30,000 | 335 that fit | 96.4% | 96.4% | 14,172 / 15,135 | 14,172 / 15,135 |
| 30,000 | 107 longer | 75.7% | 76.6% | 14,971 / 14,957 | 14,971 / 14,776 |
| 6,000 | 442 | 67.6% | 67.9% | 5,826 / 4,701 | 5,816 / 4,681 |
| 3,000 | 442 | 56.3% | 56.6% | 2,938 / 2,643 | 2,936 / 2,613 |

The gain on longer pages is the quoted-phrase rule (77.6% with it alone); the key, subject
and drawn-table rules then gave back a point there, mostly comparison pages whose table
of compared items replaced the page before columns named by the question's own names were
excluded. Replies on the cases of this round, at the default budget (scrape 30,000,
batch-scrape 8,000 a page), before and after: G-1055 I-140 21,422 → 972 characters with
both fees; dir.ca.gov minimum wage 12,332 → 2,693; fandango.com "Wicked" and arXiv
"Submitted on" a heading map → the same map under one line saying the text read does not
contain the word; Pike Place Market 11,735 → 1,750 with the date, times, places and the
free photo; broadway.com 644 (labels only) → 852 with both sections' prices; S&P 500 four
of seven listed companies → all seven and "[private text removed]" (2,933);
flightaware.com 10 and 0 words → both pages whole. Two kinds of reply stay long by
design: a multi-part question on a fund page fills the batch budget after the named
tables (VOO and VTI, about 8,700 characters a page), and a list question matching a
hundred events fills the scrape budget with them (agentconfs.com, 27,441).

The fourth round left the pair measure where it was (56.6% at 3,000, 67.9% at 6,000,
96.4% and 76.6% at 30,000; mean characters 2,613, 4,682, 15,135 and 14,778): its rules
fire on event lists, named days, hours tables and short word forms, which the public
pairs, mostly documentation questions, do not hold. Nine checks at 3,000 characters or
the batch budget hold its cases.

Web content in a tool result is delimited and labelled as untrusted page content.
Evidence replies lead with the relevant follow-up and put source passages inside
the delimiters. When a page was read and more detail is needed, use its URL with
`scrape(query=…)`.
Sequential paging states truncation at the top and bottom with the next `offset`. `save_to` and
`out_dir` must resolve inside an allowed root: the client's working directory, the
system temp directories, `~/.hearth/out`, or roots added in config. `save_to` with
`section` writes only that section, and the reply gives the size written. A crawl, batch
or library index longer than 30 pages comes back as counts by status, the failed pages and
the first pages, with the path of the full `index.md`.

### The offer kinds are optional

The priced-offer kinds (`cars/`, `homes/`, `jobs/`, `products/`, `availability/`,
`offers.py`, `availability_types.py`, `cli_cars.py`, `cli_offers.py` and
`daemon/offer_*.py`; the map is `docs/OFFERS_BOUNDARY.md`) sit behind one seam, a
maintainer decision of 2026-11-30. The rest of `src/hearth`, the core, imports none of
them; `tests/unit/test_repo_rules.py` fails on such an import. `registry.py` imports one
module by name, `hearth.offers`, and keeps what its `register()` returns: the `offers` tool
(its definition, its dispatch, the argument-error reply of each family, and for each name
a call may use whether it stops when the caller leaves, its usage-statistics category and
the long read timeout of a paced series), the `hearth offers` group with the hidden
`availability` and `cars` commands, and three page hooks of a browser read: wait before the
snapshot, observe the browser session and add to the document, rewrite the document from
its snapshot. A hook decides from the URL whether a page is its own. A
`ModuleNotFoundError` naming that module or an offer package means the kinds are absent;
any other error in their code propagates.

Without them the core is whole: `all` lists fourteen tools, there is no `hearth offers`,
an `offers` call answers "The priced-offer tools (offers) are not installed in this
hearth.", travel pages read as ordinary pages, and `hearth doctor` says so in one line.
With them, every listing, reply, command and daemon route is what it was, and an older
client's `availability` and `cars` calls still work. The Census place table, which
publisher records read too, moved from `cars/` into the core.

### Live offers

Use `search` to find ordinary research pages and `scrape` to read them. When a topic is hard
to research this way, fix the general reader. A topic earns a kind inside `offers` when live
inventory sits behind sites' search forms and the answer requires joining offers across sites.
The same tool can check a specific offer and its supporting records. Future topics use this
tool for live inventory.

The flat schema keeps travel arguments and selects validation by `kind`. Nested topic
inputs would make travel callers rewrite requests. A conditional schema for each kind
would repeat shared fields. The catalog instead spells out the car kinds and groups topic
names in the `topic` description. `car_rental` names the airport rental search, and
`car_sale` names the inventory search for cars to buy. `car_compare` is distinct from the
travel `compare` switch.

| Kind | Selectors and return |
|---|---|
| `flight` | Airport or metro, origin and date. Dated airfares. |
| `calendar` | Route and date range of at most 31 days. Observed daily lows. |
| `hotel` | City or `landmark, city` and dates. Rooms with the selected filters, including `distance_m` in metres. Comparison requires `property_name`. |
| `rental` | City and dates. Entire vacation homes. |
| `car_rental` | Airport and local dates and hours. Rental vehicle quotes. |
| `train` | Route and date. Direct one-way London–Paris fares. |
| `car_sale` | `make`, `model`, `trim`, `years`, `miles`, cash `min_price` and `max_price`, `destination`, `radius_mi`, `market`, `state`, `sort` and `limit` (at most 20; a larger limit is capped and the header says so). Uses the listings query. `sort=value` ranks by distance below or above the expected ask and shows the model legend. |
| `car_check` | One public listing in `urls`, one `vin`, or `make`, `model`, one year, exact mileage and an ask in `max_price`. `trim` is optional. Omit `topic` for the combined report. Choose `price`, `history`, `recalls`, `specs` (decode, safety, economy) or `reports` for detail. |
| `car_compare` | Two to five public listings in `urls` or two to five `vins`. Cars of the same make and model share one set of market comparables. An address that gives no car (refused, gone, not readable by hearth) is left out by its address with the reason and the advice to give that car's VIN; the others are still compared, and fewer than two readable cars is said plainly. Without a `destination`, comparables are searched around the first listing that states a place (its ZIP, or its city's nearest ZIP, as in `car_check`) and the reply names that place; with none, the reply says a place is needed for a price position. |
| `car_model` | `make`, `model`, `years`, `trim` and a price `destination` where applicable. Topics are `value` (guide, and the `car_sale` sample for the same selectors summed up: count, median, middle half, cheapest, by year for a year range), `depreciation`, `cost`, `problems`, `recalls`, `complaints`, `investigations`, `safety`, `economy`, `msrp` and `incentives`. Official records that use a model selector take one exact year. `depreciation` takes one year or a range of up to 11, and an optional mileage. `problems` accepts a range of up to 12 model years; `complaints`, `recalls` and `investigations` over a range answer with that table's columns for the topic. |
| `home_rent` | `destination` (ZIP, `City, ST` or `Neighbourhood, City, ST`), `radius_mi` with a ZIP, monthly `min_price` and `max_price`, `beds`, `baths`, `features`, `sort`, `limit`. Homes and apartments for rent across six sites (US housing listings below). |
| `home_sale` | The same selectors with prices in USD; `state="sold"` for recently sold homes with their sale dates. |
| `home_check` | One listing address in `urls`, or `destination`, `beds`, `baths`, `sqft` and the asked price in `max_price`; `topic` is `rent` (default) or `sale`. Where the asked rent or price stands among comparable listings. |
| `product` | `model` as a person names it (required), `make`, `features` every offer must show, `market` `new` or `used`, USD `min_price` and `max_price`, `limit`. One product's current offers across six stores, joined by identity (Product offers below). |
| `job` | `query` as a person types the title (required), `employer`, `destination` (`City, ST`, a state or `remote`), `radius_mi` with a city, yearly `min_price`, `start`, `features` every posting must show, `limit`, `sort` `newest` or `pay`. Postings across job sites and the employer's own board, joined (Job postings below). |

The one-car report starts with identity and any observed price position, including the
number of comparables. Attributed warning signs precede the history. The public gaps and
paid report options follow the history. History and fair pricing share a verified subject and one call deadline with host pacing and
refusals. The VIN decode and a subject-bound live detail or inventory card supply the price
inputs. A deterministic TrueCar VIN address is read once. VIN search can add other verified
public listing evidence. A missing ask does not stop an expected-price estimate when the
mileage and a fitted sample are available. Model checks use the resolved year, make and
model. The VIN record search, listing badges,
chronology and price-aware warning signs use the general search and original public reader.
The exact-car recall result links to the official VIN lookup when the public reader cannot verify
repair status. A listing that prints a recall badge (Autotrader's history list says
"Safety Recall") keeps that wording with its source, as it does accident and owner badges;
it is not read as a repair status. Each unfinished part gets one line. The overview fits within 2,500 characters.
CLI `--json` returns the structured
parts and per-part failures.

Use a five-digit ZIP or `City, ST` for car `destination`. The daemon uses the supported
central ZIP for known metros or the nearest Census ZIP-area point to the named place. It
also passes a city selector to publishers that use a city path.
Use an explicit ZIP if the location is ambiguous or precision matters. `radius_mi` counts
whole miles. `distance_m` retains the hotel distance filter in metres. The price ceiling
`max_price` is shared, with `min_price` for the lower car price bound. Car `years` describe
model years, and `start` and `end` describe travel dates.

Add a kind and its topic names in `offers.py`, then map it to a query or a set of parts in
`daemon/offer_car_plan.py` or the travel adapter. The CLI and MCP catalog read the shared
kind list. Keep provider imports on the execution path and test the mapping through
`server.call_tool`. Ordinary research continues to use the general search and reader.

EPA's published configuration catalog supplies model-year fuel economy and model cost
inputs in one read. Where several vehicles match the trim, the check keeps their engine
and ratings separate and cost uses the range. With no supplied odometer, cost depreciation
starts at 12,000 miles per year of age. Model-year recall replies show every returned
campaign with its received date, component, urgent flag and a short summary.

The old MCP names `availability` and `cars` and the old CLI commands still work. `offers`
accepts the former kind values `car`, `listings`, `value`, `facts`, `history` and `compare`
as unlisted aliases. Existing sessions get the catalog-refresh message on the next reply.

The catalog definition is **3,826 characters** for the description and compact input
schema combined. The first folded catalog was 2,683 characters, the second 2,877 and the
third 3,061; stating the `limit` maximum added 53 and the auction meaning of `trim` 50. The
housing kinds added 346 (budget 350): two kind names, `beds`, `baths` and `features`, two
sort values and short notes on `destination`, `radius_mi` and `max_price`. The product kind
added 59 (budget 120): its name, "product needs model" and a few words of description.
`home_check` added 77 (budget 150): the kind name, `sqft`, and notes on `topic` and `urls`.
The job kind added 148 (budget 170): its name, `query` and `employer`, the `pay` sort,
"job needs query" and a note on `destination`. A kind of product by `query` added 32:
the words "or query for a kind of product". The definition is now **3,826 characters**.

### Travel availability

Use `flight`, `calendar`, `hotel`, `rental`, `car_rental` or `train` with `destination` and ISO
`start`. Optional fields include `end`, `origin`, `adults`, `compare`, `sort`, `limit`,
`max_stops` and `max_price`. Hotel filters include `free_cancellation`, `min_rating`,
`breakfast`, `property_name` and `distance_m`. Airport rentals take `pickup_hour`,
`dropoff_hour` and `car_class`.

The CLI and MCP travel kinds use the daemon’s fresh public scrape with paid fallback disabled. A flight
with no usable primary fare, a flight comparison or a supported named-hotel comparison can read
two public pages. A seven-day calendar also reads KAYAK’s flexible grid. Each calendar month can use two carrier sources. The final URL and the source’s links, active search controls
or completed search state must establish the request. The daemon checks each card before sorting
and limiting the list.
Delimiters mark source text as untrusted. Counts refer to eligible cards the reader saw.
For a qualified city, place checks use the search and card geography. Hotel searches also accept
a landmark followed by its city. Airport names and metro areas resolve locally. An ambiguous car
pickup needs a specific airport code. A stay requested by airport uses the city it serves and
identifies that city in the reply. Empty results identify a measured filter rejection, a place
mismatch or the evidence the source failed to supply.

KAYAK’s completed public flight response resolves a card’s price link to the specific booking
option. Its passenger, dated segments and prices must agree with the visible card. The daemon
retains the source duration, stops and layover airports per leg. Markdown with a dated details link
can supply independently verified fares. An opaque redirect alone cannot establish the itinerary.
When KAYAK cannot supply a matching card, the reader tries Google Flights. A requested comparison
reads both sources. An unfinished result list, rate limit or timeout pauses that flight source for
ten minutes in this daemon. The reader stores only the retry time. Google requires a finished result
count, the active dates, one adult and a visible itinerary price matching the same card’s
flight-selection label. One-way agreement requires matching airports, times, carrier, stops and
price. A return price on an outbound-selection card is identified as a round-trip quote with the
return leg unselected. It cannot establish a stop limit on both legs. KAYAK metro membership comes
from the active search’s dated, non-nearby endpoints. Each metro offer identifies its actual
airports.

For airport car rentals the source response contains the pickup and return hours, result
ID, agency, desks and seller-specific vehicle quotes. The selected seller and whole-rental
USD total must match the same visible card. When the total is followed by a daily rate,
both amounts must match the same seller. A completed search URL can omit noon. In that case
the corresponding active date and time controls must confirm noon on the requested day.
Seat count and vehicle class are checked locally. Economy, Compact, Full-size and Minivan match
the supplier's class, midsize and intermediate both match Intermediate, and SUV requires a
confirmed SUV group and label. A supplier-choice vehicle has no guaranteed size. An unnamed
agency cannot supply a company quote. Totals carry the stated tax and fee terms.
KAYAK can discard its SUV URL filter. Availability gives KAYAK up to 70 seconds, reserving
time for capture within that deadline. A remaining result-list progress indicator withholds
all quotes. A completed list can coexist with a loading price-tracking widget.

Booking.com’s public Apollo search state supplies room amounts, cancellation deadlines and
individually classified charges. A property path, block ID, room label and current displayed amount
tie these fields to a rendered card. Its heading and availability button must also agree on dates
and occupancy. The card’s location, guest review score and distance can survive in the DOM when the
Markdown omits them. Rendered Markdown remains the fallback for a dated, located offer. The total,
average, price sort and cap include explicitly priced extra charges. Amounts already in the
displayed quote are counted once. Named properties match exactly, including a possible city suffix.
A named search omits the generic hotel category and can report explicit unavailability only from
that property’s own dated card. The daemon remembers the property identities and capture time
from up to 32 city listing replies for ten minutes. If a named card says unavailable after Hearth
showed a room for the same property, dates and party, the reply reports both observations and
leaves bookability open.
For a named comparison, search identifies candidate official sites. The publisher’s domain and
hotel metadata must match the name, city and page URL. Its visible booking link supplies the
reservation property identifier. SynXis rate links must match the stay, occupancy and USD on
the dated room card. A SiteMinder card must agree with the active dates, party and visible stay
total. The reply labels the price basis and source-stated tax and fee terms and omits restricted
rates. If a direct rate or comparable terms cannot be verified, the reply says so.

Airbnb’s rendered ListItem microdata identifies the listing. Its visible card supplies the property
type, location and stay total. A dated room link confirms the party. Alaska’s loaded calendar grid
supplies a labelled day and price per cell. Its month-navigation links repeat the route, date and
party. When Alaska lacks a requested day, the reader also checks Ryanair’s public one-way calendar
for the exact airport pair and month. An available Ryanair day must repeat the departure date,
identify USD, agree with its decimal price fields and belong to a calendar whose repeated minimum
and maximum agree with its day records. Each requested month gets its own carrier search.
For a seven-day interval, KAYAK’s completed public flexible-date grid can add fares across airlines.
The active search must confirm both endpoints, the central date, the three-day window on either side
and one adult. Each visible price must belong to the cell that names its full date and points to
the matching day header. An unfinished grid supplies no fares. The reply gives each observed daily low for up to 31 consecutive days. It
reports the minimum and all ties when every requested day has a quote. The winning price is scoped
to the sources that supplied completed day prices.

For Eurostar between London and Paris, the public reader observes the page’s own completed
journey response. Each direct leg must contain one adult product whose price agrees with the
adult and total fare. Its train, date, times, travel class and GBP price must match an enabled
fare button. The page can have a timetable in Markdown while the prices appear only on
those buttons. This read sends no additional request.

Travel projections are bounded fields in existing Document metadata. Only the ordinary public
rendered reader creates them. The raw document and health schemas stay unchanged.
[Usage](USAGE.md#travel-availability) · [November 23 panel](evals/availability-2026-11-23.md) · [Round 3 measurements](evals/availability-round3.md)

### US car research

Use `hearth offers car_sale`, `car_check`, `car_compare` or `car_model`. Repeat
`--url` for listing comparisons or `--vin` for VIN comparisons. Retail listings accept
`--sort price|mileage|year|distance|value`. Year sorts newest first. Value sorts by the
difference from the expected ask. The fit uses a distinct same-model sample covering the
requested years plus three on either end and up to 200 miles from the origin. Marketplace
sample reads omit asking-price and mileage limits. Shopper bounds apply when selecting
the displayed offers. The legend counts fitted, ranked and unranked cars. A tag needs
a cash ask, exact mileage and model year in the sample. Use `--min-price` and `--max-price`
for cash USD bounds. In MCP, `years` and `miles` are inclusive pairs. The CLI accepts
`--years 2019:2022`, `--years 2019` and `--miles 25000:100000`. Use `--radius-mi 50`
for a 50-mile car search.
Checking a radius requires evidence of a physical location relative to the requested ZIP. A
delivered offer is checked against the remaining bounds and carries a delivery fee only if
the card quotes one.

Explicit URLs select publishers and pages. The scheduler starts with the subject, shares
eight reads across providers, allows two hosts at once and caps each host at two spaced
reads. Generated retail searches may use one additional spelling per source after a publisher
error page or no card for the asked make and model, within the same host cap and call deadline.
Those spelling attempts can bring the six-source search to twelve reads. Other followups share
the usual eight. Lithia is read last, and only when the other sources of a generated search
found fewer than 20 cars in bounds: its search printed "0 Vehicles Matching" within 50 miles of
Seattle and Dallas while the same filters found 108 Camrys nationwide, and its cards print no
place (2026-11-26). A model named with a trailing variant word (`Hybrid`, `Plug-in Hybrid`,
`PHEV`, `Prime`, `Electric`, `EV`) reads the base model's page first, because sites file a
CR-V Hybrid under CR-V and mark it in trim or fuel (the full label missed on 6 of 6 sites). The
full label is the one retry, only where the base page showed no variant row: AutoTempest files
RAV4 Hybrid as its own model. A base-model row counts only when its trim or model shows the
variant, or, for the hybrids and `Electric`, its fuel; plain `Hybrid` excludes plug-ins and `EV`
never matches on fuel alone. The same rule selects the price-model sample, the fair-price and
compare cohorts, and the cost market; the listing fit treats all variant rows as one market and
names it after the asked model. A search that the publisher redirects to its make and city page
counts as a miss. The source line names base-model pages ("CR-V pages, hybrid rows only") for
the sources whose cars came from them. Cost guides without a page for the variant (CarEdge,
RepairPal) are read once for the base model, with a note on the row. A variant sold for only a
few model years cannot give a five-year projection on its own, so its depreciation fits the
asking-price model on the base model's rows (searched over the projection years plus one, so
the variant's rows are not crowded off the page) and sets the level as the median log ratio of
at least five variant cars to that fit; the row's note names both counts. Every search a car kind
makes for a model label (listings, the value-sorted display and sample, the car_check and
car_compare comparables, the VIN market, the cost and depreciation markets) goes through one
read order, `alternate.model_search`. A value-sorted variant search rates its listings the same
way: the base model's sample sets the slope and the variant's rows the level. Ownership-cost and
depreciation calls stop their reads at 100 s and reply at 115 s with the parts that finished.
It follows public, bound records or details one hop. A refusal ends that publisher's
queue. The daemon also remembers a refusal per publisher (host and source) for ten minutes,
the window it keeps an origin that refused both readers, capped at 256 publishers. A later
call within that window answers "Refused N minutes ago, not asked again" without a request.
Three refusals in a row with no answered read between them hold the publisher for 24 hours,
recorded in `car-refusals.json` under the hearth home so a daemon restart keeps the hold; the
source line then says "CarMax refuses automated reads; not asked until <date> UTC". An answered
read starts the count over, and a refusal after the day holds the publisher again at once
(CarMax answered HTTP 403 to every car search on 2026-11-26). Active retail searches use priced, linked offers with a year, make and model. The public
snapshot can supply these fields from publisher inventory data, with linked cards as a fallback.
Offers with unchecked bounds appear after offers that satisfy every bound. The
reply's first observation line sums up the in-bounds cars, one lowest cash ask per joined car:
count, median, middle half, cheapest and the five commonest trims with their counts and
cheapest asks; under five cars it gives the count and the cheapest only. A verified VIN can tie
together the price links for the same car on different platforms. Listings default to ten rows and
other queries to five, within the 6,000-character budget. CLI `--json` returns all eligible
normalized rows and coverage. A VIN history read starts with public vehicle identification
and reports attributed history and model-level records. Fair-price verdicts fit advertised cash asks by model year, mileage and supported trim.
A trim with five or more cars gets its own effect, measured against the commonest such trim;
an unknown trim, or one with fewer than five cars, is priced at the sample's mix of trims.
Every price position names where its comparables came from ("107 cars within 200 mi of ZIP
98101"): a check and a compare can centre the same car's sample on different places.
A fit needs 25 distinct exact-mileage cars and a 20,000-mile span. The reply reports the
middle half of leave-one-out errors and the typical error. A thin sample uses the median
of cars within one model year. Fair price first uses a complete detail observation, then
an identity-bound inventory card, then caller input. Listings remember the inventory
address so a later fair-price request or comparison can re-read the public cards that
advertised an outbound link. A comparison resolves such an address from the card on that
remembered page, as a check does, and never reads the outbound address itself when hearth
has no reader for it (a Cars.com detail). A CarGurus listing address (`/Cars/listing/<id>`,
as search rows print it) is read like the other detail pages: the page head gives year,
make, model, trim, ask, mileage, VIN and place, and the similar cars below it never stand
for the subject. The bounded index stores public discovery addresses and vehicle scope.
Each verdict reads fresh public evidence under the normal source policy. For an address-free
subject use `offers car_check --make Honda --model Civic --years 2020 --miles 42000
--max-price 18000 --destination 90001`. Use equal bounds for the exact year and mileage in
MCP. Trim is optional. A search page passed as the subject reports the number of distinct
cars read and asks for a listing, VIN or subject attributes.

For `car_model` depreciation, provide one model year or a range of up to 11 model years;
without years it takes the six latest model years at least one year old (2020-2025 in 2026)
and says so in its first line. The mileage is optional. Without one the car is taken at 12,000 miles per year of age, as in
ownership cost, and the reply says so. For one model year the fitted model reports the
expected ask now and each of the next five years at 12,000 miles a year, alongside its
sample size and typical error. A point outside the observed year or mileage range gets a
refusal. A year range takes one fit and one set of reads: a table with one row per model
year (expected ask now at the assumed mileage, the drop to the next older year in dollars
and percent, and the cars of that year behind the fit), then the average drop per year. A
year with fewer than five cars, or outside the observed years or mileage, says so in its
row; the call still answers. Ownership cost uses that same projection for the depreciation row
when it can, and labels cohort medians when it uses those instead. The row names its sample
(the model's cars of all trims and their model years), and the asking-price medians by age
below it say whether they are the row's basis or shown for reference. Without an odometer it
uses the same-year sample median for the model estimate. The US ownership-cost table shows
its horizon, assumptions, missing rows and sources. Problem years align NHTSA complaint,
recall and investigation records by model year and identify older generations separately.
A model-year complaint read leaves out reports whose products all name another model (the
`focus` endpoint returns FOCUS ELECTRIC reports too) and says how many.
The record series covers at most 12 model years per call. It has its own budget: one
`api.nhtsa.gov` request per model year for each of the vehicle overview, complaints and
recalls, while every other host keeps the cap of two. That host is official JSON, so its reads
are one second apart instead of the three seconds every other car host keeps: the 30 reads of
the Focus 2009-2018 call answered at that spacing with no 403, 429 or cool-down (2026-11-26),
and the call took 84 s in the daemon instead of 100 to 111 s; the large complaint downloads now
take most of it. No year starts
after 240 seconds, which leaves the rest of the 360-second call for the dated investigation
release. Years the deadline or a refusal stopped are listed as not reached, never shown as
unknown counts.

Auction searches include priced, linked lots without requiring location. A supplied ZIP moves
lots with unchecked geography into a separate group. For enthusiast listings, `--state sold`
includes completed sales and ended auctions with a reported high bid. The reply preserves the
publisher's sale and reserve labels, names a Cars & Bids "Sold After" a sale agreed after the
auction ended, and states the dates its sold lots cover. For auctions `trim` matches words in
the lot title ("6-Speed", "Coupe"), since lot titles carry body and gearbox but rarely a trim. A
trim word no lot title shows says so, with the count of lots that match without it: neither
site's titles printed E46 for 2001-2006 M3s (2026-11-26). Only confirmed sales enter sold-price comparables. An
explicit zero current bid counts as a price. An empty salvage read shows what each publisher
returned and offers a browser handoff or a lookup by lot URL or VIN.

### Product offers

`src/hearth/products/` answers what one product costs at several stores: the current offers
for one product, joined by product identity. It is a package with one entry function,
`products.service.research(query, read) -> ProductReport`, a text and JSON renderer
(`products.render`, `products.reply_json`) and a live script (`evals/products/run.py`).
It answers as the `offers` kind `product` (`daemon/offer_products.py`), and on the CLI as
`hearth offers product "Sony WH-1000XM6" --feature black`.

The query (`products.query.ProductQuery`) holds `model` as a person names it, an optional
`make`, `features` (words every offer must show; unknown is not a match), `market` (`new`,
or `used`, which includes refurbished and open box), `min_price`, `max_price`, `limit`
(default 10, at most 20) and `sort` (`price`). `destination` is accepted, and the reply says
plainly that stock and pickup for a ZIP are not available (round 3 below).

Stores, measured 2026-11-26 through the public reader with the paid fallback off:

| Store | Search address | Rows from |
|---|---|---|
| Walmart | `/search?q=` | the page's own state (`__NEXT_DATA__` item stacks): price lines, comparison price, condition code, seller, stock, shipping badges |
| Best Buy | `/site/searchpage.jsp?st=` | result cards (the first four render; the rest fill only after they scroll into view, round 3): price, "Save", "Comp. Value"; the seller from the page's server data (1P or 3P) |
| Target | `/s?searchTerm=` | result cards: price or range, "reg", "Sale"; a card often names no colour ("Available in 3 colors") |
| Newegg | `/p/pl?d=` | result cards: split price, "Refurbished", "Limited time offer, ends 12/07"; the seller from the page's data (`window.__initialState__`) |
| B&H | `/c/search?q=` | result cards: struck regular price, split current price, "MFR #" part number, stock |
| Bing Shopping | `/shop?q=` | the organic grid; each card names its merchant, so a row reads "Crutchfield via Bing Shopping". The sponsored strip is not read: its titles are cut short and its links are ad redirects. |
| Amazon | `/s?k=` | only through the owner's browser, when the owner set it up as a connected shop (round 4): the connected reader's own search cards, up to ten |

Klarna answered the same search with a visitor check (HTTP 405); Amazon, eBay, Google
Shopping and camelcamelcamel refused an earlier probe. The public reader asks none of them;
Amazon is read only through the owner's browser (round 4). A card is the
largest element that links to exactly one product; its visible text pieces keep their order,
which Target's Markdown loses (it joins price, title and rating into one link text).

Each store's search page is read once, and once more with a second wording when no store
page has the product (round 3). Reads go through the car call's queue (`cars.service`
`_Queue`): two hosts at a time, at most two reads of a host, three seconds between them, 15
reads and 110 seconds a call, 45 seconds a read, and a refusal ends that store for the call;
the daemon's `PublicReads` adds its ten-minute refusal memory. A product page is read only
for a row that is the asked model but whose card does not show an asked variant (the Target
card above), cheapest first, at most three and one a store, and only while 40 seconds remain.
Target, Walmart and Newegg product pages declared no Product JSON-LD to the public reader on
2026-11-26; their titles name the selected variant ("... - Black : Target"), and the row is
re-checked against that title. Best Buy product pages are not read (they failed with
`ERR_HTTP2_PROTOCOL_ERROR` on 11 of 12 attempts in an earlier run).

Identity decides every row, in order: a model number the page states in its identifiers
(B&H's "MFR #") must agree with the asked one; otherwise the title must hold every word of
the make and model ("WH-1000XM6" matches "WH1000XM6/B"; "3" matches "3rd generation" but not
"3.5mm"). A title with a connector or part word before the model ("Case for", "Earpads for")
or that names the model family twice (a fit list) is an accessory; "bundle", "kit", "+ ..."
or "with" an add-on (stand, tracker, warranty) is a bundle, except the earbuds' own case
("w/ MagSafe Case"); a part word right after the model ("AirPods Pro 3 Charging Case",
"V15 Detect Battery") is a part; a title cut short is unconfirmed. Only matches enter the
rows and the summary; the rest are counted. Condition comes from the page's own field or
words ("Restored", "Open Box", "Pre-Owned"); an unlabelled offer counts as new, since these
stores label the others. Variants are version words right after the model (Absolute, Extra,
Plus, Total Clean), colour, storage, Wi-Fi or cellular, and "International". Features fix
their dimension; "Wi-Fi" does not match "Wi-Fi + Cellular". Colour splits variants only when
titles state two colours and no version names the offer. With more than one variant the
summary leaves out the median and a variants line gives each one's lowest price and store.

An aggregator row joins the merchant's own row at the same price and a compatible variant
before the filters, so it takes that row's condition: on 2026-11-26 Bing listed "Apple iPad
Air 11-Inch With M3 Chip ... 128Gb" at Walmart for $640 with no condition word, and
Walmart's own page showed its $640 iPad Air 11-inch M3 128GB as Pre-Owned. When the
merchant's own page, read in the same call, shows the same product and a compatible variant
at another price, the store's page wins: the aggregator row is dropped and the store row
says "Bing Shopping lists $295.99; Walmart's page says $348.00". An offer under 60% of its
variant's median (the product's, when the variant has fewer than three offers) is shown
with "check: far below the others" after the trusted rows and left out of the summary.

The summary's lowest price and median come only from store pages read in this call, and the
median says how many prices it covers. A price seen only through an aggregator is never the
lowest: Bing showed the Sony WH-1000XM6 at Walmart for $295.99 while Walmart's own page, in
the same call, showed $348.00, and an unknown Bing seller listed AirPods Pro 3 at $110.50
against $149.00 on Walmart's page. When such a price is lower, one clause says so ("lower
through Bing Shopping only, not confirmed on a store page: $295.99 at Walmart"). Rows list
store-page offers first, cheapest first, then the aggregator-only offers under one label;
variant lines say "only" when a variant's lowest price is an aggregator's.

The reply is a header with offers read, distinct products (the asked one by variant, others
by model number in the title), offers for the product and stores; the summary; up to
`limit` rows, each the same record in the same order: price, sale and the regular price
with the page's label (was, reg, comp. value) and end date, condition, online stock,
shipping, who sells it, the variant, a check, the differs note and the link. A row shows
only what the page states; one line under the rows names the fields most rows did not
state, and the JSON lists them per offer (`not_stated`). Then variants, what was left out,
sources, failures and refusals. A marketplace seller's name is never kept. An aggregator
row links to Bing's product page by its id alone (`/shop/productdetails?goid=...`), which
opened the same product and merchant offer on 2026-11-26; the card carries no merchant link,
only click-tracking redirects. Pickup, store stock and delivery dates are left out, because
each page answered them for a store or ZIP it picked itself (Target's page chose a ZIP near
the reader's network location);
the note names that ZIP.

Round 2 (2026-11-26, after twelve shopping tasks answered 4 of 12). A tier or size word right
after the model (Pro, Max, Plus, Mini, Air, Ultra, Lite, SE, FE, Crisp, Nova, Evo) names
another product unless the asked model has it: an iPhone 17 Pro had been the lowest "iPhone
17", and Instant Pot Duo Plus and Duo Crisp passed for the Duo. Units read one way, so 27",
27-inch and 27 in. are "27 inch" and 6Qt and 6-quart are "6 quart" ("7-in-1" keeps its in);
before this no Best Buy row matched "Dell S2725QC 27 inch 4K monitor". A maker's model number
in the query (letters and digits, six or more: S2725QC, OLED65C5PUA) identifies the item when
the title or the page's identifiers show it, a different model number in the title rules it
out, and a title without one is unconfirmed unless a series name in the query (C5, S90F)
confirms it. A phone a title sells through a carrier (Verizon, AT&T, T-Mobile and others) is
left out unless the query names the carrier: Bing listed carrier iPhones at their monthly
price ($25.81 against $879.00). A price under a quarter of the row's own regular price is
checked. When versions split the offers and none was asked, the summary gives no single
lowest; the variant line gives the lowest of each version.

When a store's search page gave nothing (refused now, not asked because it refused minutes
ago, timed out), the first line says how many stores were read and names the others with why
("4 of 6 stores read; Walmart and Target not asked: refused 6 minutes ago"), and the summary's
lowest says "of the stores read". A page that answers HTTP 200 with a bot check ("Robot or
human?", "Press & Hold") is a refusal. A failed read names its cause. A stock line keeps the
page's words and says the store it names, which Target chose, only as `[the reader's own
store is withheld]` ("Only 2 left at [...]"); when
Walmart's page data says in stock and its card text says otherwise, the row says both.

A category question ("a 65-inch OLED TV at most $1,500") names no product. `CategoryQuery`
(`products/category.py`) holds the words and the features every row must show;
`category_service.research_category` reads each store's search page once, keeps rows with
every feature that are not accessories, bundles or another condition and fall within the
price bounds, and groups them into distinct products by brand, series and size ("LG C5 65")
or by a model number, which joins its series group when it holds that series and size
(OLED65C5PUA joins LG C5 65). Each product row gives its lowest store-page price and store
(an aggregator-only price is labelled), how many stores list it and the specs its titles
state (size, resolution, panel, refresh rate, year); the summary gives how many products
match and the cheapest three, never one "the" product. `offers` asks it when the product kind
gets `query` instead of `model` (`hearth offers product --query "65 inch OLED TV" --features
OLED --max-price 1500`); both together are refused, and a `make` given with `query` is one
more word every title must show. On 2026-11-26 that call returned 14 distinct 65-inch OLED
TVs under $1,500 from six sources in 22 seconds.

Round 3 (2026-11-26, after the twelve shopping tasks still answered 4 of 12 on round 2).
A game, software or an accessory names itself first and carries the asked model as a
trailing or bracketed label; the product's own titles name it at the head
(`products/head.py`). The rule takes the tightest run of title words that holds the model
without its brand, steps back over the brand, and counts the words before it that are not a
condition, carrier, year or number: none is the product's own title; three or more is
another product; one or two are another product when a separator (" - ", ":", "(") sets the
model apart and, for one word, nothing but label words (Edition, Digital, Exclusive) follow
it. "Donkey Kong Bananza - Nintendo Switch 2" and "Minecraft - Nintendo Switch 2" are other
products; "Nintendo Switch 2 Console", "Restored Nintendo Switch 2 System" and the edition
console "Nintendo Switch 2 The Legend of Zelda 40th Anniversary Edition" are the product, as
is Best Buy's brandless "Switch 2 System" (a title that leaves out the brand and starts with
the rest of the model, two words at least). A matched title that names one of the call's
label products ("... Gaming Console with Mario Kart World", beside Target's "Mario Kart World
- Nintendo Switch 2") is a bundle, and a camera "with 28-70mm ... Lens" is the lens kit, not
the body. NFKC had spelled "™" as "TM", so Newegg's "Nintendo Switch™ 2 System" read
"switchtm 2"; marks are removed first. A colour or storage size that only some titles state
(the Switch 2's "256GB") no longer splits variants, as a lone colour already did. The
round-2 code had matched 33 offers for "Nintendo Switch 2", its six cheapest rows all games
at Target; the live call on the new code matched 13 offers at 5 stores (lowest $499.00 at
Walmart, median $499.99 of 11 store-page prices) and left out 72 bundles, 62 other products
and 45 accessories. On the saved pages those 13 are 12 consoles and Newegg's $54.99 "Switch
2 Camera", which a part word does not catch and the far-below check keeps out of the
summary.

The first search carries the asked features that narrow it as a person types them: storage,
size, colour, "unlocked", Wi-Fi or cellular (`products/wording.py`; "Apple iPhone 17 256GB
unlocked"). When no store page shows the product after the product pages settled the
undecided rows, each store that read is asked once more with the other wording (features
dropped if they were sent, added if they were not), only while 50 seconds remain, and the
queue still reads a store at most twice; the call's cap is 15 reads. The first line says
what was searched and why a second wording was or was not sent. On 2026-11-26 the iPhone 17
call used the second wording at 6 stores and found no store-page offer with either wording
(48 seconds, 12 reads), so it says "none with a store page"; the Sony WH-1000XM6 black call
did not need one. So far the second wording found a store-page offer in 0 of 1 call.

A size or capacity in a kind-of-product query ("65 inch", "6 quart", "512GB") is required on
every row whether or not features are given, and a TV's size class without its unit
("Samsung 65 Class S90H") reads as its size. The live "65 inch OLED TV" call left out 10
rows without "65 inch" and showed none under 65 inches. A number with a unit (8000Pa, 120Hz,
6.5 inch) is never a series or a model number; a label is the brand and the series as the
title writes it ("Roborock Q7 L5", "Roborock QV 35S"), the brand and the model number, or
the brand and the first words of the title cut at a comma or a product word, and keeps a
size only when the question names one. The robot-vacuum call's summary, "8000PA $119.99 at
Walmart" before, now reads "Roborock Q7 $119.99 at Walmart; Roborock Q10 $149.99 at Target;
Roborock Q10 $169.99 at Best Buy". A kind-of-product row sold with an add-on (a protection
plan, a speaker) is a bundle there too.

Who sells it comes from each store's own field: Walmart's seller (an absent one says
nothing), Best Buy's server data (Apollo's SSR transport script marks each rendered product
1P or 3P), Newegg's page data (`window.__initialState__` names a marketplace seller and
leaves Newegg's own items empty), Target's "Sold & shipped by", and Bing's merchant: a
marketplace seller on a marketplace platform ("eBay US" included), the shop itself
otherwise, and unsaid for a retailer that mixes its own and marketplace offers (Walmart,
Amazon, Best Buy, Target, Newegg, Macy's) or a delivery app. B&H's cards state no seller. On
the saved Switch 2 pages: Best Buy 3 sold by the store and 1 marketplace seller (the $638.43
"Choose Your Game Bundle"), Newegg 9 and 27 with 17 unstated, Bing 5 shops and 28 unstated.

Best Buy's grid is not fixed here; its cause is in the shared reader. The search page lists
18 cards, and the snapshot holds the first four filled and 14 skeletons (product link "#",
an empty title, a price drawn as "Loading..."). The page's server data carries the 14 SKU
ids, conditions and contents but no names or prices. A read that waited 42 seconds on the
page for a sixth filled card timed out, with the ad-host list on and again with it off (it
had refused only doubleclick, googleadservices, demdex and adsafeprotected requests), so the
cards fill only once they scroll into view. The reader's one scroll pass (12 steps in at
most 4 seconds; 4.0 seconds on the read above) moves on before their requests return, and
text stability sees nothing change, because a skeleton's text is stable. The fix belongs in
the settle and scroll pass (`engine/settle.py`), outside this package.

Stock and pickup for a ZIP are not available. On the six stores' search pages and their
data read on 2026-11-26 no link or parameter sets a store or ZIP: Walmart's data names the
store and ZIP it picked from the network location (a pickup store and a ZIP of its own choosing) and its
only store parameter sits in ad click links; Target prints "Ship to <ZIP>" and its filter
links carry none; Best Buy's server data leaves its store and ZIP undefined and its facet
links carry none; Newegg and B&H only ship. Choosing another store needs each page's
location form, which hearth does not fill. The reply and the CLI help say so, and the note
names the stores whose pages picked a ZIP, never the ZIP: it comes from the reader's network
location, not from the page's content.

Round 4 (2026-11-26, after the third run of the twelve tasks answered 6 of 12). A store's
search page that refuses the public reader had ended that store for the call, and Amazon was
not a source, while a single `scrape` of the same pages already went through the owner's own
browser when the owner had set that up. A `[[connected_shops]]` entry, though, was written
for product pages: an automatic read of such a shop opened product pages only, and a search
ran only when the owner asked for it. A search through the owner's browser runs in their
account and lands in its history and recommendations, so the product kind takes it only for
a shop the owner opts in separately, in its own table, off by default:

```toml
[connected_offers_search]
origins = ["https://www.amazon.com"]   # each also a [[connected_shops]] entry
```

The opt-in means that product calls may run that shop's search as the signed-in owner, up to
the shop's `automatic_reads_per_hour`, and that the queries appear in that account's history.
It is a table, not a key of the `[[connected_shops]]` entry, because that entry refuses keys
it does not know: a client from main given such a key failed to load config.toml
(`ValidationError`), while with the table it loaded and computed the same fingerprint as
without it (checked 2026-11-26). The table is outside the policy fingerprint, and the health
answer is unchanged.

When a store's search page is refused, blocked or times out on the public reader (a
remembered refusal counts) and the store is an opted-in connected shop with a search route
in the catalog (Walmart, Target, Amazon), the same search address, as the catalog rebuilds
it, is read once through the connected route (`products/owner.py`, `owner_reads.py`,
`owner_rows.py`); Amazon, whose search answers the public reader with 503, is asked no other
way. The connected browser admits this read as a new kind of automatic read
(`after="offers"` in `connected_browser/service.py`): only for an origin in both
`[[connected_shops]]` and `[connected_offers_search]`, in either access mode; only that
shop's search or product route; never navigating to another search; counted against the
origin's hourly allowance like every automatic read. Grants, protected sites, identity
withholding, the hourly caps, host policy and the MCP opt-in (`allow_mcp`) are unchanged,
and nothing is clicked or typed. At most one search page and one product page of a store go
this way in a call (a product page only for a row read this way whose card leaves an asked
variant open, as for the public reader); they run one at a time, as the connected browser
allows, and count toward the call's read cap and deadline. A store the public reader read is
not read again, there is no second wording through the owner's browser, and a store without
the opt-in is never read this way, whatever any-site mode allows for single pages.

Rows come from the connected reader's own search cards (`engine/shop_listing.py`): one line
per tile with its product link, price, rating and delivery or pickup promise. The product
kind keeps the title, the price, the link and a free-shipping promise; a rating and a
promise answer for the account's saved place and are dropped, and the page's location line
is never read. A seller is stated only where the card states it (an Amazon search card does
not). Each such row reads "$348.00 at Walmart, through the owner's browser", the sources line
says the same, and a note says the store was read through the owner's browser, which answers
for the account's saved place, and that the place is not shown. The first line counts such a
store as read. When the read is not made or fails it says why after the public refusal
("Walmart: refused (perimeterx check), and its hourly allowance of reads through the owner's
browser is used up"; not connected; met a check too; not granted). When the owner has
connected shops, the first line says once which stores could be read through the owner's
browser once set up for product-call searches, naming `[connected_offers_search]` and
`docs/CONNECTED_BROWSER.md`, "Set up a shop": a store the public reader refused that is not
opted in, and Amazon when it is a configured shop without the opt-in (otherwise Amazon is
not mentioned). With no `[[connected_shops]]`, no connected browser, or an MCP call without
`allow_mcp`, the kind behaves as before: on the saved pages of rounds 2 and 3, eight of nine
replies were byte-identical to main, and the ninth differs only by a grouping fix of this
round (a model number holding two series, QN65S85HA for S85H and S85HA, had joined whichever
group set order gave; it now joins the longest). Tests drive the real `offers` tool and the
real connected browser with a fake public reader that refuses named stores and fails if
asked for amazon.com, and a fake extension that answers only the expected search address and
fails on any other read. Walmart, Amazon and Target each in three states: not configured (no
read; the hint for a refused store, nothing about Amazon), configured without the opt-in (no
read, the hint once), opted in (the read, marked, one hourly slot, no account detail in rows
or notes). A second Walmart call in the hour spends a second slot, and the used-up allowance
is said and opens no tab.

### Job postings

`src/hearth/jobs/` answers job searches: postings for a title across job sites and, with
`employer`, that company's own board, joined across sites. It is a package with one entry
function, `jobs.service.research(query, read) -> JobReport`, and a text and JSON renderer
(`jobs.render`). It answers as the `offers` kind `job` (`daemon/offer_jobs.py`), and on the
CLI as `hearth offers job "senior backend engineer" --destination "San Francisco, CA"
--features AI`. Twelve real job tasks with the general tools on 2026-11-26 ended 5 answered in
about 65 calls: list pages came back as text whose cards lost their links, a company board
looked complete at 10 postings a department of 634, search results pointed at postings gone
minutes later, and closed federal postings read as current. Career advice, pay statistics and
company reviews stay ordinary research.

The query (`jobs.contracts.JobQuery`) holds `query` (every word must be in a posting's title
once spellings and short forms are folded the same way on both sides, so "senior backend
engineer" finds "Sr. Software Engineer, Back-End" and not "Backend Engineer"; see Matching
below), `employer`, `destination` (`City, ST`, a state, or `remote`), `radius_mi` with a
city (without it a city means its 25-mile area; 0 keeps the city alone), `min_price` (yearly pay), `start` (posted on or after), `features` (words or phrases
each posting must show in its title, its card's text, tags or grade; "AI" is not found in
"OpenAI"), `limit` (default 10, at most 20) and `sort` (`newest`, the default, or `pay`).

Sources, measured 2026-11-26 through the public reader with the paid fallback off:

| Source | Asked | Address | Rows from |
|---|---|---|---|
| Greenhouse | with `employer` | `boards-api.greenhouse.io/v1/boards/<name>/jobs?content=true` | the board's JSON: every posting with its description and departments and `meta.total` in one read (634 of 634, 9,576,980 bytes in 3.4 s); pay where a description states it; a board over 24 MB is read again without descriptions |
| Ashby | with `employer`, no Greenhouse board | `api.ashbyhq.com/posting-api/job-board/<name>?includeCompensation=true` | JSON with salary components, else a range stated in the description; the feed has no paging and may be up to 24 MB |
| Lever | with `employer`, none of the above | `api.lever.co/v0/postings/<name>?mode=json&limit=100`, then `&skip=100` | JSON, `salaryRange` or a range stated in the description; the whole feed of a large board passed 5 MB, a page of 100 was 1.9 MB |
| SmartRecruiters | with `employer`, none of the above | `api.smartrecruiters.com/v1/companies/<name>/postings?limit=100`, then `&offset=100` | JSON with `totalFound`; no pay; an unknown company answers 200 with `totalFound` 0, so an empty feed is no board |
| USAJOBS announcements | a feature, or a query word, is a four-digit occupational series (2210) | `data.usajobs.gov/api/historicjoa?PositionSeries=…&StartPositionCloseDate=<today>` | JSON, no key: the full pay range, grade, open and close dates and the announcement's status; it held postings opened the day before |
| USAJOBS | without `employer` | `www.usajobs.gov/search/results/?k=…&l=…` | card Markdown: agency, place, open and close dates, "Starting at" pay and grade, "1 – 25 of 170" |
| Remote OK | `destination` remote | `remoteok.com/api?tag=` | JSON with yearly pay numbers (0 when not stated) |
| Indeed | always | `www.indeed.com/jobs?q=…&l=…`, first page only | the `mosaic-provider-jobcards` page data: the pay line as shown, dates, an `expired` flag; further pages redirect to a sign-in page |
| SimplyHired | always | `www.simplyhired.com/search?q=…&l=…` | `__NEXT_DATA__`, `resultCount` and a cursor per further page |
| Built In | always | `builtin.com/jobs?search=…&city=…&state=…&country=USA`, `/jobs/remote` | card Markdown; dates from the page's own tracking call, short descriptions from JSON-LD; no total |

linkedin.com is never asked. ZipRecruiter answered one search (its cards are Next.js data with
an active flag and pay marked visible or not) and refused the next read in the same session
with a Cloudflare challenge (HTTP 403), so it is not asked. Lever and Ashby looked like network errors in the reader before
this work: both answered with JSON larger than the 5 MB cap. The board name is the employer
lower-cased without spaces ("Anthropic" is `anthropic`); a host that answers 404, or an empty
board feed, moves the search to the next, any other answer ends it. When no system has a
board, the reply says so in one line and names the systems once. It does not name the
employer's own careers address: no page the kind reads links to it (measured 2026-11-26 on a
Microsoft call: Indeed's cards hold only Indeed's own `/cmp/` pages and `/rc/clk` click
redirects, SimplyHired's `companyPageUrl` was empty, Built In links its own company pages). Glassdoor, levels.fyi and Y
Combinator's board answered an earlier probe and are not asked yet. Probed on 2026-11-26 with
a plain GET: Recruitee (`recruitee.recruitee.com/api/offers/`, 404), Workable
(`apply.workable.com/api/v1/widget/accounts/workable`, 404) and BambooHR
(`bamboohr.bamboohr.com/careers/list`, a redirect to the vendor's home page) could not be
checked with a real tenant, and Eightfold's address needs the employer's own host and domain,
which the lower-cased name does not give; none is asked.

Indeed answers its further pages (`&start=10`) to an anonymous reader with a redirect to
`secure.indeed.com/auth?...branding=page-two-signin` (measured 2026-11-26). In the job reader
that redirect, refused as leaving the site, was the `Failed · Indeed (Read failed: network)`
of 16 of 26 calls in the twelve-task check while Indeed's first-page rows were shown. Only the
first page is read now, and Indeed's source line says the rest needs a sign-in. A refusal of
the first page (a challenge, HTTP 403) is remembered for ten minutes, as for every source.

A board feed is read up to 24 MB, not the reader's 5 MB page cap
(`request_context.larger_feed`, JSON bodies only, used by the job reader for board feeds).
Measured 2026-11-26 through this reader: OpenAI's Ashby feed of 876 postings was 15,341,410
bytes in 3.2 s with `includeCompensation=true` and 14,646,220 bytes in 2.8 s without it.
Neither fits 5 MB, so the feed with compensation is read (it priced 23 of 24 matching rows;
without it, 2 had pay, both from a job site); 24 MB leaves half again that board's size. The
feed is parsed in a worker thread.

The USAJOBS search page loads its results with its own POST after it opens; the original
public read that the other sources get lets a page send only GET requests, and showed the
search form without results (684 characters against 25 cards from an ordinary read of the same
address), so that page alone is read as an ordinary scrape: live only, fresh, no paid fallback,
no browser recovery (`jobs/reader.py`).

Reads go through the car offers read pool (`daemon/offer_reads.PublicReads`): two at a time,
two per host, spaced, and a refusal remembered for ten minutes. A call reads at most 12 pages
in 100 seconds, 50 seconds a page. Every page of an employer's board is read inside those caps;
a further page of a job site or of the USAJOBS search is read only while fewer postings match
than `limit`, at most four of them and only with 25 seconds left. Each source line says how
many postings the source states against how many were read ("Greenhouse board 634 of 634
read", "Indeed 45 of 2,375 read"); a source that states no total, or states fewer than were
read (Indeed's "8 of 5", 2026-11-26), says only what was read. Both numbers come from one
function (`jobs/lines.py`). What was not read is said on that source's line ("page 2 not
read: Indeed sends further pages to its sign-in page", "page 3 not read: read reached its
deadline"); a failure line appears only for a source that gave no rows.

**Pay from the posting.** A Greenhouse board is read with its descriptions (`content=true`):
measured 2026-11-26, that priced all 76 of Anthropic's matching staff rows, 87 of
Databricks' 143 and 13 of Airbnb's 22 from the descriptions (the rest were postings outside
the US that state no pay). For the shown rows (at most `limit`) whose employer posting is on
Greenhouse and still states no pay, the posting itself is read: on a Greenhouse-hosted board
its record
(`/v1/boards/<name>/jobs/<id>?pay_transparency=true`: `pay_input_ranges` in cents, or the same
words in `content`), else the employer's own page that the board links to. Measured
2026-11-26: Stripe's record 8417797 has no "$" in its content and empty `pay_input_ranges`,
while its stripe.com page says "The annual US base salary range for this role is $224,000 -
$336,000"; Anthropic's hosted record 5490979008 has `pay_input_ranges` 32000000 - 48500000
"Annual Salary:". At most 8 such reads, two at a time, records before pages, each started only
while 20 seconds of the call remain, in their own pool of up to 8 a host. Ashby and Lever feeds
already carry each posting's whole description and structured pay, and their per-posting
records add nothing, so they are not read again. Pay is taken only from words that state it
(`jobs/pay_words.py`): a clause, or a label of at most six words on the line just above
figures that open their own line, that names pay (salary, pay, compensation, wage, base,
rate) and not a benefit (bonus, stipend, 401(k), budget, match), with a range of dollar
figures (a salary-sized range without a period is yearly) or one figure with its period.
Airbnb's pages put "Pay Range" on one line and "$212,000—$265,000 USD" on the next, which the
clause rule alone missed on 6 of 6 reads. A posting page may follow a redirect between a host
and its www. name: Databricks' addresses (`databricks.com/...?gh_jid=`) redirect to
`www.databricks.com`, which the same-host rule refused on 6 of 6 reads ("4 not read: error"
in the check). A posting read that gives no pay says why in a few words: refused, timeout,
redirected off the site, gone, or "the employer's page is an app" when the page shows fewer
than 150 words (Databricks' postings read 585 to 650 words under headings that differ from
the board's titles, so the title is no test). The summary says how many rows' pay came from
the posting itself; the row names a source only when the pay is not from the first link.
Only the pay is kept.

**Matching.** Spellings and short forms fold the same way in the query, titles and texts:
Back-End, Front-End, Full Stack, Dev Ops, machine learning, artificial intelligence,
information technology, C++ and C#; Sr., Snr., Jr., Eng., Mgr., Dev.; SWE is software
engineer; PM is a manager only when product, project or program is among the other words;
and for nursing (the twelve-task check's K2, where "registered nurse new graduate", "new
graduate nurse" and "nurse residency" matched nothing while the postings read "New Grad RN
Resident", "Graduate Nurse" and "RN Residency") registered nurse is RN, new grad and new
graduate are one word, graduate nurse and nurse or RN resident or residency are a new-graduate
RN, and residency beside RN is a new-graduate program. "Resident" alone is not folded: beside
RN it was a nursing home's residents and a contract's "local resident". A four-digit number
from 0001 to 2299 in a query without `employer` (federal series run 0006 to 2299) is matched
as a feature, not a title word, and asked of the announcement API: "IT specialist 2210"
equals "IT specialist" with the feature 2210. A feature is found wherever a title word is, so
this loses nothing; a note names it a federal series only when the API lists postings in it.
While fewer than `limit` postings match by title, a posting whose title holds every query word
but one and whose card text or description holds that one, not negated within three words
("no new grads"), is a close match: marked, and listed after the title matches. A level word
(new grad, entry, intern, junior, senior, staff, principal, lead) must be in a matching title
and is never the word a close match lacks; a kind word (part-time, seasonal, contract,
temporary, full-time) may be in the title or the listing's job types; a new-graduate,
entry-level or intern query takes no posting that asks for a year or more of experience (run 3
gave "10 match (9 close)" for "new graduate registered nurse" in Austin, nine of them
experienced contract roles; the same call now gives the one new-graduate posting). With no
match, the reply names up to five titles read that hold the query's head noun, its last word
that is neither a level nor a kind ("associate" in "Costco warehouse associate"), or says none
does, closest first (query words held, then
five-letter stems, then shared letter triples), each with its source, and the call still
fails as before.

Only pay a posting states is kept, exactly as posted; a pay line that says it is estimated is
left out. For the floor, the sort and the summary,
hourly pay counts 2,080 hours a year, monthly 12, weekly 52 and daily 260. `min_price` is met
by the top of a stated range ($120,000 - $160,000 meets $150,000); a posting without stated
pay, or one stating only "Starting at" a lower figure, counts as "pay not stated", not as a
match. A row whose range starts below the floor says so ("range starts at $120,000") and comes
after the rows whose whole range meets it. The pay sort is by the same yearly top, and the
header says "sorted by the top of the stated range".

Listings join when a source numbers them alike (the USAJOBS card and its announcement share
the control number) or when the employer (legal suffixes dropped), the title (folded as
above) and a place agree, a place by a shared city or by both being remote. A listing that
could join two jobs, or would put two listings of one site in one job, stays apart. The
employer's own posting leads its links, then the sites that list it. When the employer's
board was read in full, a job site's listing for that employer that the board does not hold
is left out as "not on the employer's board". Listings of one job whose posted dates are
more than 14 days apart show both, each with its source (the check's K1: Cresta's board
2026-03-01, Built In 2026-11-21), and the job sorts by the first in link order, the
employer's own. A posting is shown only from a list read in this call. One whose list says it is closed (an announcement with any status but "Accepting
applications": in the 2026-11-26 sample 49 of those 50 carried a past expire date; Indeed's
`expired` flag) or whose closing date has passed is dropped and counted
as "closed or gone".

A place fits when a city the posting names is the asked one or within its area, when its
state is the asked state, or when the posting is remote for `remote`. A city's area is
`radius_mi` straight-line miles, 25 when it is not given and none at 0, from the Census place
points (San Francisco's point is in the Pacific, so its central ZIP stands in): Microsoft's
Redmond postings were 30 "elsewhere" for Seattle in the check and are 12 miles from it. The
header says "within 25 mi of Seattle, WA", and a row outside the city says how far it is
("Redmond, WA (12 mi)"). A named city the place points do not hold is counted apart as
"place not located". Remote postings seen for a city are counted apart ("remote, not in the
place").

The reply is one header line (postings read, distinct after joining, matching and how many
of those are close matches, how many state pay, and the sort when it is by pay), one summary
line (count, stated pay and how much of it came from the posting itself, the median and middle
half of the yearly midpoints of stated ranges, newest and oldest posting date, and when more
match than are shown, the five places and five teams with the most matches: a posting that
names several cities counts in each; teams come from the board's departments or teams), then
rows:
title, "close match" when it is one, employer, place or remote, pay as posted (with the site
it came from when that is not the first link), where a range starts when that is below the
floor, federal grade, date posted (both dates when its listings disagree), closing date when
stated, the employer's own link first
and where else it was seen. With no match, the closest titles read. Then what was left out
and why, the source lines with what was not read, the reads for pay, the one line for an
employer on no board system, sources that gave nothing and why, failures and refusals of
sources that gave no rows. `--json` gives every matching posting
compactly, each page read named once with postings pointing at it by index. A recruiter's or
hiring manager's name, e-mail or phone is never kept: descriptions are read only for words,
cut to 1,500 characters, with e-mail addresses and phone numbers removed, and never shown.

**Round 4 (2026-11-26): pay as stated, open postings, more rows.** Run 3 found every pay on
a board hearth reads directly matching the company's page, and job sites' chips that did not:
Microsoft's Redmond rows all said "$119,800 - $261,000 a year" where the posting states a U.S.
range ($119,800 - $234,700) and a separate San Francisco Bay area and New York range
($160,200 - $261,000); an Expedia chip's top, $295,000, is a performance ceiling over a
$184,500 - $258,000 cash range; an electrician's chip said $30 - $60 an hour where the body
says $38 - $70.

- *Pay by place* (`jobs/pay_words.py`, `jobs/ranges.py`). Every pay statement in a posting's
  words is read with its sentence. A ceiling ("up to", "top of the range", on-target earnings)
  is its own value, shown beside the range and never its top. A posting city takes the
  statement that names it or a place within 30 miles of it, else the one U.S. or national
  statement; when that leaves more than one range, the row says "range spans several
  locations" and shows each (Databricks' four zone ranges for a "Remote - California"
  posting). A range whose own period follows it ("$38-$70/hr") is pay without a pay word;
  "cash" is a pay word; per diem is a benefit. Board descriptions are read this way when the
  board is parsed.
- *A chip checked against the posting* (`jobs/posting_pay.py`, `jobs/posting_apply.py`). A
  matching row priced by a SimplyHired or Built In chip has that site's posting page read;
  its body is the text under "Full Job Description", above "Our Most Similar Jobs". One read
  serves every matching row of the same employer and chip, each resolved for its own place:
  on the Microsoft call one page priced 17 Redmond rows at $119,800 - $234,700 a year. The
  row says "from the posting", or "from a posting with the same figures"; Indeed's pages
  answer with a Cloudflare challenge and are not asked, so an Indeed row with no readable copy
  keeps its chip. A page that says the posting expired leaves the row out ("closed when its
  page was read"). Reads stay at 8 a call, two at a time.
- *Figures*. The median and the middle half rest on rows whose range is for the row's place;
  a range that spans several locations, a ceiling alone, one end of a range only, and a
  contract or per diem rate (said apart with its range) are left out, and the header says how
  many the figures rest on and why ("pay figures rest on 25 (3 range spans several
  locations)").
- *Open postings*. Every row has its posted date; a row older than 90 days says "N months
  ago, may be closed" and sorts after current rows.
- *Features* (`jobs/described.py`). Board rows carry their whole description, so a feature is
  "without" only where the description was read; a job site's row whose listing does not show
  it is "not known (description not read)". The posting reads left under the cap go to such
  rows and settle them on the page's words. On the Microsoft sponsorship call: "descriptions
  read for 8 of 53, the rest judged on listing text alone", 8 without sponsorship, 45 not
  known (it was "22 without sponsorship" from listing text alone).
- *Rows* (`jobs/rows.py`). Five rows in full, then one line each (title, place, pay, posted,
  address) while the reply stays under 6,000 characters, then the count of the rest: on the
  Anthropic board at `--limit 20`, 21 rows in 5,987 characters, where 20 rows were shown before.
- *Destination*. "San Francisco, CA or remote" takes the city's area and remote postings; the
  job sites are asked for the city and Remote OK for the remote ones. The tool's description
  is unchanged (3,826 characters with its schema).
- *Time*. `--employer Stripe --limit 8` took 47 s: 2.4 s for the board's data and 0.7 s to
  parse it, job sites done at 11.2 s, then eight posting pages on stripe.com one after another,
  35.4 s. The board rows' pages are now read as soon as the board is parsed, beside the job
  sites, and as a glance (`request_context.glance`, no scroll pass): 39 s, the same pay on the
  same rows. The three-second spacing per host is kept, and is now most of what is left.

### US housing listings

Use `hearth offers home_rent` or `home_sale` (add `--state sold` for recent sales). Homes are
live inventory behind search forms spread over several sites, and a page read gives card
text, not rows: on 2026-11-26 agents answered about 4 of 12 housing tasks with the general
tools in 59 calls and about 246,000 characters. So housing is a kind of `offers`; rent law,
tax rules and market reports stay ordinary research.

`destination` is a ZIP, `City, ST` or `Neighbourhood, City, ST`. `beds` is one number or
`[low, high]` (0 is a studio; the CLI takes `--beds 3:`), `baths` a minimum, `features` a
few words every listing must show ("in-unit laundry", "parking"); a listing that does not
show a feature could not be checked, it is not a match. Prices are whole USD, monthly for
rent. `sort` is `price` (default), `newest` (sold homes default to it) or `price_per_sqft`.
`limit` is 10 by default and at most 20.

Sources and how they read, measured live on 2026-11-26:

| Site | Kinds | Search address | Rows from |
|---|---|---|---|
| Redfin | rent, sale, sold | ZIP only (`/zipcode/<zip>/…/filter/min-beds=…,max-price=6.5k`); city and neighbourhood pages need its own numeric id | JSON-LD per home (address, beds, floor size, price); the card adds baths, a range, "N units match", feature words and the sold date |
| Zillow | rent, sale, sold | `/<city>-<st>-<zip>/`, `/<city>-<st>/`, `/<hood>-<city>-<st>/` with `searchQueryState` filters; a ZIP whose city no other site named, and every sold ZIP, use `/homes/recently_sold/<zip>_rb/` (and its `for_rent` and `for_sale` siblings, not yet read live) with the bounds checked locally | Next.js page data: units, buildings with a starting price per bed count, days on Zillow, sold date |
| Trulia | rent, sale | `/for_rent/<zip>_zip/`, `/for_rent/City,Hood,ST/`, `2p_beds`, `0-6500_price` | Next.js search data; nearby homes come in a separate list and are not read |
| HotPads | rent | `/<zip>/apartments-for-rent`, `/<hood>-<city>-<st>/…?beds=2&price=0-6500` | JSON-LD item list; a building's price spans every unit size |
| Zumper | rent | `/apartments-for-rent/<city>-<st>/<hood>/2-beds/under-6500`; no ZIP pages | The page's preloaded state, with the site's neighbourhood per listing and amenity names |
| Rent. | rent | `/<state>/<city>-apartments/<hood>-neighborhood/2-bedroom_max-price-6500`; no ZIP pages | Next.js listing data and each listing's match for the filter; neighbourhood ids per listing |

apartments.com (no listing text), realtor.com (HTTP 429) and padmapper (network error) are
not asked. Craigslist renders its results by script and is not asked. A ZIP is read first
on the sites that take one; Zillow, Zumper and Rent. then use the ZIP's city as most of the
ZIP's listings on those sites state it. Zumper and Rent. are not asked when none did. One read per site
for the first page, a second page of Redfin or Zillow only when the first was full, ten
reads at most, two per host, through the car offers read pool (spacing and the ten-minute
refusal memory included). A wall gives no rows, even when the walled page carries data; a
page that redirects to the home page or whose title names another place is a miss, said by
name in the source line, and so is an empty page (Redfin answered HTTP 202 with no text after
several reads on 2026-11-26, so an empty HTTP 202 is read once more after five seconds; Zillow
put up a PerimeterX check and Trulia answered HTTP 403 the same day, each after a few reads).
When no site gave a listing, the first line says so, with each site's reason and the time a
refusal is remembered until. Sold homes have a third source, MLSListings, the San Francisco
Bay Area MLS's public site: plain cards with the sale date, price, beds, baths and size for a
ZIP (`/search/result/zip/<zip>/recentlySold`); other regions have no rows there. Movoto's
guessed ZIP sold address answered 404, and the 2026-11-26 agent run found RealtyTrac's sold
rows undated, so neither is read.

A listing's place is checked by its ZIP (or, with `radius_mi`, by the straight-line miles
from the asked ZIP's centre to the listing's own point or ZIP centre), its city and state,
and for a neighbourhood only by the site's own data for that listing (Zumper's
neighbourhood name, Rent.'s neighbourhood ids, Zillow's strict results, Trulia's homes as
opposed to its nearby homes): neighbourhood pages also list nearby homes. A site whose
neighbourhood page lands on another place reads its city page instead, and Redfin reads the
ZIP that holds at least half of the listings the other sites place in the neighbourhood;
rows from those wider pages count as inside only when their own neighbourhood (Zumper names
one) or that ZIP places them there. The header says how each site was asked.

The same unit on two sites is one home with two offers: the street (postal spellings of
suffixes and directions folded), the unit and the ZIP must agree. A building-level row (no
unit) joins only with the same building; when in doubt, rows are not joined. A range address
("100 Example St E") joins a building at one number inside it when the building names
and ZIP also match. A unit is never merged into a building, but the reply shows it under the
one building row at its exact street number and ZIP. Each row says
whether its price is a unit's rent or a building's starting price ("from"), and the summary
counts them apart. The reply is one header line (listings read, distinct homes, in bounds,
could not be checked; for sold homes the dates the rows cover), one summary line over the
in-bounds homes (count, median, middle half and cheapest of unit prices, starting prices
counted apart, a breakdown by bedrooms, and for sales the median price per square foot from
five homes with square feet), then rows, then the source line. The summary says in words that
a starting price is a building's lowest advertised price for that size, not an available unit.
A row shows days listed from whichever site states them.

When `features` is asked and only the feature is left to check, the cheapest few such homes
get their own listing page read (one per site, inside the read cap): the page says the home
has it, does not (it names that kind of feature but never this one, such as on-site laundry
for in-unit laundry), or does not say; the header counts them. Zumper's and Rent.'s listing
pages were read live; other sites' pages are read from JSON-LD and short list lines.

`--json` carries the homes the text shows (the limit and the asked bounds apply the same
way) and the counts of all homes read. Each page read is listed once under a short key; each
offer has that key, its id and locator, and its claims as plain fields (units implied by the
field names). On the saved Example District pages the wave-1 dump was 617,861 characters for 46
homes; listing pages once and claims as fields made it 44,348 (964 a home) before the limit.
The car kinds still dump every claim with its full reference; the same change there means
listing each page once per report and grouping claims by row, in `cars/contracts.report_json`
and the car JSON tests. A listing agent's or landlord's name and phone
are never kept: descriptions are not read and any label with a phone or e-mail is dropped.

`home_check` places one home's asked rent or price among comparable listings: a unit's own
price (a building's starting price is not one unit's), the same bedrooms, inside the place,
baths within one and square feet within 25% when both state them. The reply gives the
position (below, within or above the middle half), count, median, cheapest, price per square
foot against the comparables' median, the nearest comparables, what was left out and why,
and says rough under eight comparables. With a listing address the listing's own page gives
its facts when the site lets the reader in; a refused page is named and the check goes on
from the attributes given. Rent or sale is the existing `topic` field; `sqft` is the one new
field.

Not built: `home_compare`. Each compared home needs its own comparables search (six or more
reads), so two to five homes in different places would pass the per-call read cap; and two of
the six sites refused their listing pages on 2026-11-26. Also out of scope for now: area rent
trends, building records and property tax records.

### CLI

`hearth scrape | batch-scrape | search | batch-search | map | crawl | changes | offers | unlock | passes | browser | mcp |
daemon start|stop|status | setup | doctor | stats | cache stats|clear | eval capture|run|baseline|compare`

`unlock <url> [--timeout S]` opens one window for a person to pass a check (see Unlock and
passes); `passes [--forget SITE | --forget-all]` lists or removes stored passes. Neither has
an MCP tool: a window must only open when a person asks for it.

`scrape` and `outline` take `--first-page N`, the MCP tools' `first_page`.

### Library

```python
from hearth import Engine, ScrapeOptions

async with Engine() as engine:
    doc = await engine.scrape("https://example.com", ScrapeOptions())
```

### Docs library

Documentation an agent will consult repeatedly is mirrored as Markdown files in
`$HEARTH_HOME/library` (default `~/.hearth/library`), where the agent's own Grep, Glob and
Read tools work and `library_search` ranks sections.

```
library/
  AGENTS.md                    what is mirrored and how to search it (rewritten on every change)
  index.db                     SQLite FTS5 over each heading's own text, with file line ranges
  docs/<host>/<root>--<time>/  one generation of one mirror
    mirror.json                root URL, limit, depth, refreshed time
    index.json, index.md       the crawl's page list (done=true when complete)
    NNN-<page>.md              front matter (url, title, fetched_at) then the page Markdown
```

- **Scope.** A folder URL (`/tutorial/`) or an index page mirrors the folder and below. A
  page URL mirrors its named siblings: `/3/library/asyncio.html` mirrors
  `/3/library/asyncio*` (20 pages), not the whole standard library; a site root passes
  `/*`, the whole site. Every mirror passes its own `include`, so the crawl's default
  folder scope never applies to one. The crawl is the normal robots-aware, paced crawl.
- **Generations.** A mirror is its root URL. Every add or refresh writes a new timestamped
  generation, so MCP needs no overwrite permission and a failed or running refresh never
  removes live docs. The newest complete generation is live; older ones are pruned only
  once a newer one completes.
- **No completion hook.** Every library command prunes, applies the budget, and rewrites
  `AGENTS.md`; every search re-reads only pages whose size or mtime changed. A crawl that
  outlived its MCP call is picked up by the next command.
- **Budget.** `library.max_bytes` (default 2 GiB). When exceeded, whole mirrors are evicted,
  least recently searched first; the mirror being written is never evicted. Measured: 20
  asyncio pages are 0.4 MB, 30 standard-library pages 0.8 MB.
- **Discovery.** The full MCP set tells agents to search the library before the
  web; `AGENTS.md` in the library lists mirrors with folders and search commands;
  `hearth library path` prints the location. Agent configuration is never edited.
- **Search.** All words first, then any word. BM25 weights headings 4:1 over body text.
  Each hit names the heading path, `file:first-last` (1-based, matching the file), the
  source URL and a snippet, so an agent reads ~50 lines instead of a whole page.
- **Project sync.** `hearth library sync` (MCP `library_sync`) reads the project's direct
  dependencies at their locked versions: `uv.lock` (root package and dev groups) or
  `requirements*.txt`, `package.json` with `package-lock.json`, `Cargo.toml` with
  `Cargo.lock`, and `go.mod` (indirect requirements skipped). Transitive dependencies are
  not mirrored. Docs roots: docs.rs and pkg.go.dev URLs at the exact version; PyPI and npm
  metadata (registry lookups pass the same admission and private-address checks)
  otherwise. Read the Docs layouts, including custom domains, try the `<version>` and
  `v<version>` slugs before the unpinned URL; an attempt whose root page fails is removed.
  Measured: hearth's own 18 dependencies resolve in one dry run, mypy and zstandard pin to
  their versions, pytest-asyncio has neither slug and falls back to its latest docs.
  `library/pins/<project>.json` records which mirror serves which package and version;
  `AGENTS.md` lists them per project, and a synced project's mirrors count as used at its
  last sync, so eviction keeps them.
- **CLI.** `hearth library add|refresh|sync|search|list|remove|path`.

### Package changes

A model's knowledge of a library ends at its training cutoff. `changes` (CLI
`hearth changes <target> [--since YYYY-MM-DD] [--max-chars N]`) answers "what was released
since then, and what did the project say about it" from the registry and the project's own
GitHub releases, never from third-party changelog sites.

- **Targets.** `pypi:<name>`, `npm:<name>` (scoped names too), `github:<owner>/<repo>`, or
  the URL of a PyPI project page, an npm package page or a GitHub repository. A bare name
  is refused with the accepted forms: the same name exists in several registries, and
  guessing would be a silent mistake. The exception is a language, runtime or platform
  named alone: `python`, `node` (`nodejs`, `node.js`), `go` (`golang`), `rust`,
  `postgresql` (`postgres`), `kubernetes` (`k8s`), `php`, `ruby`. It gets the same release
  record `evidence` lists (section 10, Publisher records named by the question, fifth
  round), from the project's own data file, and a line naming where the project writes its
  notes (`changes github:nodejs/node --since ...`, `go.dev/doc/devel/release`, ...).
  `since` does not apply to it. The daemon reads it through `Reads.runtime`; the
  `ChangesRequest` and `ChangesReport` models are unchanged.
- **"What is the latest release" is answered briefly.** Without `since` (or with
  `since=latest`) the reply is four lines: the current version and its date, the previous
  release and its date, the source read, and "call changes again with since=<the previous
  release's date> for each release since then with its notes". The read is the same as
  before (twelve months back, GitHub notes included), so its ten-minute reuse is shared with
  a later call; only the reply is short. Measured 2026-11-27 on the same reports: requests
  4,003 characters before, 278 after; fastapi 5,955 and 278; httpx 645 and 266; react 5,955
  and 273; express 5,967 and 276; lodash 4,455 and 275. With `since` the reply is as before.
  Skipping the GitHub read when only the latest is asked would need the registry's version
  list without the notes, which `engine/changes` does not expose; left as is.
- **Where it runs.** A daemon endpoint, `POST /v1/changes`, with its own request and reply
  models (`ChangesRequest`, `ChangesReport`); no existing model or the health answer
  changed, so a session started before it keeps working. The engine reads through the
  adapters' `FetchContext`, so every request is admitted by host policy, paced, guarded
  against private addresses and subject to the per-endpoint cool-down: once the GitHub
  quota is used up, neither `changes` nor the GitHub adapter asks again until it resets.
  Only `pypi.org`, `registry.npmjs.org` and `api.github.com` are asked. Composing the tool
  in the client from existing calls was rejected: a scrape of an API URL takes the direct
  tier, which has no cool-down, and caches the answer for a day. The client renders the
  reply, as it does for `scrape`, so the size budget is a pure function of the report.
- **Versions and dates come from the registry.** PyPI: the Index API (PEP 691 JSON with
  PEP 700 upload times); a version's date is its first file's upload, a version is yanked
  when every file is, and the current version is PyPI's rule (the highest version that is
  not yanked, stable before pre-releases). The JSON API's `releases` key holds the same
  data, but PyPI's documentation marks it deprecated in favour of the Index API, which was
  also smaller (2026-11-18: fastapi 395 KB against 602 KB, numpy 2.88 MB against 3.79 MB).
  The release's own JSON (`/pypi/<name>/<version>/json`) gives the project links: the
  repository (a GitHub link first, funding links skipped) and a changelog link. npm: only
  the full package document carries publish times (`time`); the abbreviated install
  document has none, and a version document has no date. The full document is large
  (react 7 MB, `@playwright/test` 10 MB, typescript 16 MB, vite 39 MB, measured 2026-11-18)
  and is read uncompressed, as every direct read is, under a 64 MB cap; vite's took about
  1 s to download here. `time` keeps entries for unpublished versions, so only versions
  still in `versions` count, and npm's `latest` tag is the current version. GitHub
  repositories: dates are the releases' publication times, and the current version is the
  highest stable tag without a package prefix (`v1.37.2`, not `create-vite@9.3.4`).
- **Notes come from GitHub releases** of the repository the registry metadata names (100
  per page, at most three pages: anonymous clients have 60 requests an hour for every
  tool). Paging stops once a page reaches a day before `since`: the listing is ordered by
  creation, and on vite, kubernetes and fastapi a release appeared at most 0.51 days after
  one dated earlier. A registry version takes the notes of the release whose tag or title
  names it: `1.2.3`, `v1.2.3`, or `<package>@1.2.3` (also `-`, `_`, `/` and PEP 503
  spellings); a sibling package's tag in a monorepo (`create-vite@9.3.4` for `vite`) is
  not used. Notes keep the project's Markdown without HTML comments and GitHub's generated
  "New Contributors" credits. A project without GitHub releases is reported as such, with
  its changelog link when the metadata has one.
- **Order.** Newest day first; releases of one day by version, highest first: react
  published 19.3.1 and the backports 19.0.9, 19.2.9 and 19.1.10 within eight minutes on
  2026-10-14, and the newest release, whose notes are kept first, is then 19.3.1.
- **Pre-releases and yanked versions** are left out and counted, unless the current
  version is itself a pre-release. A GitHub release counts as a pre-release when it is
  flagged or its tag says so (`-beta.1`, `rc1`): maintainers publish some without the flag.
- **Fitting `max_chars`.** Every release keeps its version and date. Notes are split into
  blocks (a list item, a paragraph or a fenced code block, with the headings above it) and
  added in this order, each block only if it still fits: the newest release's blocks that
  mention a breaking change, a removal or a deprecation (or sit under a heading that does),
  then its other blocks up to half of the room left; the same breaking blocks of every
  other release, major and minor releases before patches; the rest of the newest release;
  then the other releases' blocks in the same order. A release that lost blocks ends with
  a marker naming its full notes, the reply says how many releases were cut, and when even
  the version list does not fit (it may take 60% of the room, less the newest release's
  first block), the oldest versions are summarised as one dated range.
  The words are `breaking`, `breaks`, `incompatib…`, `deprecat…`, `removed`, `removal`,
  `drop` or `remove … support`, `no longer` and `end of life`. The imperative "remove" is
  not one: in vite's and fastapi's notes it named internal clean-ups.
- **Replies are reused for ten minutes** per target and date, to spare the GitHub quota; a
  failure or a reply without GitHub's answer is not kept. The reply says when it was read.
- **Block detection off the event loop.** Every direct read judges its body for walls to
  pace the host; on vite's 39 MB document that took 3.1 s. A body over 1 MB is now judged
  in a worker thread, with the same verdict, so the daemon keeps answering meanwhile.

## 9. Daemon

On shutdown the daemon records its browser identities before closing the engine and
checks again before releasing its socket. The hidden browser already marks its profile
with the owner PID. Playwright chooses its own headless profile inside a daemon-specific
temporary directory with the same marker. Shutdown verifies the executable, profile and
process identity before sending a signal. A stop caller holds the old daemon's shutdown
receipt through socket replacement. A daemon predating receipts uses the existing socket
protocol. Doctor uses the same profile information to
report abandoned instances. The pytest guard also checks the specific directories created
by its session and runs in a separate process so it survives the runner being killed.

- `hearthd` serves FastAPI over `~/.hearth/run/hearthd-<hash8>.sock` (mode 0600). A home too
  deep for a Unix socket path keeps only the socket in a user-owned `/tmp/hearth-<uid>/`.
- A client that cannot connect takes a lock file, starts the daemon detached, and waits
  for `/v1/health`. The health response carries the code version, build and loaded policy
  identity; a client that sees a mismatch asks the daemon to exit and starts a new one.
- `/v1/reply/tools/{name}` returns finished text and the CLI failure flag.
  `/v1/reply/catalog/{tool_set}` serves the tool definitions. The existing raw routes,
  request and response models, health response and policy fingerprint remain compatible
  with pre-upgrade clients. Those MCP processes still run their own renderers. An eligible
  raw scrape, batch read or batch search can use its existing warnings field to remind
  a legacy process to restart. The daemon identifies the process by its Unix socket peer
  PID on macOS and Linux and adds the note once per PID during the daemon's lifetime.
  Legacy calls without a displayed warning field have no channel for that reminder.
- The build ID covers Python files. A data-only update takes effect in the running daemon:
  new browser reads load the current ad-host list, and search, batch search and evidence
  check the ranker file version before ranking new results. Cached results keep their TTL.
  Compose and SearXNG templates are read by `hearth setup`. Extension assets are staged by
  `hearth browser install`. A connected extension reloads a changed build after its current read.
- Exits after 30 idle minutes. Nothing runs when nothing is used.
- Health answers outside the browser lease. Request leases keep Chrome up between pages.
  Leases are counted on the event loop independently of the Chrome lock. Chrome uses the
  lock for launches, context setup and teardown. Health previously used the same lock and
  it waited on that lock: in a local load run at load average 40-47
  (`tests/support/daemon_load.py`: a flooded host, slow pages, batches and busy loops),
  lease waits reached 4.4 s and 30 of 150 probes took over a second, the client's limit.
  The other cause in that run was event-loop stalls of up to 2.8 s (see PageSnapshot).
  With both changes, alternating the old and new code under the same load (two runs
  each, load average 40-53), probes over a second fell from 13 of 150 per run (longest
  2.5 and 3.4 s) to none (longest 0.68 and 0.48 s).
- Pages share the browser tab pool. Within a batch, a host gets one pending initial
  navigation inside Chrome while other pages for that host queue outside the pool.
  As soon as the initial request has its host lease, another page may start setting up.
  The host gate still controls network dispatch, including redirects, spacing and
  concurrency. Timeout replies show reader wait, host wait when material, and time
  spent in admitted HTTP transfers or Chrome navigation. Evidence receipts include these
  timings beside started reads that ran out of time.
- `/v1/batch` takes up to 120 seconds from daemon receipt to finish the reads, including
  queueing. Each page still has its own active read budget. At the deadline the daemon
  cancels unfinished reads, keeps completed documents and marks each outstanding URL as
  timed out or unstarted. An unstarted page that shared its host with other pages of the
  same batch says how many and suggests a separate call or a smaller batch, because the
  queue it waited in was its own batch's. Legacy clients get an ordered JSON array. Clients that request
  `application/x-ndjson` receive indexed documents as they finish and restore input order.
  A client whose transfer ends early keeps the documents it received and reports the
  received count. The rendered batch path also streams indexed documents, followed by
  the installed daemon's finished reply in input order with passage deduplication.
  If the transfer ends early, the client renders its complete rows and names missing
  URLs as not received. The daemon cancels unfinished reads. A requested output directory
  gets an index covering every URL on completion.
- `/v1/evidence-read` reads an `evidence` call's pages with one wall-clock deadline counted
  from receipt of the page-read request, including queue time. On `/v1/evidence`, reads can
  start during search and the budget starts at search completion. Both reserve 0.25 s for
  the reply. They are the requests that watch their connection: when the caller goes away,
  the search and the reads are cancelled (section 10, Evidence for a question). A
  streamed batch also cancels unfinished reads when its connection closes. Other requests
  can finish after their caller leaves, and a finished read can answer the caller's retry
  from cache.
- Logs one JSON line per request to `~/.hearth/logs/hearthd.jsonl`, rotated at 10 MB,
  three files kept: host, tier, status, block kind, milliseconds, words, cache hit.
  No page content. JSON logs, rotated backups and process stderr logs are mode 0600.
- `hearth stats` reads the log: success rate by host and tier, block kinds, empty
  searches. `hearth doctor` checks Chrome, the daemon, the cache, a fresh daemon scrape of
  `https://example.com` (tier, status, milliseconds), PDF OCR (a sample line recognised in a
  fresh process; informational, it never changes the exit code), HTTP first (off, or how many
  recorded hosts are read over plain HTTP; informational), and one ordinary search query.
  `--verbose` adds the policy, routing and engine details and checks each engine individually.
  `--quick` lists configured engines without a query.

## 10. Search

- Backend: SearXNG JSON API at `search.searxng_url` (compose file in this repo, image
  pinned by dated tag, engine list curated).
- A query containing CJK characters is sent to `search.cjk_engines` when that is set, so
  English searches never pay for those engines.
- Each search asks SearXNG once per engine (`engines=<one name>`), concurrently, and
  hearth fuses the lists itself (`search/fusion.py`). SearXNG's merged JSON gives each
  result an unordered engine set and position list, so it cannot say which rank came
  from which engine; every better ordering measured needs those per-engine ranks. The
  engines are `options.engines` when given, else the enabled engines of the requested
  categories; `categories` is not forwarded, because SearXNG adds every engine of a named
  category to an `engines=` list.
- A search does not wait for a stalled engine. An engine with no answer
  `search.straggler_wait_s` (2.5 s) after the search began is given up once most of the
  engines asked (more than half) have answered with results: its request is ended and
  its health line reads "no answer within 2.5 s". With fewer answers the search goes on
  waiting, one answer at a time, so two engines are always both waited for. Measured
  2026-11-19 from SearXNG's own statistics over two days: the five default engines answer
  in 0.5 to 1.1 s at the median and 0.8 to 2.0 s at the 95th percentile (naver is the
  2.0). On an agent run that day 14 of 58 searches took 4.0 s, each waiting out one
  engine's timeout at SearXNG's 4 s (yandex mostly), against a median of 1.7 s. Thirty
  searches side by side with a 2.0 s wait, in five minutes when no engine stalled, were
  no faster (1.32 s against 1.40 s at the median) and gave up a slow but live naver
  once, so the default is 2.5 s: the wait is for the bad minutes, and should cost the
  good ones nothing.
- An early cutoff for the packaged engine mix (2026-11-20). When the engines asked are
  exactly the packaged four (duckduckgo web, yandex, yahoo, naver; or these and swisscows
  on a SearXNG not restarted since swisscows left the list) and the
  search has no site restriction, explicit engine list, `deep` or search syntax, the wait
  ends 0.2 s after four engines including duckduckgo web and yandex have answered with
  results, or, with only duckduckgo web, yandex and yahoo, at the later of 1.35 s after the
  start and 0.3 s after the third answer. Any other mix keeps the rule above. DuckDuckGo
  Web and Yandex supplied the most unique top-five results in the recorded known-item and
  research searches, so neither is ever cut; naver is the usual straggler. Measured: all 48
  known-item cases kept their ranks (a three-engine cutoff demoted three, so it is not
  used); no gold string was lost on the 80-question evidence replay; search inside live
  evidence went from 1.45 / 1.70 / 2.33 s to 1.19 / 1.40 / 1.93 s (p50 / p75 / p90); the
  80-question agent run scored 77 right against 76, with p90 11.7 s against 18.4 s and the
  median unchanged (6.95 against 6.80 s, within run-to-run spread).
- Fusion merges the lists and puts them in the formula's order, which is SearXNG's own.
  A page's rank in one engine is its 1-based place in that engine's list (SearXNG's
  `positions`) after that engine's own duplicates are removed.
  `score = len(ranks) * sum(1 / rank)`. Ties break on the best rank, then the engine
  requested first, then the URL. Every result is kept for the ranker, with its
  per-engine ranks.
- **Order.** A small learned model (`search/ranker.py`, weights in `search/ranker.json`)
  reorders the fused results, and `max_results` cuts after that. It is 200
  gradient-boosted trees of at most 23 leaves, evaluated in pure Python
  (`search/trees.py`; about 6 ms for 100 results on the maintainer's machine), so hearth
  carries no numerical dependency. Per result it reads
  (`search/features.py`): each engine's reciprocal rank and whether that engine
  answered; how many engines listed the page, counting the three that draw on Bing's
  index apart from the others; the formula's score and place; how the query's words are
  covered by the title, the snippet and the URL (and BM25 over the results of this
  search); the kind of site (documentation, Q&A, code host, paper, forum, blog host,
  video, social), the URL's depth and length, how many results share the host; and the
  shape of the query (search syntax, code-like, versioned, a question).
- The model orders only searches that asked the engines it was trained on (the default
  general engines), or all but one of them, and got an answer from at least two. An
  engine taken off the list since training is ranked as one that failed (Swisscows,
  below). Any other search (other
  categories, the CJK engines, an `engines=` list) keeps the formula's order, as does a
  query with no word at all and a hearth whose model file is missing. Until 2026-11-30
  that included every query with no ASCII word (Cyrillic, Greek, CJK, Arabic, Hebrew):
  the tokenizer read only `[a-z0-9]` (Words in every script, below). `hearth doctor --verbose` says which order default searches get, so a changed
  engine list does not switch the model off silently. The model sees the query as the
  engines did, with the `site:` prefix the `site` option adds, and the lists are fused
  in the model's engine order, both as in training.
- **Language.** hearth sends SearXNG a `language` with every engine request: the caller's
  `lang` when given; otherwise none for a query whose letters and digits are all ASCII,
  and `all` for any other query (`search/parsing.py`). Without one SearXNG applies
  `search.default_lang: "en"` from `searxng/settings.yml`. What the value does depends on
  the engine (SearXNG 2026.11.14 engine code):

  | Engine | What `language` does |
  |---|---|
  | yahoo | Yahoo's language filter, cookie `sB=...&fl=1&vl=lang_<code>`, for 31 codes (ar, bg, cs, da, de, el, en, es, et, fi, fr, he, hr, hu, it, ja, ko, lt, lv, nl, no, pl, pt, ro, ru, sk, sl, sv, th, tr, zh); any other code, `all` and `uk` included, is `lang_any`, no filter. A region (`de-DE`) picks one of 38 regional Yahoo hosts. Unset: `lang_en`, English pages only. |
  | duckduckgo web | Nothing: the engine sends no locale or region. |
  | yandex | `lang=<code>` for ru, en, be, fr, de, id, kk, tt, tr and uk; nothing for any other code. Unset: `lang=en`. |
  | swisscows | `locale`: the code as given when it is bare or names one of its 39 regions, else a likely region for it; `all` is `en-US`. Unset: `en`. |
  | naver | Nothing: the search URL in hearth's settings has no language. |

  `lang` must look like what SearXNG accepts (`^[a-z]{2,3}(-[A-Za-z]{2})?$` or `auto`;
  `UK` is read as `uk`). SearXNG answers anything else with HTTP 400, which failed every
  engine of the search, so the tool now refuses it. It is one option under one name in
  MCP (`search`, `batch_search`, `evidence`) and on the command line (`--lang` on
  `search`, `batch-search` and `evidence`; `search` had none before 2026-11-30).
- **Why a query in another script got unrelated results** (2026-11-30). `hearth search
  "антигравійна плівка передня частина авто Львів ціна" -n 6` put yahoo's pages first and
  between the others (adult sites in the owner's run, a New Hampshire business registry
  page in the reproduction), with yahoo reported ok. hearth sent every engine the query
  unchanged (no search syntax, so no rewrite) and no `language`. Built by SearXNG's own
  engine code for that query, yahoo's request was
  `https://search.yahoo.com/search?p=<the query, UTF-8 percent-encoded>&iscqry=` with the
  cookie `sB=v=1&vm=p&fl=1&vl=lang_en&pn=10&rw=new&userset=1`; yandex's
  `https://yandex.com/search/site/?text=<query>&lang=en&...`; swisscows'
  `https://api.swisscows.com/v5/web/search?...&locale=en&...&query=<query>...`; duckduckgo
  web's and naver's carried the query and no locale. Yahoo received the words intact:
  for the queries probed its suggestions repeated them (`плівка поліетиленова` for
  `плівка`, `погода киев gismeteo` for `погода Киев`). Under the English filter it answered 10 of the 12 questions of
  `evals/search/multilingual.yaml` (two Ukrainian, Russian, Greek, Japanese, Korean,
  Arabic, Hebrew, German, Polish) with ten pages none of which named the subject, the
  Chinese one on topic and the French one with nothing. For the Russian and Polish ones
  every page was about the query's first word alone (`как`, `jak`). The same day it also
  answered 4 of 15 English questions with unrelated pages, three of them about one of the
  question's words (`set`, `run`, `PG`). With `language=all` (`vl=lang_any`) Yahoo
  answered single probes of the Korean, Greek, Hebrew and German questions on topic, and
  in the second multilingual run below the six non-Latin questions it had answered
  unrelated before on topic (9 or 10 of 10 pages each), before it began answering HTTP
  errors. The reported Ukrainian query stayed unrelated with `all` in both probes (Stack
  Overflow pages about caching, the same list it had given the Hebrew question, then
  Speedtest pages), as in the owner's run with `lang: "uk"`, which yahoo also sends as
  `lang_any`. With the question's own code (`de`, `ja`) it answered on topic. So the
  cause is the English default applied to a question that is not in English, which
  hearth now changes for queries with non-ASCII letters, and for some queries Yahoo
  itself, which the off-topic rule below handles. The engine settings are unchanged: a different `default_lang` would change
  every English search as well, and this fix needs no SearXNG restart.
- **Words in every script** (`search/words.py`). A word is letters, digits and their
  marks in any script, joined by the marks the ASCII pattern kept inside a word (`c++`,
  `node.js`, `asyncio_run`). Han, Kana, Thai, Lao, Khmer and Myanmar, written without
  spaces between words, give overlapping character pairs. Latin, Greek and Cyrillic
  letters lose their accents and case (`ΜΟΥΣΑΚΆΣ` is `μουσακασ`, `Crème` is `creme`). On
  ASCII text it returns exactly the ASCII pattern's words. It replaces that pattern
  wherever it was used: the ranker's features, the requested-period check, passage
  selection, the evidence checks and data rows. The ranker is not retrained, so a query
  whose letters and digits are all ASCII keeps the ASCII pattern for itself and for every
  title, snippet, address and page it is matched with: its features are the ones the model
  was trained on, words of other scripts in a result stay invisible to it, and its order
  does not change. Before, a query with no ASCII word had no terms and kept the formula's
  order, and an accented query was read in fragments (`Wärmepumpe` as `rmepumpe`, `crème
  brûlée` as `cr`, `me`, `br`). Now such a query is read in its own script and the model
  orders it, although it was trained on English queries only.
- **Off-topic engines** (`search/topic.py`). An engine none of whose results shares a word
  with the query, while another engine's results do, is reported `off-topic for this
  query` (not ok), and every page it listed goes below all the others; the model ranks
  the whole list as it was trained to before that move. Only words that can name a topic
  count: four or more characters, or a character pair of a script without spaces, so
  `как`, `jak` or `für` on a page about something else do not make it relevant. A query
  word matches a result's word with the same first five letters (`термопасту`,
  `термопаста`), and an address word whose consonants agree with it, so an address spelled
  in Latin letters for a Cyrillic or Greek word counts (`antigraviyni-plivki`,
  `mousakas`). A page whose title is in another language than the query keeps its place:
  the rule judges an engine only when all its results miss, and a title in a neighbouring
  language (Russian for Ukrainian) or a transliterated address is a match. A page that
  names the subject only in translation does not match. There is no list of sites and no
  rule for a language.
- **Measured** (2026-11-30) with the multilingual check (`evals/tools/multilingual_search.py`:
  12 questions in 11 languages and 7 scripts; a result is on topic when its title,
  snippet or address contains one of two or three forms of the subject), live and on the
  recorded engine answers of each run replayed through both versions, so that the
  engines' run-to-run changes do not count:

  | First six results on topic | main `6f0d881` | This change |
  |---|---:|---:|
  | Live, one run each, an hour apart | 43 of 72 | 72 of 72 |
  | Answers of the first run, replayed | 43 of 72 | 71 of 72 |
  | Answers of the second run, replayed | 65 of 72 | 72 of 72 |

  On the first run's answers the formula's order for every query with a non-ASCII letter
  gives 53 of 72, the model with words in every script 71. Latin: on the recorded answers
  to 15 English questions (the three below and 12 drawn with seed 20261130 from
  `evals/ranking/queries.jsonl`), main and this change give the same first ten results
  for all 15 and the same first twenty for 14; the one differs at place 18, where a yahoo
  page went below the rest. Yahoo was off-topic for 4 of the 15. "PostgreSQL 18
  asynchronous I/O", "Python 3.14 free-threaded build release notes" and "Federal Reserve
  FOMC statement October 2026" gave the same first ten on both versions with both runs'
  answers; live, five of the first six addresses were shared, because the engines
  answered differently (yandex timed out in the first run and answered in the second, and
  yahoo listed other pages). The stored ranking evaluation (`evals.ranking.score` over
  `~/.hearth/ranking`) was not rerun for this change.
- **Requested period.** After ranking, results with comparable dates and enough
  topic overlap can exchange positions when a query specifies a year, calendar
  date, current, latest, today or this week. The period in a title, URL or explicitly
  dated opening takes precedence over the listing's publication date. The positions
  of undated or off-topic results stay fixed, and ties keep the base order. This uses
  dates the search already received and sends no extra queries. Deep search can also
  compare dates from its completed reads. Results display available dates and mark
  an earlier stated period or listing date. An earlier publication date alone says
  when a page appeared.
- For an explicit three-item comparison such as “Compare the capacities of A, B and C
  using the annual reports”, run one ordinary search per item, carrying through the
  common metric, trailing constraint and caller options. Alternate results across the
  three ranked lists and skip repeated URLs. If all three lists are empty, try the
  original question. With deep search, read from the combined order under one deadline
  and move unreadable pages down within their item's list. Evidence uses the same
  discovery path. The parser handles the English list forms in
  `search/comparison.py`; other wordings follow the ordinary path.
- **Deep search.** `deep=true` reads the first `search.deep_results` results (default 10)
  of that order through the engine: cache first, then the usual ladder under host
  policy, with the paid fallback refused and no archived or open copy taken (a copy is
  read after the deadline, and every blocked result of every deep search would be sent to
  the archive). Each read is a glance (section 5, Settle): the page as it stands once it
  is still, without the scroll pass and without waiting out a challenge; a render is never
  written to the page cache, a site API's answer or a file read whole is (section 5,
  Glance). All reads share one deadline,
  `search.deep_timeout_s` (default 10 s), and two searches read at a time. The same
  model then orders every result again, now with page evidence for the ones that were
  read: whether the page is readable, its length, how much of the query its text covers
  (whole page, first 1,500 characters, best 900-character passage), quoted phrases, the
  title, BM25, code blocks. A result that was not read has that evidence missing, which
  the model was trained to expect: every training query is shown with nothing read, with
  the first 5, 10 and 20 read, with everything read and with random subsets. A read that
  ends in a timeout, a rate limit, a failed site API or an unavailable proxy route says
  nothing about the page and counts as not read. When at least three reads, and half of
  those that came back, fail with errors, the cause is this machine (no network, a
  crashed browser) rather than that many dead pages: those reads are not used and the
  response carries a warning. A deep search also warns when fewer than half the pages
  supplied ranking evidence or when an admission queue kept any page from being requested.
  It counts reads held at host admission, reads held by the reader queue, reads unfinished
  after site work began, and rate limits when present. Host admission includes pacing and
  policy checks. An unfinished wait before any transport reached a host slot is marked `Deep read: not requested` with its queue
  and a suggestion to scrape the address separately. These pages supply no ranking
  evidence. Warnings keep the response out of the search cache so the next search can
  read again. Each result that was read carries `page` (status, block kind, words),
  rendered as `Page: read, 1,840 words`, `Page: nearly empty, 12 words` (under 25 words
  the ranker counts a page as unreadable) or
  `Page: unreadable, blocked (cloudflare_challenge)`, so an agent does not open a dead
  link. A readable page also gives its result the passage that best matches the query,
  selected at 1,200 characters, and the page's dates (an update, an effective date, a
  period, and a note when that period is earlier than the one asked for). They travel in
  the result's `snippet` on lines marked `Page passage: ` and `Page dates: `, the wire form
  older clients, the search cache and the eval scorer read (`snippet_parts.py`); the reply
  prints the engine's quote, the passage and the dates as three lines, bounded at 600,
  1,200 and not at all. From 2026-11-23 (commit `6f1091a4`, which bounded the reply's lines)
  to 2026-11-30 the reply cut the joined field at 600 characters: on
  `hearth search "Python 3.14 free-threaded build release notes" --deep -n 4` the four
  stored snippets held 1,344 to 1,446 characters, each with a passage (none of these pages
  gave dates), and every reply line ended at 603 characters in "… (truncated)", the
  engine's quote taking 216 to 356 of them. Now the same search prints passages of 1,054 to
  1,190 characters, none cut. A search without `deep` prints what it printed before.
  Where the model does not apply, a deep search keeps the formula's order and moves
  the unreadable pages below the rest. `search.deep_timeout_s` is at most 15 s, so that
  ten deep searches in one batch, reading two at a time, fit the batch deadline.
  In an offline fixture with default pacing and the 10 s budget (2026-11-24), ten fast
  pages on distinct hosts all finished in under 0.1 s. Ten fast pages on one host gave eight
  reads in 10.01 s, with two still in host admission. Five competing callers filling
  the eight-slot reader pool gave one read in 10.00 s, with nine still in the reader
  queue. With no competing callers and nine responses taking longer than the budget,
  one read finished in 10.02 s and nine had started a site request. Counts and timings
  matched before and after the diagnostic change. The old receipt gave the same
  1-of-10 warning for the last two cases and no warning for the two skipped starts.
- A readable deep result keeps its engine snippet and can append a labelled page
  passage selected against the query (the item's query for a comparison). The selector
  has a 1,200-character budget over the same first 60,000 characters already used for
  ranking. A publication date from the read takes precedence over a listing date.
  When available, the listing also shows the effective period or update date from the read.
  [Research tasks and measurements](../evals/research/README.md).
- Measured 2026-11-18 on the ranking eval (`evals/ranking`: the candidate pages of a
  query read through hearth and graded 0 to 3 by a judge model; nDCG@10; an unreadable
  page counts 0), on 223 queries from a private query log that is not part of the
  repository, which the model was never trained or tuned on. The formula scores 0.583 there. The model, with 95% intervals:

  | Search | nDCG@10 over the formula | Unreadable page in the first five |
  |---|---|---|
  | Formula | | 9.1% |
  | Nothing read (every search) | +0.140 [+0.122, +0.159], better on 192 queries, worse on 30 | 7.5% |
  | Deep, first 5 read | +0.169 [+0.150, +0.189] | 1.9% |
  | Deep, first 10 read | +0.189 [+0.169, +0.210] | 0.1% |
  | Deep, first 10, only the pages back within 10 s, simulated from the eval's own read times | +0.164 [+0.145, +0.184] | 4.1% |
  | Deep, first 20 read | +0.210 [+0.190, +0.232] | 0.0% |
  | One engine down, nothing read | +0.140 [+0.126, +0.155] against the formula on the same lists | |

  The model is trained on 272 public and 505 private queries. 78 more private queries
  were left out: over a tenth of their pages were still waiting for a read or a grade.
  The deep rows assume the pages are read; what a deep search gets end to end is measured
  further down.
- How the model got here. The first three models used settings set by hand (lambdarank,
  200 trees of at most 7 leaves). The first, trained on 272 public and 163 private
  queries, scored +0.080 with nothing read on its 69 held-out queries. The second had 300
  private queries: on 131 held-out queries the two stored files differed by +0.015
  [+0.005, +0.025] with nothing read. A third, with 498 private queries, was no better
  than the second on 215 held-out queries (nothing read +0.001 [-0.006, +0.007], first 10
  read -0.003 [-0.008, +0.002]) and was not shipped: more queries of this kind had
  stopped helping.

  The settings were then searched (2026-11-18). LightGBM, XGBoost and CatBoost were each
  tuned for 20 minutes by five-fold cross-validation on the 777 training queries (67, 29
  and 32 finished trials), with model size capped at 600 trees and 31 leaves or depth 6,
  and each library's best settings were scored again on two other splits. The value is
  the mean of the gain with nothing read and with the first ten read: +0.1301 for the
  hand-set recipe, +0.1385 for LightGBM, +0.1384 for CatBoost, +0.1383 for XGBoost. On
  the 223 held-out queries, fitted on the same training queries and compared with the
  hand-set recipe with nothing read: LightGBM +0.010 [+0.002, +0.018], XGBoost +0.010
  [+0.002, +0.018], CatBoost +0.006 [-0.002, +0.015]. The three reach the same level, so
  LightGBM's settings were taken (`PARAMS` in `evals/ranking/train.py`): its trees need
  no converter and are the smallest, 200 trees of 23 leaves against 500 of depth 6. The
  stored file against the one before it, on the same 223 queries: nothing read +0.012
  [+0.004, +0.021], first 10 read +0.009 [+0.000, +0.017], first 20 read +0.011 [+0.003,
  +0.018]. Three tree libraries stopping at the same value suggests the learner is no
  longer what limits the order on these features.
- Deep search end to end, measured 2026-11-17 with the first model on its held-out
  queries, with fresh reads and the 10 s deadline. Ten pages read at once slow each other
  in one browser: a full read took a median of 13.6 s then, against 6.6 s with three at
  once, 2 to 4 s of it in the
  scroll pass, and a challenge page was waited out for 15 s. Glances cut both:

  | Reads | Machine | Pages read of 10 | Searches that read at least half | Reading adds, over the instant order |
  |---|---|---|---|---|
  | Full | also reading five pages at a time for another job (81 queries) | 2.4 | 16 of 83 | +0.019 [+0.011, +0.028] |
  | Glances | the same | 4.5 | 35 of 81 | +0.028 [+0.011, +0.046] |
  | Full | that job paused (24 queries) | 5.9 | 17 of 24 | +0.023 [+0.005, +0.045] |
  | Glances | the same | 7.4 | 19 of 24 | +0.032 [+0.011, +0.057] |

  On the same queries the order from glances was no worse than the order from full reads
  (+0.008 [-0.007, +0.025]). A deep search takes about 11 s either way. So today reading
  adds about +0.03 to the instant order, not the +0.06 it adds when all ten pages are read:
  the pages are still read in a browser, ten at once, and a busy machine halves what comes
  back.
  What did not help: reordering by a neural reranker over titles and snippets was worse
  than the formula (three models, -0.08 to -0.10); a 4-billion-parameter model reading
  the pages scored +0.007 alone and added +0.006 to plain text matching, at 55 s a
  query. No model is run at search time.
- The weights are trained by `evals/ranking/train.py` on the public queries
  (`evals/ranking/queries.jsonl`) and on two in three of the queries in a private query
  log that is not part of the repository, which are closer to real use: on the held-out
  queries a model trained on both was better by +0.014 [+0.007, +0.021] with nothing read in a five-fold test. The third
  private query is the test set, drawn by a hash of the query's ID and never trained or
  tuned on (`pool.held_out`). Only the weights are in the repository: the private queries
  and the pages read for them stay outside the repository, and the model file holds
  thresholds and leaf values over the features above, no query text or URL. The
  trainer builds its rows through this same fusion and feature code, and refuses to write
  a model unless hearth's evaluator reproduces the trained scores and `rank` reproduces
  the trained order on every query.
- Results are normalised, de-duplicated by canonical URL, and carry the engines that
  returned them. Merged pages keep the longer snippet, the first title and date present.
  A result attributed to another engine than the one asked is dropped: SearXNG answers
  an engine name it does not know with its default engines. An engine's crawl age at the
  start of a snippet ("4 days ago · ...") is removed: it reads as the page's date (a 2023
  paper was "4 days ago") and is stale once cached. An absolute date there is the engine's
  claim about the page and is passed on.
- One page under two addresses is one result (`search/same_page.py`, 2026-11-30): after
  ranking, two results with the same host, path and title, one address's query
  parameters including all of the other's, are merged at the better place, under the
  shorter address, with both engines. `hearth search "jak odnowić dowód osobisty Kraków
  wniosek" -n 6` listed `bip.krakow.pl/?dok_id=66764` first and the same page with
  `&lid=1000188164&vReg=2` fifth; replayed from the same engine answers, main listed the
  copy fourth and this change lists the page once. Another value of a parameter
  (`?dok_id=70000`), another title or another path keeps two results apart.
- SearXNG's `duckduckgo web` engine fails ("parsing error") on every query with search
  syntax: a quoted phrase or a `word:` form such as `site:github.com` or `RuntimeError:`.
  Measured 2026-11-17: 0 of 75 such queries answered, all 49 answers were to plain
  queries, and 45% of 10,931 real agent queries use that syntax. When the query sent to
  engines (including the `site:` prefix the `site` option adds) matches `"` or `\w:`,
  that engine alone gets the plain words: `site:`, `inurl:`, `intitle:`, `filetype:` and
  `ext:` are removed with their values kept, remaining quotes and colons become spaces.
  Its health line then reads `ok (asked for the plain words)`. That is a note, not a
  warning: the rewrite happens on 45% of real queries and nothing is wrong with the
  search. The site filter still applies to its results.
- **Swisscows left the engine list** (2026-11-30). It answered no search from this
  machine: "access denied", HTTP 402 from api.swisscows.com, on every search of two
  sweeps that day (20 of 20, 15 of 15). Measured as `AGENTS.md` asks, on a throwaway
  SearXNG with this branch's settings and engine suspension off, so that every query asked
  it: 20 known-item cases of `evals/search/cases.yaml`, three seconds apart, each asked
  with and without it, in two sittings an hour apart (13:28 and 14:29).

  | Sitting | Swisscows answered | Found in the first five, with it | Without it |
  |---|---:|---:|---:|
  | 13:28 | 0 of 20 (HTTP 402) | 20 of 20 | 20 of 20 |
  | 14:29 | 0 of 20 (HTTP 402) | 20 of 20 | 20 of 20 |

  The ranking model was trained with it as an engine and a feature (`rr:swisscows`,
  `fail:swisscows`). A search that did not ask it is ranked as one where it failed
  (`ranker.unasked`), which is what the model saw on every search before; replayed from 63
  recorded searches of the two rounds (the twelve multilingual questions three times, 18
  English searches, 9 others), the first
  ten results without it equal those with it failing, except one search whose two copies
  of a page this change merges (One page under two addresses). Two engines missing would
  be a mix the model has not seen, so that keeps the formula. The shared SearXNG keeps
  asking it until it is restarted with these settings.
- Each engine is reported ok or not from its own request: the exception type when the
  request failed, the reason in its own response's `unresponsive_engines`, or
  `off-topic for this query` (Off-topic engines, above). One engine's failure does not
  fail the search. Only when every request fails does the
  response carry the backend warning (connection failed, or an invalid response).
- Zero results is reported with the list of unresponsive engines and is never cached.
  Non-empty results are cached for 15 minutes on the full parameter set.
- `scrape_top=N` scrapes the first N results through the engine, each within its own
  character budget. `fallback` is passed to those reads as `scrape` takes it: unset follows
  `[fallback.firecrawl] enabled`, `false` refuses a paid read (2026-11-26: a test agent's
  `search --scrape` made a paid Firecrawl read with no way to refuse it). An unset
  `fallback` is left out of the search cache key, so keys made before it existed still hit.
- One daemon-owned client limits searches (and inventory reads) to two in flight; a
  search holds its slot while its per-engine requests run together, so SearXNG sees at
  most two requests per engine at once. All callers share a bucket holding two search
  starts. It starts full and refills by one start every `search.min_interval_s` (default
  two seconds). With both slots available, a burst can start two searches immediately.
  Sustained demand then admits one more search every interval. A cache hit spends no
  start. The pacing lock is released before waiting for engine replies, and queue time
  is outside the individual HTTP timeout.
- In a paired live run on 40 public questions (20 SimpleQA, 20 news, seed 20261120),
  each daemon received 12 questions singly, 16 in pairs half a second apart and 12 in
  triples. Each scene also ran through the search-only endpoint. Evidence median / p90
  in seconds went from 2.06 / 3.57 to 2.55 / 3.79 singly, 3.95 / 5.43 to 3.08 / 4.93
  in pairs and 4.45 / 7.07 to 3.67 / 5.49 in triples. Search-only p90 in triples went
  from 4.83 to 2.84. The default five engines returned 400 answers per arm without a
  reported failure. At 4,000 characters the gold string appeared for 33 questions on
  the previous pace and 35 with two starts, with no losses. A later experiment on the
  same connection stopped on a Swisscows rate limit under the previous pace.
- Batch search preserves input order and each query's failure/health information.
  Its 110-second deadline retains completed results, marks unfinished queries timed out,
  and cancels their work. Optional scraping shares the engine's browser and host limits.
  Text output shares a 60,000-character budget. Structured responses are capped at 1 MB
  per query before daemon serialization; oversized documents retain bounded excerpts,
  continuation offsets, route provenance and provider/credit attribution.

### Primary records in search

Search and evidence can list an SEC filing document first. The query must lead with an
exact issuer name or ticker and identify one reporting period. A repeated year counts
once. Different years, conflicting periods or a second form reference leave the order to
the engines. An explicit 10-K, 20-F, 40-F or 10-Q allows free text about products,
segments, regions, customers or any other subject once the issuer, form and period are
identified. When a subject comes before a trailing form, the SEC directory already read
for the lookup can identify a second filer named directly before that form.

Without a form, a quarter or full year needs a financial subject. A reported figure such
as revenue, margin or cash flow qualifies even with unfamiliar segment names. Financial
results or results attached directly to the period also qualify. A bare quarter, product
launch date, earnings-call schedule, forecast, comparison to a peer or figure attributed
to another filer leaves the engine results first. “Annual report” itself requests a
statement. It and full-year results can select any of the three annual forms if exactly
one filing matches. This includes “fiscal 2026 full year results” and combined
fourth-quarter and full-year announcements.

A bare year needs fiscal-label confirmation when the issuer uses a non-calendar year.
If the fiscal year-end is missing, the explicit annual lookup retains its original
report-year rule and skips January through March closes. A standalone fourth quarter
has no ordinary 10-Q. A quarter-ended date must match the 10-Q's report date exactly.

For a numbered fiscal quarter, count back from the issuer's fiscal year-end month and
day. Allow seven days around the nominal close for 52/53-week calendars. A December 31
calendar with a nearby annual filing corroborating it can resolve a fiscal label from
submissions alone. For other calendars, start-year and end-year labels are both possible.
Numbered quarters, inferred full-year results and explicit fiscal-year labels can use
one additional SEC request for a single XBRL concept, Assets. Its observations must agree
on the fiscal year and period for each candidate's accession, form, report date and filing
date. Missing evidence or multiple matches leave the engine results first. Related searches reuse
a confirmed label for up to the search-cache lifetime only if fresh submissions still contain
the same candidate filings. A results 8-K's event date and Item 2.02 identify an
announcement. Selecting its press-release exhibit would also require reading the filing's
exhibit references and establishing the period in the release.

The native lookup runs alongside the engines with a four-second deadline and at most
2.5 seconds of waiting after the engine response, including on a cache hit. All reads
and any fiscal-label confirmation share those bounds. Cold, the two or three paced reads
took 0.5 to 2.2 s on seven issuers and periods (2026-11-24); with the earlier 0.85 s the
filing was listed or not depending on how fast the engines happened to answer.

Search also uses the listing-based evidence companions below. These derive a link from
the results without querying a publisher. A company mention alone cannot start a native
lookup. Explicit search
syntax or a language or category filter keeps the original search response. With a time
filter the filing is added only when its filing date falls inside the window; the
listing-based companions stay out.
Site restrictions apply to any added record. A primary listing uses the existing title
field for its marker, so older clients can display it. It is listed without a page read
unless it enters the caller's requested `scrape_top` results.

### Evidence for a question

`evidence` searches for ten listings, leaves out the listings that are copies of an earlier
one, and gives primary listings the first reading slots within `pages`, followed by
the other listings in search order. A marked or named publisher can take a slot from
below the cutoff. The daemon reads the selected pages with one deadline, in the same
daemon call as the search (`/v1/evidence`, `read_set.py`; Reading the pages, Enough readings
and Reading while the search runs, below). Reads start one host at a time round: a
host's second listing starts after every other host's first, because it would wait for
that host's admission and pacing while holding a slot (2026-11-26: Best Buy's second listing
in one call never started). Which listings are kept first, and the reply's order, do not
change. The receipt identifies a page that hearth
did not ask for while waiting for host admission or reader capacity and suggests a separate
`scrape(url, query)` of its address. It says `timeout` with phase timings for a read
that ran out of time after site work began or whose phase could not be established.
A read dropped once enough pages were in hand says `not waited for`. When a host's
pause prevented a read, the receipt names the host and its UTC reset time. The hint
points to another source or a read after the reset.
Only successful reads supply page text. A reply with no successful reads and available
snippets opens with `Search snippets only`. Individual excerpts carry a `Snippet:` label,
including a snippet whose source also supplied a page passage. With
`urls` (up to five; CLI `--url`, repeatable) there is no search: the named pages are read
the same way, their given order stands in for the search rank, and no snippets exist, so
every source speaks through its passages. Every listing can supply an engine snippet,
including listings below the page limit. Source numbers follow the listings as shown, so a
failure in the reading receipt refers to the same number as a quotation.

In any-site mode, the installed tool can pass a supplied URL's public result to
`AfterCheck`, the same connected-browser fallback that a single scrape uses. Each call
can make up to two connected attempts, one at a time, inside the existing deadline and
hourly limits. The public result is retained if the connected read runs out of time.
The source line identifies a connected reading as `connected_browser`.

When a listing identifies a publisher record, evidence can read a distinct address for the
same subject in the second slot, or the first when the result limit is one. An EDGAR filing document identifies an exact accession.
If several issuers appear, a single issuer landing page must agree with the filing's CIK.
A single NHTSA vehicle overview identifies its model-year recall lookup. Both preserve the
first listing and the source limit. A site restriction also applies to the new address.
Language, category and time filters keep the engine's original list. Explicit URL lists
keep the caller's selections. The [official reader reference](../src/hearth/engine/adapters/README.md#search-pages-and-data-addresses)
lists the supported record, form and native API addresses.

Evidence uses the focused scrape selector on each reading within a share of the reply.
Named rows and their column labels, adjacent unit captions and supporting quantified
prose can enter cross-source ranking together. When passages elsewhere on the page
compete with a focused table, oversized tables supply individual rows with their column
labels and captions. A plan card can keep a short description and promotion alongside
the displayed price and billing unit. A single supplied URL can use the whole available
passage budget for its focused selection.

The shared passage selector builds candidates in each page. Evidence weights each distinct
question term by how few matching blocks across the result set contain it. A year, number
or edition can distinguish the requested row in a list of similar entries. The source title
supplies subject context. The learned search rank and a read through a site API both raise
a passage's standing. A short lead or release heading can compete on its own. Search
quotes that overlap the page can identify a supporting paragraph and its continuation.

The selector spends one character limit across all sources, including headers, delimiters
and the reading receipt. Compact passages cost less. It favors new question terms and
stops taking weak matches. A page search marked `[Primary source]` or whose publisher
domain matches a name or address in the question gets first opportunity when it has a
matching passage. Matching primary quotations appear before the other sources. When
an aggregator supplies the figure and the listed primary page is unread, one line
beside the quotation gives the address and the reason from the reading receipt.
Other sources are ordered by the strength of their selected evidence. For a question
asking for an amount, fee or rate, a passage must state an amount in its own text.
An amount in an enclosing heading or search result title cannot qualify an excerpt
that omits the amount.
Within a source, passages stay in page order, with heading paths, table labels and markers
for skipped words. Ordinary prose links show their labels. Each source provides its URL,
read method (including first-party API), and publication and update dates when supplied.
A chosen paragraph that opens by referring back ("As a result", "However", "This means" and
a few more connectives) is offered with the paragraph before it in the same section; without
room for both it is shown alone (Small replies, below).
When a long sentence splits at a word boundary, its preceding piece can supply the actor
for the selected action. Both pieces must come from the same paragraph.

Evidence uses the same splitter as focused scrape for oversized plain-text fences
(section 8), with smaller chunks to leave room for source headers and the receipt. A transcript paragraph stays fenced and keeps its heading. This
recovered a sentence from the archival viewer of an 1898 state entomologist report.
A full-date request can match a Spanish day–month–year date, as on the Segovia municipal
page. Focused scrape
can match the regular plural of a term in an unquoted phrase when that page has the plural
phrase but lacks the singular term. The table and form selector still gets the first
opportunity to return an exact requested row.

When several of the first five results describe a topic feed, dictionary lookup or
crossword index, their titles can repeat the question almost verbatim. Their passages
and snippets receive less weight. Up to two unread subject listings can contribute a
snippet first. The footer suggests reading the displayed subject pages together if the
snippets still lack the fact.

A question with a second explicit clause, such as “which comet did the mission reach, and
where was it discovered?”, gets a separate passage ranking for the second clause. Up to
two sources can contribute to that part within half the passage budget. The full question
then competes for the remaining space. When two read pages link to the same destination
and its path matches at least two question terms, an existing result there can contribute
its attributed snippet. Up to two additional URLs can appear above the passages with the
ranks of the pages that linked to them. These links use at most one ninth of the available
body and the caller can pass them to `evidence(urls=…)` for a separate read.
When no such links are shown, a read catalog that links directly to an unread PDF in
the first three results can supply the file address within the same link budget.

For a long query where fewer than two listings share half its terms, the footer suggests
trying shorter searches together, including local wording, if the fact is still missing.

**Disagreement in evidence.** A short line inside the untrusted evidence names the
competing values and points to their source numbers. For example, an album catalog may
say March 8 while a discography says March 9. If the search listing states a competing
date that the selected page passage omits, the client can include the attributed listing
within the same character budget. A mixed disagreement labels each cited figure as a
search snippet or page passage alongside the source number. A government publisher or a
site explicitly named by domain is identified
when available. The publishing body's own value comes first, named as its own page, each
source number carries that page's own date, and values about different subjects named in
one question are never compared (see "The publishing body's own page first" below).
For conflicting metric weights the line can also check a source's
parenthesized pound-to-kilogram conversion. When a single source labels the requested
weight with both whole pounds and whole kilograms, a discrepancy beyond whole-unit
rounding is also shown with that source’s printed value.

For labelled policy rates, per-share dividends, first-bag fees, per-seat prices,
holding weights and store counts, competing figures can qualify before the ordinary
passage budget fills. Each field compares like units and labels, such as the same
plan and billing cadence or the same baggage season. The summary attributes each
value to its publisher and reports a stated date when available. It also distinguishes
search snippets from page passages. The underlying quotations compete for the space
reserved for those figures. When the reply limit cuts off additional conflicting
values, the summary says so.

The matcher accepts explicit labels, units and full release dates. When a measurement
question specifies one model such as LX-3, a sibling labelled LX-2 in the same
specification cannot contribute a value. The matcher looks for a
capitalized place directly labelled with the requested administrative level. Aliases, different editions of a work, and nearby landmarks can make an apparent
conflict ambiguous. Counts merge same-publisher hosts and matching ten-word
passages around the value. Paraphrased syndication can escape that check, and the same
wording at independent publishers can merge.

On the Nov 20 panel of 40 SimpleQA and 40 news questions, the evening count-only
shortcut scored 73/80 at 7.0 seconds median for the complete agent turn sequence.
Turning that shortcut off scored 73/80 at 7.1 seconds. With the value check and
disagreement line the agent scored 76/80 at 6.8 seconds. It gained the aircraft
weight, soundtrack date and protest district against the evening run. The first two
answers cited the competing values. The district already appeared in both timers’
replies. The live queries and source order can vary between agent runs.

On an interleaved MCP replay using the same 80 recorded searches, page contents and
arrival times, both revisions retained 65 gold strings. Median tool time changed from
2.24 to 2.25 seconds. On the 64 research tasks the final renderer retained all 14
completed tasks on the original captured daemon replies. A fresh default-evidence
run completed 19. Both renderers completed the same 19 on those fresh daemon replies.

**A version question is about one package** (`evidence_names.py`). On the answers eval of
2026-11-19, "latest stable version of pydantic" at 1,200 characters quoted the PyPI page of
`stable_pydantic` ("Latest version: 0.1.0"): its name holds the question's word "stable",
the rarest word in the result set, as well as "pydantic", the commonest. In a question
naming a version or release, a result that is a PyPI project, an npm package or a GitHub
repository (its URL as `changes` parses it) whose name the question spells out, separators
aside, is the package asked about; a PyPI or npm result whose name contains that name and
more (`stable_pydantic`, `pydantic-core`, `@types/react`) weighs 0.1 of its standing in
every offer. A name that does not contain the asked one (`pytorch` for `torch`) is left
alone, and so is every GitHub repository: a project's own repository often extends the
package name (`redis/redis-py`, `openai/openai-python`, `microsoft/playwright-python`,
whose releases pages a first version of the rule demoted on stored captures). Of 132
stored version and release questions, 56 have a lookalike among their results. Replayed on
that question's stored reading (search and pages captured 2026-11-20), `stable_pydantic`
was in the reply at 1,200 / 2,000 / 4,000 characters before; at 0.3 it left the 1,200
reply only, and with the changelog unread (as in a live run after the change) it still
came last at 2,000 and 4,000; at 0.1 it is in none. The stored scorer inputs below
(general, site and fresh sets at 1,200 / 2,000 / 4,000 / 8,000 characters) gave the same
counts before, at 0.3 and at 0.1.

**A question that asks for a place** ("where", or "which place / town / city / village /
district / country ..." and similar) counts a capitalised name after `in`, `at`, `near` or
`outside` that the question does not already hold as a matched term, and scores the
passage, lead or snippet holding one x1.5, as a date question does for a date. On the
answers eval, "In which place in Nepal did a bus veer off a mountain road ...?" at 1,000
and 1,200 characters quoted the lead "veered off a mountain road in Nepal" and left out
the same words "... in Bhimphedi" in a photo caption of the same page. Measured on stored
readings (search and first pages captured 2026-11-20) with the gold place in the reply at
1,000 / 1,200 / 2,000 / 4,000 characters: the three news questions it was developed on
1 / 1 / 3 / 3 before, 2 / 2 / 3 / 3 after; ten held-out place questions written from
Wikipedia's current-events page for November 2026 (a town, district or city each, one of
them not in any page read) 7 / 8 / 9 / 9 before, 8 / 9 / 9 / 9 after, no question lost. The
general, site and fresh scorer sets gave the same counts before and after; their few place
questions ("Place" in the general scorer) already held the answer.

**Version questions in one call** (2026-11-20). On the answers eval of 2026-11-19 the agent
answered 7 of 30 "latest version" questions with a `scrape` and then `changes`. Run again
with the eval's model, system prompt and flags on ten such questions (seven PyPI, three npm;
every tool call and result kept), main's code: the seven PyPI questions each scraped
`https://pypi.org/pypi/<name>/json` with a `query` such as `"version"` and 500 characters,
got passages from the project description (the JSON read through the browser), and asked
`changes`; the npm questions went straight to `changes`. 17 calls for 10 answers, a median
of 7.8 s. With the registry API address read as the package page (section 6), 11 calls and
then 10 for 10 answers in two runs, 5.4 s and 4.8 s at the median, every answer right; the
one extra call in the first run was aiohttp, whose 9.5 MB document then exceeded the
adapter's cap (fixed before the second run). The tool descriptions were not changed.

A page with a selected passage speaks through that passage. A relevant listing can supply
a snippet when the page contributes no passage, including when it was unread. Page history
attributes repeated text to the source that displayed it. The receipt counts omitted
sources and page words and groups unread pages by reason. The usual hint names `scrape`
for a full read.

Offline development measurements use the same captured inputs for each renderer. The
SimpleQA scorer looks for gold words in a short window. The freshness scorer looks for
the captured registry version. Each cell counts replies that contain the gold answer.

| Characters | SimpleQA search | SimpleQA evidence, round 1 | SimpleQA evidence, round 2 | Freshness search | Freshness evidence, round 1 | Freshness evidence, round 2 |
|---:|---:|---:|---:|---:|---:|---:|
| 2,000 | 68/100 | 88/100 | 93/100 | 44/60 | 45/60 | 60/60 |
| 4,000 | 81/100 | 92/100 | 95/100 | 53/60 | 54/60 | 60/60 |
| 8,000 | 92/100 | 97/100 | 97/100 | 57/60 | 58/60 | 60/60 |

The first five pages contained the gold for 95/100 SimpleQA questions and 59/60 freshness
questions. For the remaining Kubernetes version, the gold appeared in listings below the
page limit. A correct answer can miss when its words are farther apart than the SimpleQA
window. An unrelated episode number can count as a hit. Quoted-answer correctness needs
a separate model evaluation.

**Acceptance on data captured after development** (2026-11-18; questions and packages the
builder did not see). A model without tools answered from the reply alone, quoting it, and
was graded against the gold answer: on 52 SimpleQA questions 77% correct from `evidence`
at 2,000 characters against 63% from the `search` reply, and 87% against 75% at 4,000; on
29 "latest version of X" questions about other packages, 29 of 29 at 2,000 against 23 (one
of the 23 misses was a stale version given as the answer). One run of the model check
carries about six points of noise: a second run scored the same `search` replies 69% and
83%. Gold answer present, on the completed sets (59 questions, 45 packages): SimpleQA
81 / 92 / 95% at 2,000 / 4,000 / 8,000 against 71 / 78 / 88%; other packages 100% at every
size against 78 / 84 / 93%; and for 23
latest-version questions asked in other words ("what version is X at now", "X newest
release") 83 / 91 / 91% against 39 / 61 / 70%. Round 1 of the ranking, which ordered
passages by how literally they repeated the question, scored 35 / 52 / 74% on that last
set and tied round 2 on SimpleQA: the gain from source standing and the page's opening
is on facts that changed recently, where a registry or releases page must come before
pages that quote an old value.

**Time, live** (2026-11-19, 12 new questions through the daemon, 2,000 characters, 6 s
wait; the machine was busy and the connection unstable that night, so treat this as an
upper range): 7.7 s at the median, 11.1 s at worst, 3.6 of 5 pages read per question, the
answer present for 10 of 12. The search took 1.1 to 4.2 s of that. Pages that did not
render in time arrived as plain HTTP readings through the rescue; advertising on result
pages is what kept most of them from rendering (see the note on ad hosts in section 5 once
that change lands).

**Questions about one site** (measured 2026-11-19; `evals/site/questions.jsonl`, run with
`evals/tools/site_evidence.py`). 48 questions on eight documentation sites (Kubernetes,
Docker, FastAPI, Pydantic, Django, GitLab, HashiCorp, Prometheus), six a site. Each was
written in a developer's words from one page drawn from the site's `map` in a fixed hash
order, half of them deep (three or more path segments under the documentation root, or an
older version), with a short answer copied from that page. Asked as `evidence --site` at
4,000 characters. The first row searched; the others read and rendered again from its stored
engine results:

| Reading | Gold page in the first five / ten results | Gold page read | Answer in the reply | Answer in the pages read | Median s |
|---|---|---|---|---|---|
| One question after another (live) | 41 / 44 | 17 | 31 | 22 | 7.9 |
| 25 s apart, fresh home | 41 / 44 | 28 | 31 | 36 | 6.5 + search |
| 10 s apart, the eight hosts trusted for plain HTTP, page cache emptied each time | 41 / 44 | 42 | 38 | 45 | 2.4 + search |

The search took a median of 1.3 s. The engines reach these pages: the same page in some
documentation version was in the first ten for 46. Of the seven gold pages outside the first
five, one was the second result under an address that redirects (308) to it, one was sixth
behind two copies of the first result that differed only in a `?ref=` parameter, one was
first in another version than the one the question named, one was eighth, and for three the
engines listed related pages instead (a parent command page, a tutorial, the same page in
another version seventh). What lost answers was reading. All five pages come from one host,
which reads two at a time, and the wait is 6 s. One-page reads took a median of 4.3 s in the
daemon with the questions 25 s apart and 10.9 s one after another: reads a reply gave up on
keep running, and the next question's reads queue behind them. Plain HTTP reads of trusted
hosts (HTTP first above) lifted the last row. A fresh home earns that trust by chance of
which reads succeed: in another fresh-home run on the same engine results (with the fallback
below) five hosts were trusted at the end against three in the second row's run, and seven
more replies held the answer, every one from a page the engines had listed. With reading
fast, 10 replies lacked the answer: 7 had read the gold page but the passages at 4,000
characters missed it, and 3 did not have the page among the five.

*Search alone, the five misses* (2026-11-20). A search-only comparison of 2026-11-19 put the
gold page in hearth's first ten results for 15 of 20 of these questions asked without
`--site`. The other five were asked again, each engine's own list kept (`on_answer`), and
placed in the formula's order and in the model's:

| Question | Engines that listed the gold page (rank) | Formula | Model | With `--site` |
|---|---|---|---|---|
| docker-d2 (`sbx skills ls`) | none of five | - | - | none of three; the parent page `/reference/cli/sbx/skills/` is first |
| docker-d3 (`from-as-casing`) | yandex 2, swisscows 1 | 4 | 1 | 1 |
| docker-s1 (`offload/core-concepts`) | yahoo 10 | 35 | 21 | 4 |
| fastapi-d3 (`sub-dependencies`) | swisscows 1 | 7 | 2 | 2 |
| pydantic-d2 (`2.1/.../pydantic_core`) | none of five; the latest version's page is first | - | - | the page in another version 4 |

In the run of 2026-11-19 the first result for docker-d3 was the page's `.md` twin
(`from-as-casing.md`), the same page in Markdown, which `evidence` treats as a copy of it.
Engines vary from run to run; where an engine listed the page the model lifted it (4 to 1,
7 to 2, 35 to 21), so neither fusion nor the learned order pushed a returned page down.
Two pages no engine returned (docker-d2, the 2.1 edition for pydantic-d2), and one an
engine returned only tenth. The site's sitemap, ranked by the question's words in its URL
paths (the measurement below), puts them 4th, 5th, 32nd, 44th and 4th, as it did for the
earlier misses: no general change was made for these.

A fallback through the site's own index was measured and not adopted. It ranked the site's
sitemap URLs by the question's words in their paths (a word few of the site's URLs share
counts more, a version the question names selects that version, translations and generated
listings are skipped) and gave some of the five reading slots to the best of them. Offline,
on the stored engine results, path ranking alone put the gold page first for 9 of 48 and in
its first five for 27, and giving it three slots raised the gold pages among the five from
41 to 43 (gained 4, lost 2). Read live on the same results with reading fast (last row),
three slots: gold page read 43 instead of 42 (gained 4, lost 3), answer in the reply 38
either way (one gained and one lost, both on pages the engines listed), median time +0.04 s
on the 41 questions whose gold page the engines had in the first five. The four gold pages
it added were the two named old versions, whose answer the reply already had from another
version, the page behind the `?ref=` copies, whose answer it also had, and one whose
passages missed the answer. One slot added only the page behind the `?ref=` copies; that run
read 37 gold pages and held 36 answers, its losses where pages the engines listed timed out
(pydantic.dev lost its plain-HTTP trust early in that run and its browser reads did not
return in time), at +0.29 s. Run-to-run reading noise is larger than anything the sitemap
adds. Sitemap discovery itself took 2.2 to 25.3 s a site (Django: 32,861 URLs in 25.3 s;
Kubernetes: 6,993 in 23.9 s), so a product version would also need an index kept between
calls.

`map` could not list the pages of six documentation sites tried first: developer.mozilla.org
serves its `.xml.gz` sitemaps with `Content-Encoding: gzip`, which the bounded transport
refuses; www.postgresql.org has one 4.6 MB sitemap, over the 2 MB response limit;
doc.rust-lang.org lists its pages in a text sitemap (`sitemap.txt`), which the XML parser
rejects; docs.python.org's sitemap lists only the version home pages; docs.astral.sh has no
root sitemap, only one per project (`/uv/sitemap.xml`); and redis.io's sitemap index names
eleven sitemaps (pages, blog, videos and others), and `map` found 46 documentation URLs
there and on the start page. Section 4, Map and sitemaps, has what changed and the
measurements after it (2026-11-19).

**Small replies: back-references and meaning-based scoring** (measured 2026-11-19, offline
on the stored inputs of the three scorers: general `seen` 100 and `accept2` 59, site `dev` 24
and `held` 24, fresh `captures` 60, `captures2` 45 and `captures3` 23). Answers in the pages
read were still lost between 8,000 and 2,000 characters: 8 of 59 general and 5 of 24 held-out
site answers. Two changes were tried as prototypes through the scorers' `--pack` hook, tuned
on the development sets only, then run once on the held-out sets as fixed in advance.

*Back-references (adopted).* A held-out site miss showed "As a result, when a pipeline ...
detects a vulnerability" without the paragraph before it, which held the cause. The rule
above tries such a paragraph together with its predecessor. It fires rarely: it changed 3 of
687 development replies and no development answer. Held out, site questions 17 / 19 / 21 at
2,000 / 4,000 / 8,000 characters against 16 / 18 / 21; general and fresh unchanged. Since the
rule was written from a held-out miss, that gain is not independent evidence. No measurable
time.

*Meaning-based scoring (not adopted).* Each offer's text (heading path and blocks) and the
question were embedded and the cosine similarity combined with today's score. Multiplying by
the similarity, or fusing ranks, lost answers on every development set: similarity demotes
table rows, short leads and engine snippets, which today's scoring rightly favours. The least
harmful form only promotes: `score × exp(0.5 · max(0, z − 1))`, z the similarity standardised
over the call's offers. Held out (today: general 48 / 54 / 56, site 16 / 18 / 21, fresh
20 / 21 / 21):

| Scoring | General `accept2` | Site `held` | Fresh `captures3` | At 2,000, all three | Median added per call |
|---|---|---|---|---|---|
| Static embeddings (`potion-retrieval-32M`, 129 MB), every offer | 48 / 54 / 54 | 17 / 19 / 20 | 19 / 21 / 21 | ±0 | 3 ms |
| `bge-small-en-v1.5` (int8), the 40 best offers | 49 / 53 / 55 | 16 / 19 / 20 | 19 / 20 / 20 | ±0 | 225 ms |
| The same plus back-references | 49 / 53 / 55 | 17 / 20 / 20 | 19 / 20 / 20 | +1 | 245 ms |
| `bge-small-en-v1.5` (int8), every offer | 50 / 53 / 54 | 19 / 19 / 20 | 21 / 21 / 21 | +6 | 689 ms (p90 1.9 s) |

The bar for building it in was 3 more answers at 2,000 characters over the three sets, no set
down by more than one at any size, and at most 300 ms added at the median. Only the encoder
over every offer gained at 2,000, and it lost two general answers at 8,000 and added 0.69 s
a call at the median (four threads, on a machine shared with other jobs; unquantized 0.7 s
with four threads and 1.5 s with two in the development runs; 100 to 250 offers a call). Over
the 40 best offers it fits the time and gains nothing. Dynamic int8 quantization also makes a
passage's vector depend on the other passages in its batch (cosine 0.996 to its vector
alone), which changed one development answer between two runs. Loading in a fresh process
costs little (static: 30 ms import, 50 ms load; encoder: 50 to 90 ms import, 80 to 170 ms
load; warm file cache); the cost is encoding every passage of every page.

**Reading the pages** (`/v1/evidence-read`, `read_set.py`, `engine/http_first/stand_in.py`;
2026-11-19). The client used to compose the reads from existing calls: each page its own
one-page `/v1/batch` with `wait_s` as its limit, all given up half a second after `wait_s`.
That had four faults, measured that night with ad blocking on. A call took the whole wait
(6.2 s median on 24 questions, 4.0 of 5 pages read): one slow page held it. Pages given up by
the client kept running in the daemon, and a batch leaves time spent queued out of a page's
limit, so a page still queued started late and ran its whole limit after the caller left: on
the 48 site questions asked back to back, one-page reads took a median of 10.9 s (161 of 240
past 6.5 s), and the next question queued behind them. Five pages of one host were asked two
at a time behind each other's renders. And 11 of 240 first-five slots there went to copies
of another result.

On `/v1/evidence-read`, the pages share one wall-clock deadline: `wait_s` from when the
daemon received the call (noted before the browser lease), queue time included, less 0.25 s
for the reply. The client leaves out results that are copies of an earlier one
(`result_copies.py`: the same address but for a referral or campaign parameter named by an
analytics platform or a `ref` naming a referring host, a fragment, the scheme, a trailing
slash, a `.md` twin or a directory's `index.html`/`index.md`; `?ref=main`, `?in=`, `?amp=`
and `page.html` beside `page/` stay distinct, since they can select other content), and
sends the first ten of the rest; the daemon reads the first `pages`. Each page is read as
batch pacing reads it, as a glance (section 5, Settle), with the paid fallback refused, and a
page HTTP first may ask (its eligibility, a host whose policy permits second attempts, no
pass) is also asked over plain HTTP at once, with the rescue's request, checks and
extraction. A render holds one of its host's request slots for its whole read, so such a
plain request is urgent (`request_context.urgent`): it starts before requests queued for the
same host that are not, under the host's own concurrency and spacing, which are unchanged.
Without this, on the site questions below, plain readings queued behind renders of their own
call and arrived at a median of 2.86 s, 99 of 220 after 3 s; with it, at 1.27 s, 16 of 239. A
host HTTP first already trusts is read as today: plain first, the browser if that fails. A
render back within the preference window (`[evidence] prefer_render_s`, 1 s from when the
call began) is the page's reading. After the window, a plain reading that passed the checks
stands in at once for a page still rendering, and that render is stopped. The call
returns as soon as every page has its reading: a render, a reading the ladder makes without
one (a file, a site API, the cache, a trusted host), or a stand-in. A page with neither keeps
rendering to the deadline; then whatever is still running is cancelled. Since spare reads
(below), a page with nothing in hand gets the next result read beside it, and the call also
returns once it holds `pages` readings, giving up what still runs. When the caller
goes away (its connection closes), the same happens at once. Nothing of a call runs on
after it returns: the losing reading of each page is cancelled, no HTTP-first comparison or
spot check follows an evidence read (a trusted host's served read is counted; a due spot
check waits for an ordinary read), and the daemon logs a warning when work of a call (a page
still closing) remains a second after the reply. A read
that lands on another result's page (a redirect) is that page: the later-ranked one is
dropped and the next result takes its slot, while 1.5 s remain. A stand-in's source line
says `plain HTTP` (`meta.html_source = "http_stand_in"`).

Caching: a glance render and a plain reading standing in for one can hold less than the page
(what loads on scrolling, what scripts draw), so neither is written to the page cache, for
anyone: a later `scrape` reads the page itself. What an evidence call or a deep search reads
whole, a file, a site API's answer or a trusted host's plain reading, is the reading a scrape
would get and is cached as usual, unless the glance's deadline cut one of the read's optional
requests short (section 5, Glance). A stand-in leaves the host's HTTP-first record alone: a
glance and a plain reading can both miss what loads on scrolling and agree for that reason.

Until 2026-11-30 a later `scrape` never found those cached readings. A glance (like a batch
read) is taken without browser recovery, a scrape with it (the default since 2026-11-20), and
the cache keeps the two apart so that a block remembered without recovery does not stop a
recovery attempt (cache.py). An `ok` reading is the same either way, since recovery acts only
on a block, so a scrape that misses under its own key now takes an `ok` reading cached
without recovery that is the page itself: not a copy, not a paid, recovered or optional-HTTP
reading (`browser_recovery.controller.same_with_recovery`). A deep search's readings were not
cached at all before; its renders still are not. Measured live 2026-11-30, `hearth evidence
"What is new in the PostgreSQL 18 release asynchronous I/O"` in a new home with
`www.postgresql.org` marked trusted (the report that found the defect saw scrapes read
over plain HTTP, which a scrape does on a trusted host), then `hearth scrape --no-fallback`
of each page read:

| Page | Evidence read | Before: scrape | Now: scrape |
|---|---|---|---|
| postgresql.org news, PostgreSQL 18 released | trusted plain HTTP, cached | plain HTTP again, 1.11 s | cache, 8 ms |
| postgresql.org docs, release 18 | trusted plain HTTP, cached | plain HTTP again, 0.95 s | cache, 6 ms |
| neon.com (one page each run) | plain stand-in | browser, 1.75 s | browser, 1.73 s |
| betterstack.com | plain stand-in | not asked | browser, 3.24 s |

In a new home with no trusted host every page that call read was a stand-in (5 of 5, before
and after the change), so none is cached and each is read again: that is the rule, not a
miss. After the change the five scrapes were all browser reads (1.38, 4.15, 3.36, 1.76 and
2.35 s), none from the cache.

*What a stand-in costs* (2026-11-19, the 59 `accept2` SimpleQA captures, each question's
first five result pages read live in one engine with batch pacing, both readings run to
their end: a glance render with a 6 s limit and, beside it from the same moment, the plain
request). 287 of 295 pages could be asked over plain HTTP and 226 passed the checks; the
plain reading was in hand at a median of 0.66 s, an `ok` render at 3.48 s. On the 196 pages
with both an `ok` render and a passing plain reading, the plain reading held a median 0.991
of the render's four-word runs (HTTP first's recall); 17 held under 0.9, 8 under 0.7 and 5
under 0.5. Replaying the call's rule on these arrival times for each window:

| Window | Pages read a call | Of them, plain stand-ins | Stand-ins with a render to compare: recall median / under 0.9 | Call median |
|---|---|---|---|---|
| none (renders only, to the deadline) | 3.61 | 0 | | 5.75 s |
| 2 s | 4.31 | 102 of 254 (40%) | 0.994 / 2 of 72 | 4.83 s |
| 3 s | 4.31 | 96 of 254 (38%) | 0.991 / 2 of 66 | 4.83 s |
| 4 s | 4.31 | 78 of 254 (31%) | 0.991 / 2 of 48 | 4.83 s |

The pages that stood in were mostly the easy ones (2 of 66 under 0.9 at 3 s, against 17 of
196 over all pages). The window barely moved the median here because the calls past it were
held by a page with neither reading, mostly one whose plain request was refused (HTTP 403)
and whose render was slow or blocked; it decides how many calls end at the window itself.

*Questions about one site, back to back* (2026-11-19, the 48 questions above replayed from
their stored engine results with `site_evidence.py run --replay`, no cooldown; each arm its
own cold home and daemon, running its six questions of a site one after another, the arm
order rotating from site to site; the old arm is main's code):

| Reading | Gold page read | Answer in the reply | Answer in the pages read | Median s (p90) | Pages read (rendered / plain stand-in / other) |
|---|---|---|---|---|---|
| Old: one-page batches | 36 | 35 | 42 | 4.94 (6.53) | 199 of 240 (100 / 0 / 99: 93 over plain HTTP, from trusted hosts or rescues, and 6 cached) |
| One call, renders kept to the end of the call, plain requests not urgent | 39 | 36 | 43 | 4.21 (5.80) | 219 of 239 (122 / 92 / 5) |
| The same with urgent plain requests | 43 | 38 | 45 | 3.10 (3.83) | 238 of 240 (29 / 203 / 6) |
| Shipped: urgent, stand-ins taken page by page at the window | 43 | 38 | 45 | 3.09 (4.49) | 239 of 240 (22 / 211 / 6) |

The old arm did better here than the first row of the table above (17 gold pages read) because
ad blocking had landed and its hosts earned HTTP-first trust within each site's six questions;
its one-page reads still ran on after the reply in the daemon (median 2.4 s, 37 of 240 past
6.5 s, the longest 19.4 s). Reads of one call that were still ending at its reply (a page
closing) ended within a second in every call: the daemon's check a second later warned in
none of the 48 calls of any new arm, nor in the general calls below.

*General questions* (the 59 `accept2` captures: question, gold answer and stored search
response, the first five result pages read live, the reply rendered by `evidence.render` and
tested with the answers eval's `present`; each arm its own cold home and daemon, every call a
fresh client process, the arm order rotating from question to question, 6 s wait):

| Reading | Read phase median (mean, p90) | Pages read a call (rendered / plain / other) | First result read | Answer present at 2,000 / 4,000 |
|---|---|---|---|---|
| Old: one-page batches | 6.23 s (5.76, 6.50) | 4.02 (147 / 84 rescues and trusted plain / 6) | 50 | 49 / 54 |
| One call, renders kept to the end of the call, urgent plain requests | 4.47 s (4.37, 5.78) | 4.42 (173 / 83 / 5) | 55 | 48 / 53 |
| Shipped: stand-ins taken page by page at the window | 4.37 s (4.30, 5.78) | 4.41 (129 / 127 / 4) | 55 | 49 / 54 |

An earlier round of the same comparison, before plain requests were urgent and with renders
kept to the end of the call, gave 6.19 s, 4.08 pages and 50 / 54 for the old reads against
4.84 s, 4.34 pages and 48 / 54. The read phase target of 3.5 s was not met. Of the shipped
arm's 59 calls, 20 ended at the window (3.0 s), 12 at the deadline (a page with nothing in
hand: 17 pages timed out), and 27 in between. In 25 of those the call waited for the render
of a page without a passing plain reading (refused, thin, or a page HTTP first does not
ask), and that render came back readable in 13, blocked in 10 and failed in 2; in the other
2 the last reading was a plain one that arrived late. Letting such a page stop holding the
call earlier trades pages for time: replayed on the stand-in study's arrival times, releasing a page whose
plain request was refused at 3.5 s gave a 3.5 s median but 4.14 pages a call (against 4.31),
and returning at 3.5 s once four pages were read, 3.5 s and 4.10; measured live on 15
questions, the first of these was no faster (3.43 s against 3.24 s) and read fewer pages
(4.47 against 4.73), so it was not kept. Where the answers differ from the old reads (3 of
59), the new reply read more pages and the passage selection, which this change does not
touch, gave the room to others: at 2,000 characters one question lost its answer ("3") and one
gained it, at 4,000 one lost and one gained.

*The window.* Run live side by side on the same 59 questions (shipped code, cold homes), a 2 s
window against 3 s: 3.69 s against 4.01 s at the median, 4.49 pages a call either way, the
answer present at 2,000 / 4,000 characters for 47 / 54 against 48 / 54, and 177 of 265 pages
read answered by a plain stand-in (67%) against 117 of 265 (44%). The 3 s run here took
4.01 s at the median where the round above took 4.37 s: run-to-run noise on this machine is
of that size. A 4 s window ends every call that has all its readings early at 4 s instead of
3 s, so it cannot help the median; in the stand-in study it changed the share of stand-ins
from 38% to 31%. The window stayed at 3 s: 2 s did not reach the 3.5 s target either, and it
answers two pages in three from plain HTTP instead of fewer than half. It is 1 s since spare
reads (below), measured with them.

*A call right after another.* The shipped code on the 48 site questions again, back to back
against ten seconds of quiet before each question (two cold homes, the order rotating by
site): 3.12 s against 3.09 s at the median (p90 4.54 and 4.47 s), the gold page read for 43
and the answer in the reply for 38 in both, readings in hand at a median of 1.34 and 1.25 s.
In both daemons no call had work left a second after its reply (96 calls; at the reply, up
to five pages per call were still closing).

**Spare reads** (`[evidence_spares]`, `read_set.py`; 2026-11-19). The daemon was sent ten
results and read the first `pages`. A page whose read failed early (blocked, an error, not
found) left its slot empty for the rest of the call while five more results waited, and a
call waited for the render of a page with no passing plain reading, which came back readable
in 13 of the 25 such calls above. The results below the first `pages` are now spares:

- A read that ends without a usable reading gives its place to the next result at once.
- A page with nothing in hand gets the next result read beside it: `after_s` (1.5 s) into
  its read once no plain reading can come for it (its plain request ended without a passing
  reading, or the page is not asked over plain HTTP: `StandIn.declined`), and
  `pending_after_s` (3 s) into it while its plain request is still on its way.
- At most `running` (2) reads beyond `pages` run at once, at most `extra` (3) results beyond
  `pages` are started in a call (copies of a result do not count), and nothing is started
  with less than 1.5 s left, as for a copy's slot.
- The call returns once it holds `pages` readings: before the window, renders and readings
  made without a render; after it, plain readings too. The plain readings in hand then stand
  in rather than being given up. A page still being read is stopped and reads as not read in
  time (`timeout` in the receipt, with the suggestion to read it on its own), like a page the
  deadline ends. Without enough readings the call returns when nothing is left running, or
  at its deadline.
- The first `keep_first` (2) results are never given up while their read runs and get no
  spare: the call waits for them until their read ends or the deadline comes, and starts no
  more spares while it waits only for them.
- Spares are reads like any other: host admission, two at a time per host, pacing and the
  urgent plain request apply to them.

Every result up to the last one started carries a document in the reply, its reading or the
unread placeholder, so documents still pair with results by position. The client quotes
every reading it receives (`evidence.render(..., page_limit=)`; the offline answers eval
still renders five) and says so with the header `X-Hearth-Evidence-Spares: 1`. A call
without the header, from a client of the day before, which renders the first five readings
and would lose a page given up for a spare past the fifth result, reads the first `pages`
only, as before.

*Measured* (2026-11-19). General questions: the 59 `accept2` captures, each question's
stored search response replayed (no search), the reply rendered by the arm's own client at
2,000 and 4,000 characters and tested with the answers eval's `present`; every arm its own
cold home and daemon, every call a fresh client process, the arm order rotating from
question to question, 6 s wait. Read phase: the client's `read_results`, timed in the client.
Pages read: readings with status `ok`, the spares' included. Peak Chrome pages: page targets
of the arm's Chrome, sampled every 50 ms during the call. Site questions: the 48 questions
above, replayed with `site_evidence.py run --replay`, the six of a site back to back, the arm
order rotating from site to site. The old arm is main's code.

The first version started a spare beside any page with neither a reading nor a passing plain
reading at 1.5 s, a plain request still on its way included. Rule (a) returns once `pages`
readings are in hand, whichever results they are; rule (b) never gives up the first two:

| Round | Arm | Read phase median (mean, p90) | Pages read a call (past the fifth, in all) | First result read | Answer at 2,000 / 4,000 | Peak Chrome pages |
|---|---|---|---|---|---|---|
| first version | old | 3.91 s (4.35, 5.80) | 4.41 (0) | 57 | 49 / 54 | 5 |
| first version | (a) | 3.09 s (3.46, 4.46) | 5.15 (59) | 55 | 49 / 54 | 7 |
| first version | (b) | 3.18 s (3.88, 5.81) | 5.08 (50) | 55 | 48 / 54 | 7 |
| spare only once no plain reading can come | old | 4.01 s (4.21, 5.78) | 4.53 (0) | 57 | 49 / 54 | 5 |
| spare only once no plain reading can come | (a) | 3.09 s (3.61, 5.78) | 4.90 (40) | 55 | 50 / 53 | 7 |
| spare only once no plain reading can come | (b) | 3.23 s (3.89, 5.79) | 4.86 (33) | 56 | 50 / 54 | 7 |

| Round | Arm | Gold page read | Answer in the reply | Median s (mean, p90) | Pages read, of pages started |
|---|---|---|---|---|---|
| first version | old | 43 | 40 | 3.16 (3.41, 4.78) | 238 of 239 |
| first version | (a) | 40 | 40 | 3.18 (3.40, 4.27) | 269 of 329 |
| first version | (b) | 42 | 39 | 3.17 (3.58, 5.82) | 266 of 310 |
| spare only once no plain reading can come | old | 43 | 40 | 3.12 (3.44, 5.30) | 235 of 240 |
| spare only once no plain reading can come | (a) | 38 | 39 | 3.17 (3.89, 5.84) | 210 of 248 |
| spare only once no plain reading can come | (b) | 43 | 40 | 3.15 (3.49, 4.99) | 238 of 242 |

On one documentation host, five plain requests queue behind each other: in the first
version the spares' plain readings filled calls before the gold page's own, which came after
1.5 s (40 gold pages against 43). Only a page whose plain reading cannot come now gets a
spare at `after_s`. In the second site round arm (a) lost five gold pages, four on one site
whose pages stopped answering arm (a)'s daemon for six questions (no spare was started in
those calls; every page ran to the deadline), so that round does not separate the rules on
the site set; rule (b) matched main there on every count. On general questions the two rules
read as many answers and first results; rule (a) was 0.09 to 0.14 s faster at the median.
In main's reads the first results rule (a) gave up came 4.0 to 5.1 s into the call, or never
(blocked, failed). Rule (b) is kept (`keep_first = 2`): it returns the page most likely to
answer whenever it comes before the deadline, and it was the one that held the site counts.

`after_s` 1.0, 1.5 and 2.0 under rule (a), the second round: 3.08, 3.09 and 3.15 s at the
median, 4.85, 4.90 and 4.90 pages, the answer at 2,000 / 4,000 for 49 / 54, 50 / 53 and
49 / 53, the first result read in 55, 55 and 54; 1.5 s is kept.

Rendering every reading the daemon returned against the readings up to the fifth usable one
and against the first five documents (a client of the day before), on the second round's
stored readings: rule (a) 50 / 53, 50 / 53 and 48 / 53 answers at 2,000 / 4,000; rule (b)
50 / 54, 50 / 54 and 48 / 54. The client renders every reading.

*The later spare and the window* (third round, rule (b), the same method; the window is
`[evidence] prefer_render_s`, and in every arm but the first two the spares are as kept):

| Arm | Read phase median (mean, p90) | Pages read a call (past the fifth, in all) | Of them plain stand-ins | First result read | Answer at 2,000 / 4,000 |
|---|---|---|---|---|---|
| old (main) | 3.75 s (4.20, 5.78) | 4.51 (0) | 169 of 266, 64% | 57 | 49 / 54 |
| no spare for a page with a plain request on its way, window 3 s | 3.41 s (3.98, 5.79) | 4.85 (30) | 201 of 286, 70% | 56 | 49 / 54 |
| window 3 s | 3.15 s (3.79, 5.79) | 4.88 (32) | 201 of 288, 70% | 56 | 51 / 54 |
| window 2 s | 3.21 s (3.47, 5.79) | 4.85 (36) | 246 of 286, 86% | 56 | 50 / 54 |
| window 1 s | 2.50 s (2.99, 5.79) | 4.90 (31) | 264 of 289, 91% | 56 | 51 / 54 |
| window 0.5 s | 2.59 s (2.99, 5.79) | 4.88 (30) | 265 of 288, 92% | 56 | 51 / 54 |

| Site questions, third round | Gold page read | Answer in the reply | Median s (mean, p90) | Pages read, of pages started |
|---|---|---|---|---|
| old (main) | 43 | 40 | 3.17 (3.44, 4.46) | 238 of 239 |
| window 3 s | 43 | 40 | 3.14 (3.45, 5.28) | 239 of 248 |
| window 1 s | 43 | 40 | 2.30 (2.61, 4.20) | 240 of 248 |
| window 0.5 s | 43 | 39 | 2.28 (2.65, 4.37) | 241 of 246 |

The later spare (`pending_after_s`, 3 s) took 0.26 s off the median at the 3 s window and
is kept. The window is now 1 s (`prefer_render_s = 1`): against 3 s it is 0.65 s faster at
the median on general questions and 0.84 s on site questions, with as many answers, first
results and gold pages read. It answers nine pages in ten from plain HTTP instead of seven:
the stand-in study above found such readings hold a median 0.991 of the rendered page's text,
17 of 196 under 0.9, and those are in the reply now where a render would have been. 0.5 s
was no faster and lost one site answer. The 90th percentile stays at the deadline in every
arm: a first or second result with nothing in hand is waited for (rule (b)), and some pages
have neither reading in six seconds.

What this costs: in the third round the arms with spares started 343 to 352 reads for 59
general calls against five a call for main (up to eight in one call), had up to seven Chrome
pages open at once against five (five or fewer in the median call), and returned 42 to 59
pages a round as not read in time (given up at the reply or ended by the deadline) against
11.
Spares queue per host like any read. Work of a call still ending a second after its reply
(pages closing; the daemon's check) was found for main in 1 of 59 general calls in each of
the first two rounds and in none of the third or of the site rounds. For the arms with
spares: 0 to 2 of 59 general calls per arm (5 in 10 arm-rounds), on the site set 3 and 4 of
48 with the first version, none in the second round, and 1 of 48 with the 1 s window in the
third.

*Starting Chrome beside the search, measured and not adopted.* Chrome closes
`browser.idle_close_s` after its last work, and a call after that pays its launch. A
`/v1/warm` request, sent by the client beside its search and answered at once while a
background task launched Chrome under the browser lease (with a launch lock of its own, so
the search's lease did not wait for the launch), was built and measured: two cold homes, one
asking for the warm-up and one not, Chrome closing 3 s after its last work, before every call
a wait until that home's Chrome had closed, then one question of the 59 with its stored
response returned after the search time stored with it (one leased daemon request first, as
the real search takes the lease), 12 questions asked in both homes, the order alternating.

| Window | Arm | Read phase median (mean, max) | Pages read a call | Rendered a call |
|---|---|---|---|---|
| 3 s | without | 3.04 s (3.43, 5.78) | 4.92 | 1.75 |
| 3 s | with the warm-up | 3.05 s (3.53, 5.79) | 5.00 | 1.58 |
| 1 s | without | 1.78 s (2.39, 5.79) | 4.92 | 0.17 |
| 1 s | with the warm-up | 2.23 s (2.62, 5.81) | 4.92 | 0.17 |

Per question, with the warm-up minus without: at 3 s a median of +0.00 s (faster in 2, slower
in 1); at 1 s a median of -0.14 s, faster in 7 by 0.03 to 0.41 s and slower in 2 by 2.3 and
2.4 s, two questions where that arm's daemon started spares and waited for them while the
other arm's pages all stood in without one. Every warm-up began a launch and answered in
under 2 ms. At the 3 s window the plain readings standing in at 3 s hide the launch; at 1 s a
call renders 0.17 pages and a cold Chrome rarely holds it. The help was not shown, so the
warm-up is not in this change.

**Enough readings** (`[evidence_enough]`, `read_set.py`; 2026-11-20). With spare reads the
read phase took 2.5 s at the median and sat on the 5.8 s deadline at the 90th percentile, and
a whole call (search plus reads) was the slowest of the web tools an agent was tried with
that day: in the daemon log of the 208-question agent run, an uncached search took a median
of 1.58 s once the straggler wait was in (147 searches; p75 2.51, p90 2.57: a quarter wait
out one engine) and the reads 3.09 s (all 266 reads that day; p90 5.75). Most of the read
phase went to the fourth and fifth readings: plain readings arrive in under a second, and
the call waited for five (below, five readings against three: 2.27 against 1.20 s).

- The call returns once it holds `readings` (3) usable readings and its first `keep_first`
  results have ended (read, or failed), rather than `pages`. As before, the plain readings in
  hand then stand in, and a page still being read is stopped and reads as not read in time;
  its listing still supplies the engine snippet.
- With that many in hand, a kept result after the first is waited for at most `later_kept_s`
  (2.5 s) into its read. The first result is waited for until the deadline, as before.
- Only a client that sends `X-Hearth-Evidence-Enough: 1` gets this: this release's `evidence`
  when it searches the whole web. A search restricted to one site (`site`) and pages named
  with `urls` wait for `pages` readings, and a session started before this release, which
  does not send the header, reads as before.

*Measured* (2026-11-20), as for spare reads above: stored search responses replayed (no
search), each arm its own cold home and daemon, every call a fresh client process, the arm
order rotating, the reply rendered by the arm's own client and tested with `present`, 6 s
wait. Read phase: the client's `read_results`. The arms on the branch name the readings
needed (`e5` is the branch asking for five, as before); `w4` is a 4 s wait, `k2.5` the first
two results kept 2.5 s once three readings are in hand (an earlier form of `later_kept_s`
that applied to the first result too).

| Set | Arm | Read phase median (mean, p90) | Pages read a call | First result read | Answer at 2,000 / 4,000 |
|---|---|---|---|---|---|
| `dev` (50) | old (main) | 2.01 s (2.60, 5.44) | 5.08 | 50 | 44 / 46 |
| `dev` | e5 | 2.27 s (2.58, 4.75) | 5.02 | 50 | 44 / 46 |
| `dev` | e4 | 1.66 s (2.32, 5.78) | 4.30 | 48 | 43 / 45 |
| `dev` | e3 | 1.20 s (2.10, 4.78) | 4.26 | 50 | 45 / 46 |
| `dev` | e3, w4 | 1.10 s (1.64, 3.19) | 4.04 | 49 | 44 / 45 |
| `accept` (50) | old (main) | 2.49 s (2.84, 5.78) | 4.96 | 45 | 45 / 47 |
| `accept` | e3 | 1.17 s (1.99, 5.59) | 4.20 | 45 | 47 / 48 |
| `accept` | e3, w4 | 1.15 s (1.70, 3.78) | 4.10 | 46 | 46 / 48 |
| `accept` | e3, k2.5 | 1.26 s (1.55, 2.54) | 3.90 | 45 | 47 / 48 |

`e4` lost two first results and two answers to two calls in which every page of that arm's
daemon timed out while the other arms read the same pages over plain HTTP in half a second;
the cause was not found, and `e4` was no better than `e3` on the other calls. Three readings
cut the median by 0.8 to 1.3 s and lost no answer: at 2,000 characters one and two more
replies held it (the same characters spent on fewer pages).

The tail is set by the first two results: a call waits for them, and in 9 and 12 of the 50
calls of the two `e3` arms one of them was read 2.4 to 5.6 s into the call, mostly a render.
A 4 s wait and `k2.5` both cut the 90th percentile; the 4 s wait lost a first result that the
other arms read 2.9 to 4.1 s into the call (`dev`), and `k2.5` gave up five second results.
The default wait stays 6 s. Replayed on the stored readings of the `e3`
arms (each variant returns no later than the stored call, so every reading it keeps was
seen), keeping the first result to the deadline and the second for a time:

| Rule, `dev` / `accept` | Read phase median (p90, max) | First / second result read | Answer at 2,000 / 4,000 |
|---|---|---|---|
| both to the deadline (`e3`) | 1.03 / 1.00 s (4.76 / 5.56, 5.75 / 5.75) | 50 / 46, 45 / 48 | 45 / 46, 47 / 48 |
| both 2.5 s | 1.03 / 1.00 s (2.50 / 2.50, 3.91 / 3.36) | 46 / 37, 42 / 42 | 45 / 46, 46 / 47 |
| both 3 s | 1.03 / 1.00 s (3.00 / 3.00, 3.91 / 3.36) | 49 / 37, 45 / 43 | 45 / 46, 46 / 47 |
| a 4 s wait | 1.14 / 1.14 s (3.75 / 3.75, 3.75 / 3.75) | 49 / 43, 45 / 45 | 45 / 46, 46 / 47 |
| first to the deadline, second 2.5 s (shipped) | 1.03 / 1.00 s (2.57 / 2.67, 4.76 / 5.75) | 50 / 37, 45 / 42 | 45 / 46, 47 / 48 |
| first to the deadline, second 3.5 s | 1.03 / 1.00 s (3.50 / 3.50, 4.76 / 5.75) | 50 / 42, 45 / 44 | 45 / 46, 47 / 48 |

`later_kept_s` is 2.5 s: it reads the first result as often as waiting for both, no reply
changed on either set (question by question), and the 90th percentile falls to the 2.5 s
mark. The cost is the second result in 9 and 6 of the 50 calls: pages read 2.9 to 5.6 s into
the call (13 renders, 2 plain readings), 12 of which held the answer, which the reply had from
other pages in every case.

*Held out* (the 59 `accept2` questions, not used to choose either rule; the same method):

| Arm | Read phase median (mean, p90, max) | Pages read a call | First result read | Answer at 2,000 / 4,000 |
|---|---|---|---|---|
| old (main) | 2.83 s (3.15, 5.78, 5.92) | 4.85 | 55 | 50 / 55 |
| three readings, both first results kept to the deadline | 1.41 s (2.30, 5.78, 5.91) | 4.10 | 55 | 48 / 54 |
| shipped (three readings, `later_kept_s` 2.5 s) | 1.41 s (1.96, 3.82, 5.79) | 4.02 | 56 | 48 / 54 |

Both new arms lost the same three answers at 2,000 characters and gained one, and lost one at
4,000. In two of the three a render back 2.8 and 4.1 s into the old call gave the old reply
the passage it quoted, although the pages the new call read held the answer elsewhere in
their text; in the third the new call read the same four pages and the old reply differed
through a sixth page without the answer, since a passage's weight depends on every page
read. The rule alone, replayed on the old arms' own readings (the same pages, returned at
the third reading): 49 / 55 against 50 / 55 here, 45 / 46 against 44 / 46 on `dev` and
45 / 48 against 45 / 47 on `accept`; 139 / 149 against 139 / 148 over the 159 questions.

*Questions about one site* (the 48 above, replayed as for spare reads, the six of a site back
to back, arm order rotating by site; run once, after the rule was chosen on general
questions):

| Arm | Gold page read | Answer in the reply | Median s (mean, p90) | Pages read, of pages started |
|---|---|---|---|---|
| old (main) | 43 | 41 | 2.14 (2.38, 3.78) | 239 of 248 |
| three readings, both first results kept to the deadline | 37 | 41 | 1.75 (2.26, 4.44) | 187 of 246 |
| three readings, `later_kept_s` 2.5 s | 40 | 39 | 1.84 (1.94, 2.57) | 200 of 243 |

One host is read two pages at a time, so a site's readings come in pairs, and the gold page
is often a later result (the second to eighth for 11 of the 44 the engines listed).
Returning at the third reading gave up four gold pages ranked third to sixth; keeping the
second result 2.5 s gave up two gold pages read second (gitlab-d3, hashicorp-d2: the two
answers lost). In the first new arm one site also stopped answering for a question
(hashicorp-d1, every page unread). The gain was 0.3 to 0.4 s at the median. A search restricted to one site therefore waits for `pages` readings, as before
(`evidence_client.enough`); this rule was set after the run above, on its numbers, so the
site set is no longer independent evidence for it, and what it ships is main's behaviour
measured in the first row.

**Reading while the search runs** (`/v1/evidence`, `[evidence_early]`, `early_reads.py`,
`search/agreement.py`; 2026-11-20). A search waits for its slowest engine (up to the 2.5 s
straggler wait), and the reads began only after it. The client now asks for the search and
the reads in one request, `/v1/evidence` (new models `EvidenceRequest` and `EvidenceAnswer`;
the reply carries the search response, the reads of its first ten distinct results and the
search's own time):

- Each time an engine answers, the lists so far are fused (`fusion.py`); a page within the
  first `top` (3) results of `engines` (2) lists begins to be read at once, as any page of
  the call is read, at most `most` (5) such pages a call. A site-restricted search starts
  at most one speculative read per hostname while the ranking is provisional.
- When the search ends, the primary-first reading order decides which distinct
  listings occupy the `pages` slots. A selected page begun early keeps its read (matched
  by `result_copies.page_key`, so another address of the same page counts). Other early
  reads stop at once. The remaining selected reads start in that order, with one
  deadline for the reads, `wait_s` after the search ended less 0.25 s for the reply.
  For a site restriction with multiple requested pages on one hostname, the daemon
  checks for progress at the original deadline. At least one requested page must
  have finished successfully from that host. Cached or recovered copies cannot
  establish that the host is answering. An unfinished requested page of that host
  can continue if it was still waiting at that host's admission or first got a slot
  there after the successful page finished. It gets at most the smaller of `wait_s` and six
  seconds extra. Other unfinished pages stop at the original deadline.
  Spares may replace failed reads or copies before the cutoff. They do not race
  pending reads or start during the extra window. The call returns as soon as its
  reads are in hand, and the same gate applies its concurrency, spacing and HTTP
  Retry-After rules throughout. If the gate reports a host pause against the original
  deadline, the allowance keeps that receipt and makes no retry.
  General searches and named URLs use their existing budgets.
- The preference window opens when the first read begins, so a plain reading of a page begun
  early can stand in as soon as the search ends.
- For a general search, a second stopping condition takes effect `[evidence_reply] after_s`
  after the final order arrives (default 0.6 s). The first-ranked page must have a usable
  reading, and the highest `pages` ranks must supply the configured number of distinct
  readings (three by default). A checked plain HTTP reading in hand can count. The reply
  includes all available readings, including spares, and cancels the outstanding work.
  Both stopping conditions wait for any primary read still running, within the existing
  deadline.
  For an explicitly requested measurement and unit, a release date, or a named district,
  county, province or subdivision, this shortcut also needs two distinct publishers
  reporting the same labelled value. A contrary value in another completed read or in a
  requested rank’s search snippet vetoes the shortcut. A plain offer whose text has yet
  to arrive also waits. The ordinary protected-rank, spare and deadline rules still apply.
  Other question formats use the reading-count rule.
  Zero disables this condition. Site-restricted queries, caller-named pages, configurations
  requiring more than three readings or protecting more than two ranks, and an unlimited
  wait for protected ranks (`later_kept_s = 0`) keep their original stopping conditions.
- A search served from the cache, or one whose engines never agree, begins nothing early. A
  failed search, a caller that goes away, or an order that leaves a page out ends its read at
  once; nothing of the call runs on after the reply, as before.
- A requested result left unstarted is reported that way, so documents still pair with
  results by position.
- The request and reply shapes, settings fingerprint and health reply are unchanged.
  A client meeting a daemon without `/v1/evidence` still searches and calls
  `/v1/evidence-read` with the original page-only budget (`evidence_client.search_and_read`).

With five requested pages and default host pacing, a synthetic reader taking 2.35 s per
page through the real gate read four of five in 5.79 s before the allowance. The fixed
allowance read five of five in 7.14 s. The conditional allowance reads all five in about
7.1 s with either five or eight listings. The fixture uses the default two slots and
0.5-second bulk start interval.
With both host slots occupied throughout, the fixed allowance took 11.76 s to return zero
pages. The conditional allowance returns zero at 5.75 s with the host-admission receipts.
On eight distinct hosts, the median of 20 calls per revision was 0.053 s with or without
an explicit site restriction. These times include the stub search.

On 80 public questions (2026-11-20), replaying the same engine arrivals and rereading the
public pages, the 0.6 s grace with the first rank and three primary readings took the
median from 2.58 s to 2.10 s and p90 from 4.14 s to 4.04 s. All 65 gold strings visible in
the original passages and snippets were retained. A second run of the original code took
2.37 s at the median and 4.06 s at p90. On that second capture, returning with the first
rank and only one other reading lost an answer whose source arrived 0.85 s after search.
A fixed 0.6 s deadline also lost answers. These times include the 4,000-character reply.

*Measured live* (2026-11-19 evening, after another job released the engines): 60 SimpleQA
questions no hearth work had used (offset 800 in `rival_eval.py`'s hashed order), each asked
once per arm with a real search, the arms alternating and rotating, three seconds apart,
each arm its own cold home and daemon, every call a fresh client process rendering at 2,000
and 4,000 characters (`present`), 6 s wait. Whole call: as each daemon logged it (`search`
plus `evidence-read` for main, the one `evidence` line for the branch); as an agent sees it
from a CLI call (process start to reply, including the client's own start) in the last
column.

| Arm | Whole call median (mean, p90, max) | Search median (p90) | Reads after the search median (p90) | Pages read a call | First result read | Answer at 2,000 / 4,000 | Process median |
|---|---|---|---|---|---|---|---|
| old (main) | 5.16 s (4.96, 6.85, 7.80) | 1.07 s (1.97) | 3.62 s (5.75) | 4.82 | 51 | 45 / 49 | 6.07 s |
| enough readings, reads after the search (`enabled = false`) | 3.09 s (3.13, 4.28, 7.29) | 0.99 s (1.56) | 1.72 s (3.50) | 3.73 | 56 | 44 / 50 | 3.83 s |
| shipped: enough readings and reads begun early | 2.86 s (2.99, 4.64, 7.43) | 1.18 s (1.67) | 1.61 s (3.38) | 3.80 | 57 | 45 / 50 | 3.65 s |

The arms searched separately, so their results differ (the first result matched main's in 49
and 50 of 60) and so do their first results read; no quoted passage sat under another
source's number in any of the 180 replies, and no daemon had work of a call left a second
after its reply. Of 140 pages begun early, 120 kept their place (in 57 of 60 calls at least
one did). Paired by question, reads begun early took a median 0.21 s off the reads after the
search (faster in 39 of 60) and 0.11 s off the whole call; the calls with three pages begun
early and kept spent a median 1.04 s reading after the search, those with one 1.92 s. Only
one engine was late in that run (the agent run earlier that day waited out the 2.5 s
straggler wait in a quarter of its searches), so the overlap had little to work with.

The goal was 2.5 s at the median and 4.5 s at the 90th percentile for a whole call on
general questions. The median is 2.86 s, from 5.16 s. The tail is the first result: of the
six calls over 4.5 s, the first result timed out in three and was read 4.9 and 6.5 s into
the call in two (the sixth waited out a slow engine and then a video). By those calls'
logged times (not measured as an arm), giving the first result up about 3 s into its read
would have put the 90th percentile near 4.3 s and lost the first result in two calls of
60; it is waited for until the deadline, as before.

**Bounding the wait for result one** (2026-11-19). We replayed the stored three-reading
arms of the preceding study using their page timestamps and complete documents. The
second result had its usual 2.5 s allowance. At each candidate stopping time we rendered
the surviving readings and scored the actual reply at 2,000 and 4,000 characters.
A missing completion was censored at the end of the recorded read phase.

| First-result allowance | First pages read, dev / accept (50 each) | Answers on dev, 2k / 4k | Answers on accept, 2k / 4k |
|---|---|---|---|
| Deadline | 50 / 45 | 45 / 46 | 47 / 48 |
| 2 s | 45 / 42 | 45 / 46 | 46 / 47 |
| 2.5 s | 46 / 42 | 45 / 46 | 46 / 47 |
| 3 s | 49 / 45 | 45 / 46 | 46 / 47 |
| 4 s | 49 / 45 | 45 / 46 | 46 / 47 |

On the preceding 60 live calls, the recorded page times also reproduce the earlier
timing estimate. Charging the first page's 3 s from the end of the search gives a
whole-call p90 of 4.332 s and 55 first pages read, down from 57. Those captures omit
individual page start times and full reply documents, so they cannot establish the
answer cost of that cutoff.

All four caps lost the same answer. On `005716c2a248` the first page timed out and
its snippet lacked the answer. The third result supplied it 5.493 s into the read.
A second candidate released rank one at 2.5 s only once the next two distinct results
both had usable readings and the usual total was in hand. This shortened three calls
in each development split and kept every answer at both budgets, giving up three
first pages on dev and one on accept. A host rule learned from those dev timeouts
shortened zero accept calls. A passing HTTP reading can already stand in for rank
one after the preference window.

The 2.5 s candidate then ran beside main (`2a2208f`) on frozen source copies, one
initially empty home per arm per round, alternating which arm went first on each
question. The stored round replayed search listings and read the pages anew. Its whole
time adds the captured search duration to the measured daemon read time. The live
round made one combined search-and-read call per arm on SimpleQA offsets 900–959,
three seconds apart. Live read time is the part after the search. All times below are
seconds. The columns give median / mean / p90, with p90 at sorted zero-based index
`floor(0.9 × count)`. Page counts are totals across calls.

| Set | Arm | Whole | Read | Pages / first pages | Answers 2k / 4k | Whole >4.5 s |
|---|---|---|---|---|---|---|
| dev (50) | Main | 3.453 / 3.774 / 5.552 | 1.175 / 1.676 / 3.131 | 191 / 50 | 46 / 46 | 11 |
| dev | Candidate | 3.691 / 3.762 / 5.431 | 1.325 / 1.664 / 2.557 | 182 / 46 | 45 / 46 | 10 |
| accept (50) | Main | 3.565 / 3.875 / 5.996 | 1.268 / 1.680 / 2.624 | 201 / 46 | 45 / 48 | 12 |
| accept | Candidate | 3.300 / 3.805 / 5.802 | 1.240 / 1.610 / 2.503 | 194 / 45 | 46 / 48 | 11 |
| accept2 (59) | Main | 3.575 / 3.959 / 6.742 | 1.362 / 1.839 / 2.503 | 234 / 57 | 48 / 53 | 17 |
| accept2 | Candidate | 3.792 / 3.914 / 6.562 | 1.517 / 1.795 / 2.502 | 228 / 53 | 48 / 53 | 16 |
| Live (60) | Main | 2.694 / 2.904 / 3.944 | 1.188 / 1.603 / 2.667 | 213 / 58 | 48 / 52 | 4 |
| Live | Candidate | 2.780 / 3.002 / 4.914 | 1.421 / 1.618 / 3.540 | 210 / 59 | 48 / 51 | 6 |

On the 59 held-out questions the answers matched question by question at both budgets.
The cap fired five times. On the 60 live questions it fired once, at offset 911, which
held the answer in both arms at both budgets. The arms agreed on the first URL in
49 live pairs. Every changed answer came from a pair in which the cap never fired.
Paired live whole-time differences had a median of −0.400 s and a mean of +0.098 s.
The measured live p90 rose by 0.970 s. All 438 daemon checks found zero tracked
tasks still ending one second after the reply. The experiment did not establish a tail
improvement. The first result keeps its existing wait to the deadline.

**Rank order at a host** (`host_order.py`; 2026-11-26). Results of one call can share a
host, and each request of a page waits at two per-host queues: the gate's admission
(`policy.py`) and, for a render, the host's turn to open a Chrome page
(`engine/browser_queue.py`; one page of a host waits inside Chrome for admission at a time).
Both served the call's plain requests first and everything else first come, first served,
so a page begun early that the final order put lower, a spare, or a lower-ranked page's plain
request took the host's start or its turn while a better-ranked page waited. On the 90
real-task questions (`evals/real-tasks`, 2026-11-26, main at 72a49a5, the `evidence` call
alone, an own daemon logging each admission), 25 of the first three results in 16 calls
were cut by the deadline after time in hearth's own queues; in 9 of those calls a
lower-ranked page of the same host, or a page begun early that the order left out, was
admitted in the same call while the better one waited (`[1] www.lufthansa.com` behind
`[3]`'s render at the turn, `[1] www.producthunt.com` behind `[5]` and `[10]`).

Now a call's requests to one host go in key order. A page's requests go by rank (primary
listings first, as they are read); its render goes after the call's other requests of the
host while a plain reading may still stand in for it, as every render did before, and by
rank once it is the page's only reading (its plain request was refused, or none is asked).
A key can change while a request waits, and the queues look again when it does. At the
turn, a better-ranked page of the call sets up beside a lower-ranked one that holds it; the
gate then admits it first. Chrome's request events run in the context of the read that
launched Chrome, so the browser path carries the page's place and its stand-in slot to them
as it carries the job (`egress/browser.py`); with the launching read's slot, a render's
admission measured a host pause against that read's call, long over, and refused any
pause at once. Between calls, and for requests outside an evidence call, the order is
unchanged: an urgent plain request first, then first come, first served. A request defers
only to a request of its own call that is free to start, so two calls never wait for each
other. A page begun before the order is known has no rank and is admitted as it comes.

The rest of the wait is pacing, which this does not change. In 8 of the 16 calls the host
was on the adaptive scheduler's slowed setting (Crawl scheduling, section 4): evidence reads
are batch reads, and a 403 to a page's own plain request or a blocked render is a blocked
result, which halves the host's concurrency to one and doubles its interval, up to 8 s, for
ten quiet minutes. On a fresh daemon, two car questions in a row: in the second, a 403 to
result 1's plain request took www.edmunds.com from 2 to 4 s between starts (the first
question had already slowed it), and result 1's render waited 3.7 s of that and timed out.
By maintainer decision a refused plain request no longer counts (Crawl scheduling, section
4), and the host's next pages skip the plain attempt (HTTP first, section 5).

*Measured* (2026-11-26, the 13 questions below and the two car questions, the `evidence`
call alone, one cold daemon per arm, two seconds apart, live searches): before, 34 of the 45
first-three results and 12 of 15 first results read in 101.0 s, 33 of 133 host admissions on
a slowed host, and two renders refused (www.edmunds.com HTTP 403, a Cloudflare challenge on
www.cars.com); after, 40 and 15 of 15 in 76.7 s, 7 of 127 admissions on a host with a
slower spacing, all on www.bls.gov, where the BLS adapter keeps one second between starts,
and no refused render. No search engine or page answered 429 in either arm.

**Waiting for the first results** (`[evidence_extend] extra_s`, `read_window.py`;
2026-11-26). At the deadline, a call holding fewer readings than `pages` asks for, with one
of its three best-ranked results still being read or waiting for a host or a reader, waits
for those results only, up to `extra_s` (6 s) more, and returns as soon as they end. Every
other read still running ends at the deadline and says `timeout` in the receipt, as before;
a lower-ranked straggler extends nothing, and no spare starts during the wait. The reads of
the first three results are given the extra engine time when they start, and the call ends
them at the deadline unless it grants it. Only a caller that leaves `wait_s` unset gets this
(MCP `wait_s=None`, CLI without `--wait-s`, which mean 6 s; `EvidenceRequest.extend`); a set
`wait_s` is a hard limit, and a client that does not send `extend` reads as before. A search
restricted to one site keeps its own allowance (Reading while the search runs).

*Measured* on the 90 questions, the `evidence` call alone, two seconds apart, one cold
daemon per arm, live searches (so the arms' result lists differ): main took 384.3 s in all
(median 3.33 s, p90 7.45 s) and read 342 pages, 200 of the 270 first-three results and 72
first results; the branch with the wait (before the two fixes to the render's place above)
took 374.6 s (2.97 s, 9.68 s) and read 352 pages, 203 and 78. The wait fired in 10 of 90
calls and spent 44.8 s in them; it brought in 8 readings of first-three results, at 2.95 to
5.28 s past the deadline, and in 4 calls nothing it waited for came (two of them the
slowed www.producthunt.com). Replayed on those arrival times with the 13 re-checked calls
below, a 3 s bound keeps 4 of the 10 readings seen, 4 s 7, 5 s 9 and 6 s all 10, with no
knee; the bound stays 6 s. The 90th percentile rose by 2.2 s: the cost falls on the calls
that already reached the deadline.

Thirteen of the questions whose first results shared a host, asked again after the render's
place was fixed: 33 of their 39 first-three results and 13 of 13 first results read in
79.4 s, against 22 and 5 in 86.9 s on main and 27 and 9 in 120.8 s in the branch's first
run. In one call a first-three result on www.bls.gov was never admitted while two
lower-ranked pages of its host were. It was a BLS release page, read by the official
adapter, whose request was then keyed like a render that a plain reading may replace, so
results 3 and 4's plain requests took the host's starts, one second apart under the
adapter's floor; 2.5 s into its read the call held three readings and gave it up
(`later_kept_s`). Keying a page's non-render requests by rank (above) came after this run;
in an instrumented run afterwards the adapter's pages of that question were admitted
first, in rank order.

One call of the 90 returned 1.2 s after its extended deadline. In instrumented runs the
read set ended within 1 ms of its deadline whenever the daemon's event loop was free, and
the loop stalled for 0.23 to 0.46 s at times, beside PDF downloads and renders; the late
reply waited out such a stall. The blocking code was not identified.

**Pages the caller names** (`read_window.named_until`, `EvidenceReadRequest.named`;
2026-11-26). The caller of `evidence(urls=…)` asks for every page it names, and hearth's
own spacing between them came out of the same 6 s: three arXiv papers named in one call
returned `2 pages read · unread: [3] arxiv.org hearth did not ask yet while waiting for
host admission (including pacing)` in 7.1 s, because the arXiv API is asked at most every
3 s and each paper's read begins with it. Now the time a named page waits in hearth's own
queues (host admission, a host's spacing, an API's pacing, a reader; the union of the
reader and host waits in `ReadTiming.queue`) does not count against its window. The bound
comes from the spacing: a named page may wait at most 8 s, the longest interval hearth's own
adaptive pacing puts between two starts at one host, for each named page of its host: the
interval left by earlier work, then one behind each page before it. The client waits that
long too. A page that the site itself fails, refuses or keeps busy past its window is
reported as before. Only an unset `wait_s` gets this. The same call afterwards: `3 results
· 3 pages read` in 8.1 s.

**Named pages that fit are shown whole** (`evidence._whole`; 2026-11-26). When the readings
of the pages the caller names, in full and in rank order, fit the reply together (one
named page, or a few short ones), the reply shows them whole, with no skipped-words gaps;
otherwise passages are selected as before. On the hard panel, `evidence` with the USCIS
G-1055 page at `max_chars=8000` returned 962 characters with 600 words skipped and 911
page words omitted, while `scrape` with a similar question showed 977 of 985 words, and
the answerer needed two more calls. Asked again before the change: 1,021 characters, one
skipped-words gap, 911 words omitted; after it: 6,451 characters, the whole page, 0 words
omitted, in 3.5 s. A search reply keeps its selection even when its pages would fit: it
also weighs listings against each other (lookalike packages, competing values with their
disagreement line, snippets the page lacks, linked files and units), and 36 tests that pin
those rules showed a whole reading would drop them.

**A reply never leaves out every page it read for want of an amount** (`evidence.py`,
`_amount_left_nothing`; `evidence_values.amount_request`; 2026-11-26). "latest PCE price
index year over year" read five pages and showed none: 766 characters, one listing quoting
"$20" and `9 sources omitted`. The word price made it a money question; a money question
keeps only blocks that state a sum, the five pages give percentages, and offers without a
sum were refused, so every page was dropped. A price index, its level or its inflation is no
longer a money question. And when the requested amount leaves no page read with a passage
to offer, the reply is chosen by relevance alone, so the pages read come before listings
shown only by their snippet. A page that states the amount still wins as before, and a read
page with no matching passage still gives way to its listing (both pinned by tests).
Rendered offline over the 158 stored answer captures at 2,000 and 4,000 characters, no reply
showed none of its pages read before or after, and the classification change touches none
of their questions; of the 90 real-task questions it touches only the PCE one. Asked again:
3,998 characters, BEA's own row (October 2026, +3.8% from a year ago) first, then two more
pages read and one snippet.

**The publishing body's own page first** (`evidence_bodies.py`, `evidence_subjects.py`,
`evidence._order`; 2026-11-26). Task runs on 2026-11-26 found replies leading with a third
party, an archive or a stale page while the body's own current page was among the results:
a sales-tax guide above Washington's Department of Revenue (civic G11), a calculator site
above CMS, an archived CDC FAQ of 2023 above the current page (health H10), restaurant-grade
mirrors above the city's own record (L12), a game played in September for "next home game"
(E9), and "Sources differ" over three companies' correct earnings dates (F2). Traced on the
captured replies, the causes were: `sales.tax` and `medicare.tools` counted as named
publishers because their names spell a word of the question; CMS and CDC were never matched,
since a name under four letters is too short for publisher matching; the money and rate
filters kept no block of the Department of Revenue's and the Exploratorium's pages, so they
were dropped; sections were ordered by score alone after records, which put the archive
first; nothing read a page's own event date; and the release-date matcher pooled every date
in the reply as one claim.

Now six rules order and label the sections:
- *The body's own page.* Decided from the result alone, never from a list of sites: the
  publisher matching above (the question spells the domain or its name), a capitalised
  acronym of three to six letters equal to the site's name (CMS, CDC, USPS; two letters
  are too short: AI, TV, US, EU), unless it is an acronym for a thing whose word is also a
  site (ETF, VPN, SEO, API, CPI and the rest of `_THINGS`), or the page's own site name
  (the last part of its title, two words or more) written in the question. A name counts
  only on an ordinary domain (.com, .org, .net, .edu, .gov, .mil, .int, .us or a
  government suffix); an archive host is never the body. Its header says `publisher's own
  page`, and it is listed before third parties whatever its rank. When the amount filter
  leaves such a page empty and no page of that body states the amount, its page is kept
  without the filter. Across the stored captures (the 16 questions, the panel replies and
  the 159 answer captures) the acronym rule marks only bodies: BEA, CDC, CMS, CPSC, CVS,
  DOL, FDA, FTC, IRS, ISCB, MLB, NVIDIA, NYC, USCIS and USPS.
- *A government page.* A government site the question does not name, for a question about
  a figure or rule a government sets (a tax, rate, fee, premium, rule, guidance, schedule,
  holiday, inspection), is not known to be the body that publishes the asked figure. Its
  header says `government page`; it goes first only when its reading states an answer as
  the ranking defines one (the asked amount, a value, a structured row), it is never
  offered without the amount, and the disagreement line never calls it the body's own.
- *Live before archived.* A page on an archive host says `archived copy` and follows a
  live page that shows a passage of its reading.
- *Current before old.* For a question that says current, latest, today, now, next or
  upcoming, or names this year, a page whose own date ended over a year ago says `over a
  year old` and follows a page whose own date is fresher. An undated page is not known to
  be fresher: in a replay of a stored panel reply, Best Buy's return-policy page (dated
  2010 by its metadata) went behind an undated partner PDF of 2021 until this was added.
- *Past dates.* For a "next" or "upcoming" question, a page that opens with a full date
  (not on an updated, published or copyright line) before today says `opens with a past
  date (date)`. It follows the rest only when that line also gives a clock time (an
  event's own line, "September 20, 2026 - 1:25 pm") or the date is 14 days or more before
  today: a news article opening with last week's dateline is often the best source for a
  "next" question and keeps its place.
- *Disagreement, said correctly.* The subjects are the capitalised names in the question.
  When the citations that name any of them do not all share one, each value is compared
  only with values about the same subject (named by its quote, its source's title or its
  host), and the line names the subject; a citation naming none or several is left out.
  The body's own value comes first and is named, and each source number carries its
  page's own date, except when the values are dates themselves (a page date beside a
  release date reads as a second value, and a pinned test forbids it). The figure summary
  names the body's own value the same way.

Measured on 16 questions built from the cases (which host should lead; one live capture per
arm, 3 s apart, extend on, rendered at 4,000 characters): on the before captures, main led
as expected in 7 and this renderer in 12; on the after captures, taken through this branch's
daemon, main in 7 and this renderer in 10. "Seattle sales tax rate October 2026" no longer
leads with the Department of Revenue: its reading states no rate, and as a government page
the question does not name it is not kept without the amount, so a tax-guide page (10.55%,
2026-11-01) leads, where main led with `sales.tax`. The other misses are not ordering: no
usps.com page among the results for the next postal holiday, no fund sponsor's page among
the ETF results (etf.com, first on the second ETF capture, leads there on main too; the
question writes "ETFs", which no acronym rule reads), nba.com unread at rank 10, the city's
record unread at rank 9 in the second Katz search, and a slide deck whose table counted as
an answer above arXiv for the ViT accuracy question (the within-page and answer order of S10
is unchanged). On the second earnings capture main printed `Sources differ — 2026-12-02 (2
sources [1] page passage, [7] search snippet), 2026-12-03 (1 source [5] page passage)`,
Salesforce's and Veeva's own dates; now no line. "Seattle sales tax rate 2027" still leads
with a city page on recreation sales-tax requirements, marked as the publisher's own: the
publisher matching reads "Seattle" as naming seattle.gov. On main the same page was primary
too, but `sales.tax`, also counted as named, outscored it.

The everyday panel cannot be re-run offline: its stored runs keep the agent's tool replies
but not the readings (a run's page cache held 92 pages for 90 questions, and 13 of 31
evidence calls replayed to their stored first source, none of which changed). Predicted from
each stored search reply's section headers instead (a section counts as the body's own only
when it shows a passage, as a view does; named-page calls are left out, since not all their
sections are placed by this sort), across six stored runs of the 90 questions (8 to 24
search replies per run), three questions change their first source, each to the panel's
accepted source: travel-infant-fare seat.guru to lufthansa.com (seat.guru had counted as
named because the question says "own seat"), local-school-break californiaschoolcalendar.com
to smfcsd.net, and [private text removed] techspecs.info to store.google.com.

*Starting every host's first read before any host's second, measured and not adopted*
(2026-11-26, another builder's candidate). On the 13 same-host questions and the two car
questions, one cold daemon per arm, live searches: without it 41 of 45 first-three results
and 15 of 15 first results read in 86.8 s; with it 40 and 15 in 79.2 s. It lost a
first-three result in four calls, three of them never started because a host's second
result now waited behind every other host's first (www.bls.gov's second result for the
unemployment question), and gained one in two. Reads start in rank order, as before.

### Publisher records named by the question

Four real-task runs on 2026-11-26 (finance, research material, fresh facts, health) showed
one pattern: the publisher's own record existed and read in a second or two, and `evidence`
did not go to it. Testers wrote OpenAlex addresses by hand for papers citing a paper, the
most cited works on a topic and an author's h-index, and aggregator counts differed up to
twofold; a bare trial number returned another trial, trials near a city returned aggregator
pages, and 2016 and 2017 label PDFs ranked first for a current drug label; a zone forecast
answered for a place, an earthquake question got no USGS list.

`publisher_records.records(question, today)` asks a fixed list of phrase helpers, finance
first (`finance_records.py`), and the first that names a record answers: at most three
records, except a finance week's five calendars. A record is an address and the title the
reply lists it under, `[Primary source] <publisher>'s own ...`. The daemon
(`daemon/evidence_answer.py`) begins reading the records when the call begins, lists them
first and counts them in `pages`; the search still runs and the other sources follow; a
`site` restriction gets none. Each helper is a pure function of the question and the day.
Places come from the Census Gazetteer points already in the repository (`record_places.py`
reads `census_2025_points.tsv.gz`, which the car reader reads too; no outside geocoder): "City, ST" or "City, State",
never a city alone (there are 30-odd Bostons), coordinates written in the question, or a
state named in full, whose box is that of its places padded by 0.3 degrees.

| Helper | Answers | Record |
|---|---|---|
| papers (`records_papers.py`) | authors' h-index or citations (up to three named people); the most cited works on a topic since a year; the works citing a titled paper; titled papers' citations (quoted titles, or titles joined by versus, or, and); a DOI | OpenAlex `authors?search=` by citations; `works?filter=title_and_abstract.search:<topic>,from_publication_date:` by citations, eight a page (`search=` matches full text: the GPT-4 report led a RAG query); `works?filter=title.search:`; `doi.org/<doi>`, or Crossref's `api.crossref.org/works/<doi>` when the question names Crossref |
| trials (`records_health.py`) | an `NCT` number anywhere (up to three); trials recruiting (adults, children or older adults) with or for a condition near a US place | `clinicaltrials.gov/study/<NCT>`; `api/v2/studies?query.cond=&filter.overallStatus=RECRUITING&filter.geo=distance(<lat>,<lon>,50mi)[&aggFilters=ages:adult]&countTotal=true` |
| pubmed | literature a question asks of PubMed or MEDLINE by name: randomized trials, meta-analyses, reviews of a topic | E-utilities `esearch.fcgi?db=pubmed&term=<topic words>[ti] AND "<type>"[pt]&sort=pub_date&retmode=json`, then the summaries of its PMIDs in the same read |
| labels (`records_fda.py`) | an FDA or drug label, prescribing information, package insert, boxed warning or medication guide of each named drug (`records_drugs.py`) | openFDA's newest label by effective date among the original packagers', under the drug's generic or brand name |
| shortages | an FDA or drug shortage question naming a drug | openFDA `drug/shortages.json` reports of that drug, most recently updated first |
| recalls | FDA drug recalls in a stated window ("the last 90 days") | openFDA enforcement reports by report date, of the named drugs; of all drugs, said in the title, when only a class is named |
| weather (`records_fresh.py`) | a forecast or the weather for a US place or point, with a day, tonight, tomorrow or the weekend | `api.weather.gov/points/<lat>,<lon>` |
| quakes | earthquakes in a state or near a place, with a magnitude, a time span or a word asking for a list | the USGS event query: M2.5 and seven days unless asked, 100 km around a place, newest first, at most 50 |
| rates | an exchange rate between two to four currencies the ECB publishes | the ECB's daily reference rates per euro, one record for all of them |
| runtime (`records_runtime.py`) | the version, release or release date of Python, Node.js, Go, Rust, PostgreSQL, Kubernetes, PHP or Ruby, named (fifth round below) | the project's own release data file, read as one record (`runtime_releases.py`) |
| releases (`records_releases.py`) | the current, latest or newest stable version or release of a package on PyPI or npm, or of a GitHub `owner/repo` | `pypi.org/pypi/<name>/json`, `registry.npmjs.org/<name>/latest`, `api.github.com/repos/<owner>/<repo>/releases/latest` |

**Strictness.** A helper names a record only for a question that plainly asks for it. A
question naming another index (Google Scholar, Semantic Scholar, Scopus, Web of Science)
gets no OpenAlex record, which does not have that index's number (hard panel,
`bengio-h-index`). An unquoted title for "papers citing" needs three words ("papers citing
BERT" would list papers titled BERT). A forecast beside "earnings", "revenue" or "GDP" is
not weather; an earthquake question needs a magnitude, a span or a word asking for a list
("earthquake insurance in California" is none). One parametrized test runs every helper
over the 153 panel questions (`evals/real-tasks`, 90; `evals/hard-tasks`, 63). Each is
silent except on three its record answers: `finance-euro-dollar` (rates: the ECB's own
reference rate), `local-tahoe-high` and `local-tahoe-low` (weather: the NWS point forecast
at the coordinates the question gives). Finance fired on four hard-panel questions about
what was said on an earnings call (a calendar for the call's date, a quote record for the
token "URL" in "cite a supporting URL"). An earnings question about a call's transcript or
what management said now names neither, and URL is not a symbol.

**A record that needs another's id.** The works citing a paper are found by its OpenAlex id.
The paper's own record (`title.search`) is read from the start of the call; when its
reading arrives, at most 3 s after the search ends, its first work, if its title is the one
asked, names the citing list (`filter=cites:<id>|<id>`, every record of the paper with that
title, most cited first). It is listed second and read as one of the call's pages. ReAct's
preprint (14,332 citations) and conference paper (209) are separate records with different
first-author ids, so both ids are cited. Without the reading in time, the reply has the
paper's record alone.

**How a record is shown.** A list or a short record is shown whole, or its first lines when
long, as finance records are. A label (36,279 characters for apixaban) or a forecast of
fourteen periods keeps its opening paragraphs, which carry the record's date, then the
paragraphs that hold the question's rarest words, in record order, and counts the rest
(`evidence_records.record_focus`). Words naming the record do not count: for "FDA label for
apixaban: does it warn about NSAIDs" the reply first kept the paragraph with the FDA's
telephone number and the publisher link; without "FDA" and "label" it keeps the boxed
warning and the drug-interaction paragraph, both naming NSAIDs. A forecast's title ends with
the asked days, so "this weekend" keeps Saturday and Sunday and "tomorrow" the weekday.

Asked live on 2026-11-26 (own `HEARTH_HOME`, `--max-chars 6000`), each record listed first
and read:

| Question | Seconds | Shown |
|---|---:|---|
| Yoshua Bengio h-index and total citations | 4.6 | h-index 238, 754,833 citations, 1,443 works |
| most cited papers on retrieval-augmented generation since 2023 | 5.0 | 7 of 8 works, the RAG survey first (9,039 citations) |
| which papers cite ReAct: Synergizing Reasoning and Acting in Language Models the most | 3.8 | the paper (14,332 citations), then its citing works, The Llama 3 Herd of Models first |
| status and primary completion date of clinical trial NCT04368728 | 4.9 | Completed; primary completion 2023-02-10 |
| recruiting clinical trials for type 1 diabetes near Boston, MA | 2.7 | 10 of 30 matching studies |
| FDA label for apixaban: does it warn about NSAIDs | 2.7 | effective 2026-08-17; the boxed warning and 7.3, both naming NSAIDs (the label read from a minute-old copy; cold, 4.1 s) |
| weather forecast for Truckee, CA on Saturday | 4.7 | issued 2026-11-26 18:30 UTC; Saturday "Mostly cloudy, with a high near 52" |
| earthquakes of magnitude 4 or larger in California in the last 7 days | 1.8 | one event, M 4.98 near Pinnacles, 2026-11-20 |
| USD to EUR exchange rate today | 2.8 | 1.0975 US dollars per euro on 2026-11-26, the reference rate |
| FDA drug recalls of metformin in the last 180 days | 1.8 | one report, 2026-07-08, Class II |

Not used: Semantic Scholar's API answered 429 on every try (section 6, Research records).
DailyMed's `spls.json` list would give the maker's label version too; openFDA's original
packager flag gives the same label in one read.

**Second round: wrong records, missed wordings, empty answers** (2026-11-26, re-runs of the
health, research and fresh-facts tasks on main 799a832).

*A wrong record listed as the primary source.* "FDA label sertraline Zoloft recommended
starting dose adults MDD and boxed warning; escitalopram Lexapro starting dose and boxed
warning" listed `openFDA's own current label ... · and`: the label helper took the word
before "boxed warning" for a drug, and openFDA's search for "and" returned a levonorgestrel
and ethinyl estradiol label. "citation count of Attention Is All You Need versus Deep
Residual Learning for Image Recognition" listed `OpenAlex's own author record · Deep
Residual Learning` reading "No matching authors.". Two rules now hold. A drug is named only
where the wording places one (`records_drugs.py`): beside a label, shortage or recall word,
joined to such a drug ("of sertraline and escitalopram"), or a word with a nonproprietary
stem (apixaban, sertraline), with a capitalised word beside it as its brand; never a word of
grammar or of medicine in general, and not a drug the question names as taken with the
subject ("taking it with ibuprofen"). Two drugs give two label records. Titles joined by
versus, or or and in a citation question are papers, and a run of capitalised words holding
a title word (Learning, Network, Recognition) is never a person. And a record fetched by a
name is checked against its own reading before the reply is built
(`evidence_checks.py`): a label's generic or brand name is the asked drug, an author's name
holds the asked name's words, a paper's first title is the asked title, a trial is the asked
number, a work is the asked DOI. A record that does not match, or an OpenAlex list that came
back empty, is dropped, and the reply is the ordinary search reply. An empty shortage, recall
or earthquake list answers its question and stays. On the escitalopram record this dropped
an empty answer: openFDA has no original packager's label under the brand "lexapro", so a
label is now searched under the generic and the brand name together. In a reply of two
labels a dosage section filled each label's room and both boxed warnings were left out; a
paragraph under a section the question names ("boxed warning") now comes first.

The 31 s of the research call: the installed daemon's log has two evidence calls at
23:24:48 and 23:24:49 UTC of 29.7 s each, whose searches took 27.0 and 27.1 s, while other
runs' batch searches took 29 to 53 s in the same minute; the reads took the remaining 2.7 s.
The log keeps no question text, so neither call can be tied to this question with
certainty, but neither spent its time on a record.

*Wordings that named no record.* "Clinical trials currently recruiting adults with type 1
diabetes within 50 miles of Boston, MA" (and "near Boston MA", without the comma) now name
the registry search, with the registry's own age facet (`aggFilters=ages:adult`, checked
live: 28 studies against 30). "FDA label Eliquis apixaban warning NSAIDs ibuprofen" names
Eliquis's label (the brand beside its generic; ibuprofen beside "warning NSAIDs" is not a
subject). "FDA drug shortage list amoxicillin oral suspension current status" names the
shortage reports. "Most recent randomized controlled trials of semaglutide in heart failure
indexed in PubMed" names PubMed's search: E-utilities answered a plain GET without a key,
the search in about 1 s and the summaries one paced second later, read together as one
record. "current US dollar to euro and US dollar to Japanese yen exchange rate, and ECB euro
reference rate USD latest" names one ECB record for USD and JPY with the yen-per-dollar
rate computed from the two and marked so. A finance word list also took "FDA" for a symbol
beside "Quote the label's words"; agencies and medical abbreviations are not symbols.

*A release record.* "Kubernetes Gateway API current stable version" was answered from a
February post naming v1.5 while the project had released v1.7.0. No mapping from a
project's name to its repository exists in the code, so a question names a release record
only with a package on PyPI or npm or a GitHub `owner/repo`; "Kubernetes Gateway API" alone
names nothing. GitHub's latest-release address read as one long JSON line that a reply
cannot show, so it has a view of its own (tag, name, date, the notes' opening).

*Counted again.* On the 153 panel questions the helpers fire on the same three as before
(rates on `finance-euro-dollar`, weather on `local-tahoe-high` and `local-tahoe-low`). Of the
24 health and research task wordings, 11 name records, each the record that answers it and
each matching what was asked: H1 trials, H2 recalls (unfiltered, said so), H3 PubMed, H5 one
label, H6 two labels, H9 shortages, H12 the trial, S1 the topic list, S5 three authors, S6
two papers, S8 the paper and then its citing works. The other 13 (CDC, USPSTF, Care
Compare, Medicare, courses, arXiv surveys, a venue, a table, a Nature paper without its DOI,
an author's 2026 papers, a project named only in words) name none.

Asked live on 2026-11-26 (own `HEARTH_HOME`, `--max-chars 6000`):

| Question | Seconds | Before | After |
|---|---:|---|---|
| FDA label sertraline Zoloft ... ; escitalopram Lexapro ... boxed warning | 4.6 | `[Primary source] ... · and`, a levonorgestrel label | two labels, sertraline (effective 2026-11-05) and escitalopram (2026-10-12), each with its boxed warning and adult starting dose |
| citation count of Attention Is All You Need versus Deep Residual Learning for Image Recognition | 2.1 | an author record reading "No matching authors." | two paper records, 127,362 and 289,841 citations |
| Clinical trials currently recruiting adults with type 1 diabetes within 50 miles of Boston, MA | 2.5 | aggregators, no primary line | 10 of 28 adult studies, each with phase, sponsor, nearest site and last update |
| FDA label Eliquis apixaban warning NSAIDs ibuprofen | 2.5 | the 2012 label PDF first | Eliquis's label (2026-08-17), boxed warning and 7.3 naming NSAIDs |
| FDA drug shortage list amoxicillin oral suspension current status | 2.6 | a third-party mirror, 18 s | "openFDA has no drug shortage report matching this search" as the primary source |
| Most recent randomized controlled trials of semaglutide in heart failure indexed in PubMed | 6.8 | a third-party page | 14 matching; five newest with date, journal, title, DOI |
| current US dollar to euro and US dollar to Japanese yen exchange rate ... | 3.5 | the ECB's HTML page, no primary line | USD 1.0975 and JPY 174.79 per euro, the cross rate computed |
| Drug recalls the FDA has published in the last 30 days for blood pressure medicines | 5.4 | "all drugs" | "all drugs, not filtered to blood pressure medicines", 132 reports in the window |
| current stable release of kubernetes-sigs/gateway-api on GitHub | 5.2 | v1.5 from a blog post | v1.7.0, published 2026-10-29 |

**Third round: fresh figures and civic records** (2026-11-26, the fresh-facts re-run, where
nine of twelve tasks needed one to four extra reads because `evidence` led with mirrors, and
the civic runs, where no question got a primary source).

| Helper | Answers | Record |
|---|---|---|
| bls (`records_now.py`) | the latest US CPI, inflation or 12-month change; the national unemployment rate or jobs report | BLS's CPI or Employment Situation release (`official_releases.py`), whose text states it when a 12-month change cannot be published |
| fed | the current federal funds target range; the next FOMC meeting | the Fed's target-range table; its FOMC calendar |
| mortgage | a 30- or 15-year fixed rate with Freddie Mac, the weekly survey or an average | Freddie Mac's PMMS file |
| scores | a named league's scores or games today, tonight, last night or on Thanksgiving | ESPN's public scoreboard JSON for that day (New York's date) |
| gas | an average gasoline price with AAA, by state | AAA's state page, its date line and the asked metro's table |
| register (`records_civic.py`) | Federal Register documents by a named agency about a term in a stated window | the Register's search with the window as publication-date bounds, said in the title; `OR` sent as the Register's `|` |
| scotus | the Supreme Court's opinions this term | the Court's slip-opinion table for the current October term |
| minimum_wage | a state's current minimum wage | the Labor Department's state table, under each state's heading, with its "Updated" date |
| uscis_fees | the filing fee of named USCIS forms | the G-1055 fee schedule PDF with its edition line |
| releases | the current version of a project named only in words | one read of GitHub's repository search, kept only when a repository's owner and name hold every word of the project, then its latest release |

Strictness held as before. CPI and jobs need a national or BLS word and no other country,
state or city; a PCE question is BEA's. The effective federal funds rate (the New York Fed's)
and what a statement said ("by how many basis points did the dissenters want to raise the
target range") name no Fed record. A question naming GasBuddy or EIA gets no AAA record; a
city's or next year's minimum wage is not in the state table; a forecast of a game's
schedule is not a score. Currency codes beside "quote" are not share symbols (W3 had named
Nasdaq quote records for EUR and JPY).

Long records are shown by parts (`evidence_records._units`): a heading travels with the
paragraph or table that follows it, a table's rows are chosen one by one under their header,
a record without a heading or bold label keeps its first three paragraphs, and the record's
own date line ("Updated November 5, 2026", "Price as of 11/26/26", "Form G-1055 Edition
11/19/26") stays wherever it sits, once.

Not built, with the reason: AirNow. Its city page is an application; in the live call the
evidence reader took its plain-HTTP shell, which lacks the reading, and the record's check
(the page's heading must be the asked city) dropped it, so the helper was removed; AirNow's
data interfaces need a key. Census population estimates: the civic run's QuickFacts read was
refused with a one-hour wait, and the rule is not to ask a refusing host again. USPS
holidays: no single stable USPS page was established. Bills in Congress: congress.gov
refuses the reader and its interface needs a key.

On the 153 panel questions the helpers now fire on ten, each record holding its answer: rates
(`finance-euro-dollar`), weather (`local-tahoe-high`, `local-tahoe-low`), bls
(`research-cpi`: the latest release and its unavailable 12-month change, with September's in
Table 5; `research-unemployment`), mortgage (`research-mortgage`), uscis_fees
(`[private text removed]`, `uscis-pending-after`, `[private text removed]`: the schedule's I-485
and I-765 rows) and releases (`[private text removed]`: fastapi/fastapi's latest release).
Of the 24 fresh and civic task wordings, 12 name records (W1-W5, W8, W10, W11, G2, G3, G5,
G6); W6 (AirNow), W7, W9, W12, G1, G4 and G7-G12 name none. The research wording S4 now names
the repository search and then the release.

Asked live on 2026-11-26 (own `HEARTH_HOME`, `--max-chars 6000`), each record listed first:

| Question | Seconds | Shown |
|---|---:|---|
| The latest US Consumer Price Index release ... from the Bureau of Labor Statistics | 5.0 | October 2026 release, released November 10, 2026; "BLS cannot publish 12-month percent changes for October 2026" |
| The current federal funds target range ... and the date of the next FOMC meeting | 2.6 | 3.75-4.00 percent, last changed September 17, 2026, page updated September 16; next meeting December 8-9, 2026 |
| The current 30-year fixed mortgage rate from Freddie Mac's weekly survey ... | 5.0 | week of 2026-11-25: 7.21% (15-year 6.54%) |
| The NFL games played on Thanksgiving Day 2026 (today) ... | 2.8 | CHI 39 DET 35 Final, PHI 39 DAL 38 Final, KC-BUF in the first quarter, each start in UTC and ET |
| Is regular gasoline cheaper today in California or in Nevada ... AAA | 4.9 | CA $5.3872 and Oakland $5.4307; NV $4.6228 and Reno $4.7725; "Price as of 11/26/26" |
| Federal Register documents published in the last 14 days by the Department of Homeland Security about H-1B | 8.7 | 0 documents, published 2026-11-12 to 2026-11-26, said as the answer |
| US Supreme Court opinions issued in the current term so far ... | 3.9 | October Term 2026: 26A560 Mullin v. Friends of the Ruidosa Church (11/09/26, PC), 26A476 FCC v. Brown (10/14/26, PC) |
| Compare the 2026 state minimum wage in California, Washington and Texas ... | 3.2 | $16.90, $17.13, $7.25; "Updated November 5, 2026" |
| What are the current USCIS filing fees for Form I-140 and Form I-765 ... | 3.0 | "Form G-1055 Edition 11/19/26" and the I-140 and I-765 rows (the parts chosen included the premium-processing row, not the $715 base row) |
| Kubernetes Gateway API current stable version release notes release date | 4.2 | the search, then kubernetes-sigs/gateway-api v1.7.0, published 2026-10-29 |

**Fourth round: a misleading fee row, missed wordings, a lagging page date** (2026-11-26,
re-runs on main 37dc2ba).

*A fee schedule shows each asked form's own section* (`record_forms.py`). Asked for "current
USCIS filing fees for Form I-140 and Form I-765", the reply listed the G-1055 schedule first
and then a bare row "Form I-140 ... Paper Filing: $2,965*" with no heading: the
premium-processing table of Form I-907's section, a fee for another request; the I-140's
own $715 was not in the reply, the I-765 appendix came as headings without rows, and a
tester took $2,965 for the filing fee. The cause: parts were chosen by the question's rarest
words, and with two forms asked, rows naming both forms outranked each form's own lines,
while the PDF reading's form titles are plain lines, not headings a part could carry. Now
the schedule record shows, for each asked form, its own section only: found by its title
line ("[private text removed] (uscis.gov/i-140)"), with the fee line the
PDF's columns place just before it and the lines after it up to the next form; a table row
with its fee under its table's header; or, for a form whose row says "Varies" (I-765), its
section's first rows with a count of the rest. Each section comes under a heading that names
it ("Form I-140 · its own section of the fee schedule"), after the schedule's edition line.
A row of another section that mentions the form is not shown, and a form whose own section
is not found is said to be missing. Asked again: I-140 "Paper Filing: $715", "Online Filing:
$665" and the Asylum Program Fee; I-765 "$520 / $470" and its first two category rows; no
$2,965 anywhere. The other records shown by parts already carry what each part is: label
paragraphs name their section, forecast periods their day, AAA and Labor Department parts
travel with their heading, list records are one line per item, and a first-lines excerpt
never keeps a table header without a row or a row without the header above it.

*Wordings.* "AAA average price regular gasoline today California versus Nevada, Oakland metro
versus Reno metro" named nothing while only "gas prices" counted; a gasoline, diesel or fuel
word with AAA, an average, a price or "cheaper" now names AAA's state pages (natural gas, jet
fuel, GasBuddy and EIA questions do not). Three states' minimum wages in one question
already named one Labor Department record with the three rates; the wording is a test now.
The 2026 against 2025 standard deduction is left out: the IRS's yearly release lives at an
address made from its headline, which the wording cannot name.

*The Fed's range with the meeting that kept it.* The target-range record read "page last
updated September 16" while the October 27-28 meeting had held the range. It now reads the
FOMC calendar with the table, as one record, and says: the range, the date it last changed,
"Kept at the latest FOMC meeting, October 27-28, 2026", and the table page's own stamp
labelled as the page's.

On the 153 panel questions the helpers fire on the same ten as in the third round.

**Fifth round: the latest release of a language, a runtime or a platform** (2026-11-26,
developer task set on main be76f8b). "What is the current version and when was it
released" cost the most for what `releases` does not cover: Python, Node.js LTS, Go and
Rust took 6 calls and about 80,000 characters. `evidence "latest Go release"` led with the
Microsoft build of Go, "current Node.js LTS version" with a download page holding no number,
Rust's release page gave 1.97.0 first while its newest entry was 1.100.0, and
kubernetes.io/releases said 1.37.2 while the project had shipped 1.37.3.

*The data.* Each project publishes its releases as a file, public and without a key, and the
record reads only that file (`runtime_releases.py`, pure parsers; `runtime_reading.py`, the
reads). A field the file does not hold is left out, never guessed.

| Project | File | What it holds |
|---|---|---|
| Python | `python.org/api/v2/downloads/release/?is_published=true&pre_release=false` | every release with its date; the latest is the 3.x release flagged `is_latest` (2.7.18 and the install manager are also flagged) |
| Node.js | `nodejs.org/dist/index.json` | every release with its date and LTS codename; the first entries are pre-releases (`v27.0.0-alpha`), skipped; the newest codenamed line is the active LTS line |
| Go | `golang/website` `internal/history/release.go` (raw.githubusercontent.com) | the table go.dev/doc/devel/release is built from: every stable release with its date, newest first (`Date: Date{2026, 11, 10}, Version: Version{1, 27, 4}`); before 1.21 a major is named without its patch number (go1.20) |
| Rust | `static.rust-lang.org/dist/channel-rust-stable.toml` | the manifest's date (the release day) and `[pkg.rust]`'s version; about 900 KB, which the engine saves as a binary: only the two lines are read from it |
| PostgreSQL | `postgresql.org/versions.json` | each major's latest minor and its date, `supported` and `current`; lines are the supported majors, an unsupported one is found when asked |
| Kubernetes | `dl.k8s.io/release/stable.txt`, with the website's `data/releases/schedule.yaml` | the stable version, no date; the schedule's patches carry target dates (1.37.2: target 2026-10-13, GitHub release 2026-10-28), so they are labelled as targets |
| PHP | `php.net/releases/active.php` | the active lines' newest releases with dates ("19 Nov 2026") |
| Ruby | `ruby/www.ruby-lang.org` `_data/releases.yml` | every release with its date; previews and candidates (`4.1.0-preview1`) are skipped |

The record: the latest stable version and its date; for Node.js the active LTS line (first
when the question says LTS); a line the question names ("Python 3.13", "PostgreSQL 17",
"Node 22": that line's newest release) or an exact version ("Python 3.13.1": its date); the
newest release of each line, at most five; the files read and "as of" the reading's time.
The files do not say which lines are supported (except PostgreSQL's and PHP's), so the
record says "newest release of each line", not "supported" (Kubernetes: the three newest
lines of its schedule). Measured on the live files, the record's block in an `evidence`
reply, header and address included: Rust 282 characters, PostgreSQL 446, Go 458, Node.js
482, Kubernetes 683.

*The trigger.* The record fires only when the question asks for a version, a release or a
release date of a project it names: the name (Python, CPython, Node.js, Node, Go, golang,
Rust, PostgreSQL, Postgres, Kubernetes, k8s, PHP, Ruby) stands before a version word, after
an optional line and qualifiers ("latest", "stable", "minor", "patch"), and that word is
followed by nothing, punctuation, a date word, "and", "of", "is" or another word that keeps
it a release ("release date", "LTS version is"); or "released" follows; or the name comes
right after "latest", "current", "newest" or "most recent" ("latest stable Rust") and
nothing but punctuation or "today"/"now" follows; or the name is in a list after "version(s)
of", "release(s) of" or "release dates of". "stable" alone before a name is not enough;
bare "node" does not count beside Kubernetes, cluster, graph, tree or Ranvier words; "Ruby"
does not count beside "Rails". The twenty questions each way, from
`tests/unit/test_records_runtime.py`:

| Fires | Silent |
|---|---|
| latest Go release | python list sort stable |
| current Node.js LTS version | go to the latest news |
| latest stable Rust version | how to go about learning rust |
| latest PostgreSQL 17 minor release | node of Ranvier |
| latest Kubernetes release | latest news on Kubernetes security |
| What is the latest Kubernetes release and its date? | is sort stable python |
| latest stable Python version and release date | [private text removed] |
| What are the current stable versions and release dates of Python, Node.js (LTS line), Go and Rust? | What new I/O subsystem does the PostgreSQL 18 release announcement credit? |
| When was Ruby 3.4 released? | [private text removed] |
| Go 1.23 release date | kubernetes node version skew policy |
| Node 22 LTS | Go 1.23 release notes |
| Which PHP version is current? | python version manager |
| newest Ruby | latest version of python requests |
| Python 3.13 latest | latest Ruby on Rails version |
| LTS version of Node | latest rust removal spray |
| current python? | Which Python versions Django supports |
| most recent golang version | node version mismatch error |
| k8s latest release | latest Python features |
| Python 3.13.1 release date | [private text removed] |
| latest version of PostgreSQL | official postgres:17-bookworm image size |

The helper runs before `releases`, so "latest Python version" is the language's, not a
repository search's. The four-project question names four records and the registry keeps
three (`MOST`); Rust is left to the search. On the 153 panel questions the helpers still fire
on the same ten.

*Reading.* The record's address is the data file's, listed first and read early like any
record. `EarlyReadSet._read_page` turns that file's reading into the record: Kubernetes'
second file (its schedule, on another host) is read beside it in a fresh context, so it is
not the page's stand-in and does not take the page's slot, and the question gives the named
line and LTS. A cached copy of a release file serves for an hour (`max_age_s`, the same for
all eight): the engine keeps a JSON or text file seven days, but one release makes "latest"
stale; projects release a few times a month, so an hour shows a new release the same hour
and still answers an agent's repeated questions from the cache, at 0.1-0.7 s a read. A file that fails to read or parses to no stable release becomes a failed
reading with the reason, never a record built from part of it; that is this record's name
check: the reading is built only from the named project's own file. The record is shown
whole (`_STYLES`). A plain `scrape` of the same address still returns the file.

*First reads.* Go's record first read go.dev/dl/?mode=json for the versions and
go.dev/doc/devel/release for their dates. The engine chooses a reader by address: a path
ending in a data suffix (`.json`, `.txt`, `.yaml`, ...) or a raw.githubusercontent.com file
goes to plain HTTP (`engine/direct.py`, `looks_direct`); any other address of a host that
has not earned HTTP-first trust (`engine/http_first/controller.py`) is read in Chrome, which
is what the plain HTTP response of both Go addresses would not have needed (the JSON and the
history lines are in it). Both Go reads went through Chrome on one host, one after the
other: 6.8 s on the daemon for `changes go` on a first read, Chrome's start included. The
record now reads the table the history page is built from, one 63 KB file on
raw.githubusercontent.com, read over plain HTTP. Measured 2026-11-27, `changes <name>` on
the daemon, cache empty, in this order (the first Chrome read pays for Chrome's start):

| Record | Reader | Before | After |
|---|---|---|---|
| Node.js | plain HTTP | 207 ms | 146 ms |
| PostgreSQL | plain HTTP | 305 ms | 534 ms |
| Kubernetes | plain HTTP, two hosts side by side | 134 ms | 78 ms |
| Ruby | plain HTTP | 241 ms | 176 ms |
| Go | Chrome, two reads of go.dev; now plain HTTP, one file | 6,843 ms | 59 ms |
| Python | Chrome (no data suffix) | 705 ms | 1,426 ms (now the first Chrome read) |
| PHP | Chrome (no data suffix) | 448 ms | 268 ms |
| Rust | Chrome (`.toml` is not a data suffix) | 272 ms | 275 ms |

`evidence "latest Go release"` took 3.8 s with the record first, its search 2.2 s of it.
Python, PHP and Rust are still read in Chrome by that engine rule; Python's file has a
plain-HTTP twin at peps.python.org/api/python-releases.json (183 ms), but its dates are the
release schedules' (3.15.2: 2026-10-26, against 2026-10-25 on python.org), so the record
keeps python.org's own list.

*Two official places that differ* are both stated, only where the record reads both:
Kubernetes. "Two official places differ: dl.k8s.io stable.txt says 1.37.3 (no date);
kubernetes.io's release schedule data lists 1.37.2 (target date 2026-10-13) as the newest
patch released, 1.37.3 as next (target 2026-11-25). Newer: stable.txt." When they agree, the
target date of the stable version is given instead. No read is added to look for a
disagreement elsewhere.

*A doubled line, left to the evidence renderer.* "**Release date:** Oct. 25, 2026" printed
three times under python.org/downloads/latest/ is not a record: `evidence._Pack.take` adds
each offer's blocks after `passage_history.previously_shown`, which keeps a short line (five
words or fewer, one line, no final stop) as new every time so that a label shared by two
pages stays on both; `_with_antecedent` attaches that line before each unit that follows it,
so each take adds it again, and `sorted((*view.pieces, *fresh))` keeps every copy. The same
page's own blocks are never checked against its view. Reported to the renderer's builder
with a synthetic failing input (the one-page reply also says "-10 page words omitted").

### Installation

`uv tool install git+https://github.com/yyatsiuk/hearth && hearth setup` installs from Git.
The wheel contains both Compose inputs. The CLI copies them to `$HEARTH_HOME/search`, writes
a private secret once, and uses a Compose project derived from that directory. The digest
of the engine settings is a service label: Compose recreates the container when its
bind-mounted settings change, including on a retry after an interrupted upgrade.
Setup selects an unused loopback port when a fresh home cannot use 8081, waits for
container health, and tests one reader URL and ordinary search query. A configured
SearXNG instance can serve search without local Docker. Without a backend, setup reports
the repair for optional search. `hearth doctor` shows the failing checks and next action.
`hearth doctor --verbose` includes system details and probes engines individually.
Interactive setup shows each detected client's Hearth entry and target path before
asking to write it. Existing Hearth entries and unrelated values are retained.
Debian 13 arm64 and
emulated amd64 passed reader-only setup with sandboxed headless Chromium. Scanned-PDF
OCR, hidden windows and interactive unlock require macOS. The live comparison and Linux
fixture failures are recorded in the [platform measurements](evals/linux-2026-11-20.md).
The daemon socket remains scoped to the package directory, and the running build is checked
against the installed Python files before a client reuses it.

#### Development checkout

`scripts/setup-mac.sh` verifies macOS and uv, installs the locked environment and
invokes the same setup command as the wheel. Set a separate `HEARTH_HOME` if the
checkout should have its own search service and runtime state.
Chrome discovery checks system and user Applications and Playwright's installed browser.
`browser.chrome_app` can select an explicit bundle or executable; invalid overrides fail.
Doctor and launch use the same discovery. Optional provider/proxy credentials belong to
each Mac and are not part of installation. Other operating systems are outside the
current installation acceptance scope. Both Mac architectures are required during uv
resolution; pypdfium2 is installed from its wheel, which carries the PDFium binary, and
Intel cryptography is constrained to the latest available wheel series. These native
packages cannot silently fall back to compilation during setup.

## 11. Evals

The eval kit answers one question on every change: is the output at least as good as
Firecrawl's, and better than the last accepted run?

**Case** (`evals/cases/*.yaml`, committed):

```yaml
- id: docs-k8s-disruptions
  url: https://kubernetes.io/docs/concepts/workloads/pods/disruptions/
  category: docs
  expect: ok                 # ok | blocked | login_wall | not_found | error | unsupported
  needles:                   # verbatim main-content strings that must appear
    - "..."
  anti_needles:              # boilerplate strings that must not appear
    - "..."
  structure:
    min_headings: 8
    min_code_blocks: 2
    min_tables: 0
    links: ["https://..."]   # hrefs that must survive
```

Needles are chosen from the rendered page's visible text by someone other than the code's
author, spread across the start, middle and end of the content, and include table cells,
code lines and the last comment of a thread. Anti-needles come from navigation, footers
and banners.

**Metrics**, per case and aggregated by category:

- `status_ok` — the returned status equals `expect`.
- `recall` — share of needles present after normalisation (case, whitespace, Unicode
  form, Markdown syntax).
- `noise` — share of anti-needles present.
- `structure` — share of structure checks satisfied.
- `words`, `ms`.

**Modes**

- `hearth eval capture` stores a `PageSnapshot` (or raw bytes) per case in
  `~/.hearth/evals/snapshots`.
- Use `--public-html` with `eval capture` or a fresh `eval run --live` to measure
  the identified HTTP reader on ordinary HTML cases. Captures keep the static
  source or the rendered layout used for scoring. A reused HTML response can
  supply both. Offline replay follows the recorded reader.
- `hearth eval run --offline` scores extraction from stored snapshots. This is the inner
  loop: about 100 pages in seconds.
- `hearth eval run --live` runs the whole ladder against the live web, except the paid
  fallback: an eval refuses it whatever the user's config enables, so it never spends
  provider credits and scores only hearth's own read.
- `hearth eval baseline --system firecrawl` stores Firecrawl's Markdown for every case in
  `~/.hearth/evals/baselines/firecrawl` and scores it with the same scorer. It spends
  API credits, so it is run by the maintainer, not in automated loops.
- `hearth eval compare` prints hearth against a baseline or a previous run.
- `hearth eval check` is the short form for a change under review: the latest run (or a
  named one) against `evals/accepted.json`, a few lines naming each case that lost
  content or changed status, and exit code 1 on a regression. A capture a site refused
  is listed apart and not scored. It checks only the cases the run contains.
- `evals/accepted.json` is the ratchet: a run is accepted only if no category's recall
  drops by more than two points and no case that passed now fails.

**Parity definition.** On cases where `expect: ok`:

1. success rate at least Firecrawl's,
2. mean recall at least Firecrawl's,
3. mean noise at most Firecrawl's,
4. mean structure at least Firecrawl's,

each also holding per category within two points. On `expect: blocked` cases the target
is correct classification: the right status and kind, and no challenge page passed off as
content. A blind pairwise review of paired outputs on a sample is the final check.

## 12. Layout

```
src/hearth/
  models.py            contracts: ScrapeOptions, Document, SearchResult, ...
  config.py            settings and paths
  engine/              router, browser, settle, snapshot, distill, markdown,
                       detect, direct, pdf, adapters/
  policy.py            host policy, pacing, private-network guard
  cache.py             SQLite cache
  search/              SearXNG client, query routing, fusion, the learned ranker
                       (features, trees, ranker.json) and deep-search reads
  crawl.py             crawl
  site_map.py          map; sitemaps.py discovery, sitemap_parse.py streaming parser,
                       site_reader.py bounded robots and sitemap reads,
                       sphinx_inventory.py objects.inv pages
  output.py            budgets, paging, rendering for agents, save_to
  daemon/              app, lifecycle, client
  passes.py            the pass store (cookies kept after a passed check)
  unlock.py            the unlock flow; engine/unlock_window.py drives its window
  mcp_server.py        stdio MCP server
  cli.py, cli_unlock.py
  evalkit/             cases, capture, run, score, report, baselines
evals/cases/           committed eval cases
tests/unit/            core logic only
tests/browser/         fixture-server tests that need Chrome (not run in CI)
tests/support/         fakes, fixture servers and manual product checks
scripts/check.sh       the gates, run locally and by CI
AGENTS.md, CLAUDE.md   instructions for coding agents; .claude/settings.json holds
                       their pre-approved and denied commands
```

## 13. Testing

Unit tests cover the logic that can be wrong in interesting ways: snapshot decoding,
distillation, the Markdown emitter, block detection, policy and pacing, URL
normalisation, the private-network guard, cache keys and expiry, search routing and
normalisation, output budgets and paging, adapter parsers on recorded payloads.

Not unit-tested: CLI argument plumbing, daemon wiring, Playwright calls, trivial models.
Those are exercised by the fixture-server tests and the evals. Coverage is reported, not
gated, and is not pushed past 80%.

CI runs `scripts/check.sh` (ruff, mypy and the unit tests). It needs no browser and no
network. `tests/unit/test_repo_rules.py` turns two hard rules into failures: no copyleft
package, no import of one, no home-directory path in a tracked file.
