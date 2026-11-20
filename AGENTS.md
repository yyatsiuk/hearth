# Working in this repository

hearth is a local web reader for coding agents: a daemon that turns pages, PDFs, Office
files, papers and videos into Markdown, plus search, crawl and a docs library, behind a
CLI and an MCP server. `docs/DESIGN.md` is the source of truth for what is in, what is out
and why. If the design is wrong or impossible, say so in your pull request under
"Deviations" with the evidence. Do not quietly build something else.

## Start here

```bash
uv sync                       # install
./scripts/check.sh            # ALL gates: ruff check, ruff format, mypy, unit tests
./scripts/check.sh --fix      # let ruff fix what it can first
```

`./scripts/check.sh` must pass before you push. That local run is the gate. The workflow in
`.github/workflows/ci.yml` runs the same script, and it has been disabled since 2026-11-17, so
nothing re-checks a branch after the push. When you touch how a page is read or how Chrome is
driven, run the browser suite too. Other commands:

```bash
uv run pytest -q tests/unit/engine -k detect   # one area while you work
uv run pytest -q -m browser tests/browser      # real Chrome on local fixtures (not in CI)
uv run hearth eval run --offline               # re-score extraction from stored captures
uv run hearth eval check                       # short verdict against evals/accepted.json
uv run hearth eval run --live --only <case-id> # one case against the live web
uv run hearth doctor                           # is this machine set up?
```

`docs/DESIGN.md` is long (about 3,700 lines). Read sections 1-4 (why, what, scope,
decisions) for any change, then only the section for your area: fetch ladder and readers 5,
adapters 6, policy 7, MCP and CLI 8, daemon 9, search 10, evals 11.

## Where things are

| Path | What lives there |
|---|---|
| `src/hearth/models.py` | The contracts: `Document`, `ScrapeOptions`, statuses, search and crawl results |
| `src/hearth/engine/router.py` | The fetch ladder: cache, adapter, video, direct, browser, fallback |
| `engine/browser*.py`, `snapshot*.py`, `settle.py` | Driving Chrome and capturing a rendered page |
| `engine/distill.py`, `story_lists.py`, `markdown*.py` | Page to main content to Markdown; pure functions |
| `engine/detect.py` | Blocks, walls, error pages, paywall warnings |
| `engine/pdf*.py`, `office.py`, `video.py`, `transcript.py` | Readers for files and video |
| `engine/adapters/` | Site APIs (GitHub, Hacker News, Stack Exchange, arXiv, Hugging Face, registries); has its own README |
| `policy.py`, `throttle.py`, `egress/` | Host admission, pacing, the private-network guard, proxy routes |
| `search/`, `searxng/settings.yml` | Search client, fusion, the learned ranker and deep search; the engine list with the measurements behind it |
| `crawl*.py`, `library/` | Map, crawl and the local docs mirror |
| `output.py`, `sections.py` | Everything a calling agent reads: rendering, size budgets, outlines |
| `mcp_server.py`, `cli.py` | The two front doors; thin, they call the daemon |
| `unlock.py`, `passes.py`, `cli_unlock.py`, `engine/plain_window.py`, `engine/pass_use.py` | `hearth unlock`: a person passes a site's check in an ordinary Chrome window hearth does not drive, and the cookies it leaves are reused as a pass |
| `daemon/` | The Unix-socket service that owns the browser, cache and pacing |
| `fallback/` | Optional Firecrawl recovery and its credit ledger |
| `evalkit/`, `evals/` | Eval runner, the cases, the accepted record, the search eval |
| `tests/unit/`, `tests/browser/`, `tests/support/` | Core-logic tests, real-Chrome fixture tests, fakes and manual product checks |

## Hard rules

Rules 5 and 6 are also checked by `tests/unit/test_repo_rules.py`, which fails on a
copyleft package, an import of one or a home-directory path in a tracked file.

1. **Bot protection: no standing ban.** This file used to forbid anything that hides
   automation: CAPTCHA solving, stealth or fingerprint patches, a user-agent override,
   tampering with `navigator.webdriver`, TLS impersonation, proxy rotation. The project
   lifted that ban on 2026-11-17 so that hearth can read pages behind bot protection, as
   other open-source readers do. Such work is allowed when a task asks for it.
   The ordinary reader launches real Chrome that identifies itself as automated.
   An opt-in browser recovery tier changes automation markers in a separate owned
   browser after a detected challenge (`docs/BROWSER_RECOVERY.md`). Two things hold
   whatever the reader can do: a host
   with a rule in the machine policy keeps every restriction of that rule, and a wall is
   never returned as content.
   **Video transcripts.** Platforms withhold captions from automated browsers (YouTube
   returns empty caption bodies to DevTools-controlled Chrome, even with the player's own
   token), and a video page is useless to an agent without its transcript. The video tier
   (`engine/video.py`) therefore uses yt-dlp, which requests captions and metadata as the
   platforms' own clients do: captions and metadata only, never media, no login, and every
   request still goes through host admission and pacing. A video without captions has no
   transcript; there is no speech-to-text.
2. **Never click on a page.** The engine navigates, waits, scrolls and reads. It does not
   press buttons, accept dialogs or fill forms.
3. **Stay inside the repository.** Do not edit files outside this worktree. Do not change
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
6. **Permissive dependencies only.** hearth is Apache-2.0. Do not add a package under GPL,
   AGPL or LGPL to the code or the tests; check a new dependency's license before adding it.

## How to make common changes

- **Extraction, detection or a reader** (`distill`, `markdown`, `detect`, `pdf`, adapters):
  write a failing unit test on a small synthetic input, fix it, run `./scripts/check.sh`,
  then `uv run hearth eval run --offline` and `uv run hearth eval check`. The check prints
  a few lines and exits 1 if any case lost content.
- **A new eval case:** add it to `evals/cases/<category>.yaml` with strings copied verbatim
  from the page, then `uv run hearth eval capture --only <id>` and
  `uv run hearth eval run --offline --only <id>`. Never edit `evals/accepted.json` by hand;
  the maintainer accepts runs.
- **An MCP tool or CLI option:** change `mcp_server.py` and `cli.py` together, update the
  tool's `description` (it is the only documentation the calling agent sees), the table in
  `docs/DESIGN.md` section 8, and a test that goes through `server.call_tool`.
- **Anything a calling agent reads** (`output.py`): keep inline replies small. Cap lists,
  say what was left out and name the file that has all of it.
- **The search engine list:** measure before changing `searxng/settings.yml`. Start a
  throwaway SearXNG on another port and run `evals/tools/search_eval.py --engines ...`;
  write the measurement into the settings comment.
- **Trying a change by hand:** `uv run hearth scrape <url>` in your worktree starts that
  worktree's own daemon and Chrome. Run `uv run hearth daemon stop` when you finish.

## Traps

Each of these already cost time in this repository.

- **A stale eval record hides regressions.** A reader change shipped with three lost
  passages because the eval was not re-run after it. Run it after every extraction change.
- **Score search by page, not by domain.** An engine that returned bare domains for half
  its results looked twice as good as it was while hits were counted by host.
- **Measure; do not tune on a theory.** A longer engine suspension was set on the belief
  that retries prolong rate limits. It only removed the engine for longer.
- **Never test a deny rule against the real host.** A temporary `HEARTH_HOME` loads no
  host rules, so the "denied" request goes out. Use `PolicyGate(Settings()).allows(url)`
  or `example-forum.com`.
- **Tests stay inside their temporary directories.** `tests/conftest.py` redirects
  `HEARTH_HOME` and the short socket folder. A test once wrote to the machine's `/tmp` and
  failed whenever that folder already existed.
- **Chrome must never take focus.** Pages open as background targets, and
  `tests/browser/test_focus.py` guards it. Run the browser suite after touching how Chrome
  is launched or how a page is opened. The one exception is the ordinary Chrome window
  `hearth unlock` opens, because the person asked for it; the test that shows it runs only
  with `HEARTH_VISIBLE_TESTS=1`.
- **A fake that accepts anything proves nothing.** A request body passed every test and
  was rejected by the real API. Make fakes validate what they receive, and check the real
  shape once by hand.
- **Live benchmarks get the machine rate-limited.** Space queries two seconds apart, keep
  runs small, and stop asking an engine that answers 429.
- **PDF parsing runs in a subprocess on purpose.** The native library is not thread-safe
  and a broken file can hang it; the scrape deadline kills the process.
- **A running session keeps the code it started with.** An MCP server lives as long as its
  session, so after an update old client code talks to a new daemon. A settings field
  added to a fingerprinted section took the install down for every open session
  (2026-11-18). List such a field in `config._LATER_FIELDS`, never add a field to the
  health answer, and after updating a live install check that an already open session
  still works, not only a fresh command.

## Code

- Python 3.12, full type annotations, `mypy --strict` clean.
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
