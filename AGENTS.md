# Working in this repository

hearth is a local web reader for coding and research agents: a daemon that turns pages,
PDFs, Office files, papers and videos into Markdown, plus search, crawl and a docs library,
behind a CLI and an MCP server. `docs/DESIGN.md` is the source of truth for what is in, what is out
and why. If the design is wrong or impossible, say so in your pull request under
"Deviations" with the evidence. Do not quietly build something else.

## Start here

```bash
uv sync                       # install
./scripts/check.sh            # all gates, including the full parallel unit suite
./scripts/check.sh --fix      # let ruff fix what it can first
```

`./scripts/check.sh` must pass before you push. The workflow in `.github/workflows/ci.yml` runs the same script on pushes to `main` and on pull requests. When you change how a page is read or how Chrome is driven, run the browser suite too.

```bash
uv run pytest -q -n auto -m "not slow" tests/unit   # fast development loop
uv run pytest -q tests/unit/engine -k detect        # one area, serial by default
uv run pytest -q -m browser tests/browser      # real Chrome on local fixtures (not in CI)
uv run hearth eval capture                     # first run: fetch and store the cases locally
uv run hearth eval run --offline               # re-score extraction from stored captures
uv run hearth eval check                       # short verdict against evals/accepted.json
uv run hearth eval run --live --only <case-id> # one case against the live web
uv run hearth doctor                           # is this machine set up?
```

`docs/DESIGN.md` is about 1,500 lines. Read sections 1-4 (why, what, scope, decisions)
for any change, then only the section for your area: fetch ladder and readers 5, adapters 6,
policy 7, MCP, CLI and structured reads 8, daemon 9, search and evidence 10, evals 11.
Measurements are in `docs/BENCHMARKS.md`.

## Where things are

Production modules may import their own layer and lower layers.
`tests/unit/test_import_layers.py` defines the layers and existing exceptions and uses `tests/support/import_graph.py` to reject new upward imports, cycles at import time and deferred imports that close a cycle.

| Path | What lives there |
|---|---|
| `src/hearth/models.py` | The contracts: `Document`, `ScrapeOptions`, statuses, search and crawl results |
| `ports.py` | The scrape engine, cache and gate interfaces |
| `system/` | The differences between macOS, Linux and Windows: file locks, opening and replacing files, folders held open, starting processes and telling whose they are. No other module imports a platform-only library |
| `system/virtual_display.py`, `system/desktop.py` | On Linux: the private Xvfb screen hearth's Chrome draws on, and the person's own desktop for a window or notification meant for them |
| `cleanup.py` | Completes asynchronous teardown across caller cancellations |
| `reply_memo.py` | What one reply remembers while it is built, so a page's own work is done once however often it is rendered |
| `origin.py` | Connected URL normalization and the exact origins used to authorize browser reads |
| `registry.py` | Loads the optional offer modules by name and registers their page readers |
| `config/` | Settings, policy-file loading, and configuration used to identify a daemon |
| `config/egress.py`, `config/fallback.py`, `config/credentials.py` | Route and fallback settings and shared provider credential lookup |
| `config/private_database.py` | Owner-only creation of SQLite databases and their sidecars |
| `config/connected_browser/` | Per-site read limits, protected-host rules and the reviewed shop catalog, including `protected.toml` and `shops.toml` |
| `src/hearth/engine/router.py` | Engine composition and the cached-or-live read workflow |
| `engine/result.py` | A scrape’s document, captured inputs and recovery state |
| `engine/direct/` | Plain HTTP client, response bytes and content routing |
| `engine/direct/arrival.py`, `unfinished.py`, `second_connection.py`, `engine/pdf/gap.py` | A slow PDF, for both readers: its second connection, when its download stops, the request for its end, what is held for the next call; and the file object that keeps the parser off the missing bytes |
| `engine/http_first/` | Plain HTTP reads for hosts whose recorded results qualify them |
| `engine/browser/` | Drives Hearth’s Chrome and captures a rendered page |
| `engine/browser/reader.py` | Owns browser reads, the host queue and HTTP-first comparisons |
| `engine/browser/page_read.py` | Navigates, settles and captures one open page within its deadline |
| `engine/browser/late_text.py` | Waits in the open tab for text that comes after an empty reading |
| `engine/browser/unrevealed.py` | Brings text a page fades in on scroll into view when the scroll pass outran it |
| `engine/browser/closed_items.py`, `open_items.py` | Finds items whose text waits behind a click on their name; clicks them and reads what the page then shows |
| `engine/browser/early_reading.py`, `daemon/early_reads.py`, `reading/early_answer.py` | A query answered from a page that is still loading: the watcher that asks the page, the daemon's owner of the read, and what the two share |
| `engine/ladder/finishing_reads.py` | Reads that go on behind an early reply, and what makes them give up their tab |
| `engine/impersonate/` | Optional HTTP client for a blocked typed document |
| `engine/challenge/` | Retries a visitor check in Hearth’s Chrome |
| `engine/archive/` | Looks for an open or archived copy |
| `engine/archive/reader.py` | Admits copy lookups and reads an eligible copy within the original deadline |
| `engine/archive/beside.py` | The copy search that runs while the recovery browser waits for a check |
| `engine/core.py`, `rust/` | The page read in Rust: the switch, the only calls to its library, its source, and `rust/release.py`, which builds the packages for PyPI with the library inside. A change of the Python read needs the same change there (`rust/README.md`) |
| `engine/snapshot/` | `PageSnapshot` and the code that decodes captured DOM and layout |
| `engine/snapshot/direct_line.py` | Hearth's own DevTools connection to its Chrome on a Mac, beside Playwright's; it also closes pop-ups |
| `engine/snapshot/cdp_reply.py`, `engine/snapshot/numbers.py` | CDP reply transport and numeric node readings shared by capture and settle |
| `engine/snapshot/dom.py` | Pure operations on snapshot nodes, including text extraction, flattening and revealable content |
| `engine/document/` | Assembles a `Document` from a snapshot |
| `engine/ladder/` | Fetch decisions, refusal handling and fallback |
| `engine/extract/` | Page to main content to Markdown; pure functions |
| `engine/html.py` | Public HTML fragments parsed into content nodes and Markdown |
| `engine/extract/article_body.py` | Publisher markup that identifies the body of an article |
| `engine/detect/` | Blocks, walls, error pages, paywall warnings |
| `engine/detect/subscription.py` | Detects when the visible article ends at a subscription boundary |
| `engine/detect/login_teaser.py` | Detects a short page whose body asks the reader to log in to read more |
| `engine/detect/landing.py` | Detects a DOI address that ended on a front page naming no DOI |
| `engine/detect/constants.py` | Teaser length threshold shared by detectors |
| `engine/pdf/`, `engine/office/`, `engine/video/` | Readers for files and video |
| `engine/pdf/picture.py`, `reading/page_pictures.py`, `output/document/scan_pages.py`, `daemon/page_pictures.py` | A PDF page as a picture: drawing it, what one call asked for, which pages a reply shows and the line that offers them, and adding them to the reply |
| `engine/table/` | Table detection, storage, query, export and scan workers |
| `engine/adapters/` | Site APIs (GitHub, Hacker News, Stack Exchange, arXiv, Hugging Face, registries); has its own README |
| `engine/adapters/errors.py` | Endpoint failure shared by adapter readers and their dispatcher |
| `policy/`, `egress/` | Host admission, pacing, the private-network guard, proxy routes; `policy/throttle.py` holds `asks_to_wait`, the one rule for what a status and its `Retry-After` or quota headers ask of the client |
| `cache/freshness.py` | Record lifetime metadata and stock freshness for cached documents |
| `cache/kept.py` | The one cache connection an `evidence` call keeps open for its lookups |
| `cache/open_pages.py`, `engine/ladder/open_reads.py` | The in-memory hold of `no-store` readings for their session's next question, and which readings may enter it |
| `cache/recovery.py` | Which cached readings browser recovery cannot change, and so replace the other recovery setting's older copy |
| `raw_resource.py` | The stored HTTP response shared by direct readers, replay and the cache |
| `text/file_names.py` | Names made from a URL that Windows can store and that fit its path limit |
| `text/links.py` | Cleans links and recognizes when a detail URL lands on the home page |
| `cache/` | SQLite cache, stored inputs and cache maintenance |
| `search/`, `searxng/settings.yml` | The search client in `client.py`, the forms one search asks with its shared engine time in `asking.py`, one bounded reply for several queries in `batch_output.py`, SearXNG inventory and paced requests in `backend.py`, result ordering and page reads in `listing.py`; the engine list with the measurements behind it |
| `answers/evidence/` | Question-relevant passages and search snippets packed under one whole-reply limit; one daemon call reads the search and the first pages |
| `answers/evidence/compose.py` | The whole-reply driver `render` and the shortcut paths (named pages shown whole, records, a focused page) |
| `answers/evidence/pack.py` | The stateful first-fit packer that fills the room left in an evidence reply |
| `answers/evidence/pack_views.py` | One source's view of what it shows, and the views rendered into reply sections |
| `answers/evidence/reply_notes.py` | The advice line, the frame, the no-passage notices and the conflicting-figure summary |
| `answers/passages/` | Pure lexical selection of question-relevant Markdown in source order |
| `answers/passages/select.py` | The entry points `select` and `selection`, and the focused and fact-led branches |
| `answers/passages/own_name.py` | Takes the page's own address and title out of a question that only names it as the source |
| `answers/passages/ranked_select.py` | Ranks the candidate blocks of a page and builds the selection from them |
| `answers/passages/ranked_matches.py` | Prepares the ranking query, retries already-shown matches and filters duplicate passages |
| `answers/passages/block_choice.py` | Picks the blocks that fit the budget: pinned groups, ranked candidates, topic follow-on, neighbours |
| `answers/records/` | Publisher records an evidence call reads first, each named only for a question that plainly asks for one |
| `structured/tree.py` | Shared JSON and XML parser and field paths |
| `text/` | Shared spelling, dates, address inference and text cutting |
| `text/dates.py`, `text/words.py` | Date parsing and word tokenization shared by readers and answers |
| `structured/fields.py`, `shape.py`, `dates.py`, `json_terms.py` | Select named values, fields, dates and records from typed data |
| `egress/errors.py` | Route errors and classification of failures reported by the network and browser |
| `engine/ladder/page_recovery.py` | Chooses owner, challenge and copy reads for live or cached pages and reuses recent recovery results |
| `engine/ladder/public.py` | Public fetch ladder for video, adapters, direct HTTP and rendered pages |
| `engine/ladder/transient_retry.py` | One bounded second read after a 502 or 504, within the deadline and the host's pacing |
| `engine/ladder/outcomes.py` | Error and refusal documents, route timing, unlock advice and batch retention |
| `engine/ladder/recent_checks.py`, `signed_in.py` | Remembered checks and the contract for a connected read after a public check |
| `config/connected_browser/identity_markers.py`, `identity.toml` | Shared account and place markers for readers |
| `text/urls.py` | Scheme inference and HTTP URL canonicalization, including host, port and tracking-query handling |
| `answers/data/` | Agent-facing answers for questions about typed data |
| `answers/data/json_*.py` | A JSON document's records as labelled cells and lines, the asked fields first, inside the reply's budget |
| `crawl/` | Bounded sitemap discovery and breadth-first, robots-aware site crawls |
| `library/` | Docs mirrored as local Markdown files that agents can grep, read and search |
| `output/files.py` | Confined file writes and saving a page or section |
| `text/markdown_cells.py`, `text/markdown_table.py` | Split Markdown table rows and render cells and tables for readers and replies |
| `output/` | Everything a calling agent reads: rendering, size budgets, outlines |
| `output/document/` | The reply for one read: header assembly and the entry points in `__init__.py`, warning and plain-HTTP notes in `notes.py`, status line, failure block and cache age in `status.py`, passage replies for a read with a query in `passages.py` |
| `output/reply_text.py` | The three small text helpers (`_line`, `_bounded`, `_delimiters`) every reply renderer shares; it imports the standard library only |
| `reading/` | Separate bookkeeping for a read: the call's projection, paging, step and queue timing, a private journal and its report, and how long an evidence call may keep reading |
| `launch.py`, `mcp/relay.py` | The `hearth` command; `hearth mcp` runs its server behind two pipes, so the session's opening can be answered while the server imports |
| `mcp/opening.py`, `mcp/opening_store.py` | Which opening answers are sent from the store, and the configuration digest and file stamps that make them usable; standard library only, they run before the server imports |
| `mcp/session_build.py` | Pins the stdio client build and loads its call, recovery and catalog paths after initialization |
| `mcp/`, `cli/` | The two front doors; thin, they call the daemon |
| `unlock/plain_window.py`, `unlock/session.py` | Open the ordinary Chrome window where a person completes a site check |
| `unlock/agent.py`, `daemon/unlock_tool.py` | The `unlock` tool: the daemon opens that window for an agent, notifies the person and keeps it open across calls |
| `engine/browser/passes.py`, `engine/browser/pass_use.py` | Store passes and apply them to a driven browser context |
| `tools/` | Tool sets, schemas, reply types and error messages shared by clients and the daemon |
| `tools/requests.py`, `tools/catalog.py` | The shared daemon wire schemas and tool catalog revision |
| `reading/peer.py` | Local peer identity supplied by the daemon transport |
| `output/paths.py` | Output path validation shared by wire requests and file writers |
| `tools/registration.py` | Decorators and managers that register MCP and CLI handlers |
| `tools/error_text.py` | Shared reconnect and request failure text held before the stdio handshake |
| `tools/errors.py` | Formats daemon startup and wire errors for MCP callers |
| `tools/service_errors.py` | Startup, transport and request errors shared by the daemon clients |
| `setup/` | Installation plans, packaged search settings, and doctor checks; `setup/shell.py` writes commands for the shell a person will paste them into |
| `daemon/` | The local service that owns the browser, cache and pacing |
| `daemon/searxng.py`, `daemon/searxng_main.py` | SearXNG as the daemon's child: start, restart limit and stop; and the script that runs inside SearXNG's own Python, which ends it with the daemon and confines it (macOS sandbox, Landlock and seccomp) |
| `setup/searxng_program.py`, `setup/searxng_install.py` | The pinned SearXNG release, which homes run it without Docker, and its installation; `setup/default_server.py` tells whether a server at the default address is one this home relies on. No SearXNG code enters this repository |
| `daemon/sockets.py`, `daemon/loopback.py` | The daemon’s address: a Unix socket, or on Windows a loopback port whose number and token are in a private file. `_HEARTH_LOOPBACK=1` runs the Windows form on every system |
| `daemon/login_session.py` | Whether a process outlived its macOS login session, so a client replaces a daemon that can no longer launch Chrome |
| `daemon/offer_*.py` | The offer families’ daemon-side readers, under one public read budget |
| `offers/` | Priced offers and their tool definition and dispatch, loaded through `offers.register`: US cars, public travel, homes, job postings and one product's store prices |
| `offers/schema.py` | Offer kinds, topics and schema vocabulary shared by the CLI and tool |
| `offers/tool.py` | Offer tool definition, dispatch by family and argument errors |
| `offers/cars/contracts.py` | Car queries, providers, read callbacks and attributed evidence types |
| `offers/cars/scheduler.py` | Per-request queue, host pacing, deadlines and read budgets |
| `offers/cars/read_limits.py` | How a 429 or a proxy's 407 reads as coverage, shared by every offer reader: wait, or fix the proxy, never "open it in your browser" |
| `offers/cars/market_reads.py` | Selects and schedules market evidence for the car research paths |
| `offers/cars/history/values.py` | Reads claim values and interprets dated auction facts |
| `connected_browser/` | Reads through the user's own signed-in Chrome (an extension and a native host): sites the user grants, or any unprotected site in any-site mode; off by default |
| `connected_browser/arrival.py` | Waits, just after a start, for the person's Chrome to reconnect before a refused page is given up |
| `connected_browser/files.py`, `extension/tab-file.js` | A file the person's Chrome was answered with: taken from the paused response, held in memory for its one read, never written to disk |
| `changes/`, `engine/changes/` | Releases of a package or repository since a date, with their notes; the engine side reads registries and GitHub |
| `fallback/` | Optional Firecrawl recovery and its credit ledger |
| `evalkit/`, `evals/` | Eval runner, the cases, the accepted record, the search eval |
| `tests/unit/`, `tests/browser/`, `tests/support/` | Core-logic tests, real-Chrome fixture tests, fakes and manual product checks |

## Hard rules

The repository rules in `tests/unit/test_repo_rules.py` check runtime dependency licences,
prohibited packages and imports, and personal paths in tracked files.

1. **Blocked pages.** Report a detected check, login wall or empty search as such, never as
   content. Detection is heuristic. Every host restriction in machine policy applies to the reader.
2. **Video transcripts.** Platforms withhold captions from automated browsers (YouTube
   returns empty caption bodies to DevTools-controlled Chrome, even with the player's own
   token), and a video page is useless to an agent without its transcript. The video tier
   (`engine/video/reader.py`) therefore uses yt-dlp, which requests captions and metadata as the
   platforms' own clients do: captions and metadata only, never media, no login, and every
   request still goes through host admission and pacing. A video without captions has no
   transcript; there is no speech-to-text.
3. **Stay inside the repository.** Do not edit files outside this checkout. Do not change
   agent configuration (`~/.claude`, `~/.codex`, `~/.mcp.json`), Docker stacks or system
   settings. Runtime state belongs under `~/.hearth` and nowhere else.
4. **Network discipline.** Live requests go only to URLs in `evals/cases`, to public test
   pages you need to verify a behaviour, and to the local fixture server. Never fetch a
   page that needs a login. Never send more than two concurrent requests to one host.
   Do not run `hearth eval baseline`; it spends API credits and is run by the maintainer.
   Tests and manual policy checks must never use a real sensitive hostname; use
   `example-forum.com` for negative policy cases.
5. **No secrets in the repo.** No keys, tokens, cookies or personal data in code, tests,
   fixtures, logs or commit messages.
6. **Dependency licences.** Check new dependencies against the licence allowlist. Its sole
   MPL-2.0 exception is unmodified certifi. Keep GPL, AGPL and LGPL packages out of the
   code and tests.

## How to make common changes

- **Extraction, detection or a reader** (`distill`, `markdown`, `detect`, `pdf`, adapters):
  write a failing unit test on a small synthetic input, fix it, run `./scripts/check.sh`,
  then use `uv run hearth eval capture` if you have no stored captures. Run
  `uv run hearth eval run --offline` and `uv run hearth eval check`. The check prints
  a few lines and exits 1 if any case lost content.
- **A new eval case:** add it to `evals/cases/<category>.yaml` with strings copied verbatim
  from the page, then `uv run hearth eval capture --only <id>` and
  `uv run hearth eval run --offline --only <id>`. Never edit `evals/accepted.json` by hand;
  the maintainer accepts runs.
- **An MCP tool or CLI option:** change `mcp/server.py` and the `cli/` command modules together, update the
  tool's `description` (it is the only documentation the calling agent sees), the table in
  `docs/DESIGN.md` section 8, and a test that goes through `server.call_tool`.
- **Anything a calling agent reads** (`output/render.py`): keep inline replies small. Cap lists,
  say what was left out and name the file that has all of it.
- **The search engine list:** measure before changing `searxng/settings.yml`. Start a
  throwaway SearXNG on another port and run `evals/tools/search_eval.py --engines ...`;
  write the measurement into the settings comment.
- **Trying a change by hand:** `uv run hearth scrape <url>` with a temporary `HEARTH_HOME` starts a daemon
  for that home. Use the same home for `uv run hearth daemon stop` when you finish.

## Traps

- **Run the offline eval after every extraction change.** A stored score stays the same
  until the eval runs again. One extraction change lost three required passages.
- **Score search by page.** Counting bare domains as hits made one engine appear twice as good. Half its
  results were domain homepages.
- **Measure engine suspensions.** Extending a suspension keeps an engine out of the
  search mix for longer. Measure how many queries it answers when retries resume.
- **Never test a deny rule against the real host.** A temporary `HEARTH_HOME` loads no
  host rules, so the "denied" request goes out. Use `PolicyGate(Settings()).allows(url)`
  or `example-forum.com`.
- **Tests stay inside their temporary directories.** `tests/conftest.py` redirects
  `HEARTH_HOME` and the short socket folder. Hard-coded temp paths make test results depend on files from other runs.
- **Chrome must never take focus.** Pages open as background targets, and
  `tests/browser/test_focus.py` guards it. Run the browser suite after touching how Chrome
  is launched or how a page is opened. Run scripts in a page through
  `engine/browser/page_script.py`, never `page.evaluate`: Playwright's calls count as a
  click and let the page open pop-ups, which come to the front.
  The one exception is the ordinary Chrome window
  `hearth unlock` and the `unlock` tool open, because the person asked for it or is asked
  to act in it (with a notification); the test that shows it runs only
  with `HEARTH_VISIBLE_TESTS=1`.
- **Tests show nothing on the developer's screen.** On macOS the browser suite starts Chrome
  without windows or a Dock icon (`tests/support/screenless_chrome.py`), extension tests
  too.
- **Check the shape of API requests.** A fake that accepts any body can pass when the
  real API rejects that body. Make fakes validate requests and check the real shape once.
- **Pace live benchmarks.** Space queries at least two seconds apart and stop asking
  an engine that answers 429.
- **PDF parsing runs in a subprocess on purpose.** The native library is not thread-safe
  and a broken file can hang it; the scrape deadline kills the process.
- **A running session keeps the code it started with.** An MCP server lives as long as its
  session. List new fields of fingerprinted sections in `config._LATER_FIELDS` so clients
  that omit the new defaults still recognize the daemon. Keep the health response's field
  list stable. Keep every client path and its packaged data in the post-handshake load;
  the fresh-interpreter drift test exercises even interrupted batch replies. After an
  update, test a session before and after its first call, and a fresh command.

## Code

- Python 3.12 to 3.15 (code must run on 3.12), full type annotations, `mypy --strict` clean.
- Values are immutable: frozen pydantic models and frozen dataclasses. Functions return
  new values; they do not mutate their arguments. The distiller and the Markdown emitter
  are pure functions of their input.
- Small files and small functions: aim for under 400 lines per file and 50 per function.
  Split by responsibility, not by layer.
- Validate at the boundaries (MCP arguments, CLI arguments, HTTP payloads, config) with
  pydantic. Trust nothing that came from a web page.
- Expected failures are values (`Document.status`), not exceptions. Reserve exceptions for
  bugs and broken invariants. Never swallow an error silently; log it with context.
- Use `logging`, never `print`, outside the CLI's own output.
- Heuristics carry a one-line comment stating the reason and, where there is one, the
  eval case that motivated them.
- Before using a library API you are not certain of, check its current documentation.
  Playwright, the MCP Python SDK, pypdfium2 and the Chrome DevTools Protocol all change.

## Tests

Test the logic that can be wrong in interesting ways: snapshot decoding, distillation,
Markdown emission, block detection, policy and pacing, URL handling, the private-network
guard, cache keys and expiry, search routing, output budgets, adapter parsers.

Do not write tests for CLI plumbing, daemon wiring, trivial models or thin wrappers around
a library. Do not chase a coverage number; core logic at roughly 60–80% is the target and
going past 80% overall is a sign of low-value tests. Prefer a few tests with real fixtures
(a recorded snapshot, a recorded API payload) over many tests with mocks.

Fixtures must be small and must be your own or synthetic. Do not commit captured copies of
third-party pages; those live in `~/.hearth/evals`.

## Git

- Branch from `main` as `feat/<topic>` or `fix/<topic>`.
- Conventional commits: `feat:`, `fix:`, `refactor:`, `test:`, `docs:`, `chore:`. Commit
  in logical steps, not one giant commit.
- No tool or AI attribution in commit messages or pull request descriptions: no
  `Co-Authored-By` line for an assistant, no "Generated with" footer.
- Push your branch and open a pull request against `main`. The body states what was
  built, how it was verified (commands and their results), eval numbers where relevant,
  and any deviations from the design. Do not merge your own pull request.
- Do not force-push `main`. Do not rewrite published history.
