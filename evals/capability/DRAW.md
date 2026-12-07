# Drawing and rechecking pages

Run a draw only at the corresponding stage of the protocol. The fixture command in the kit README uses invented inputs. Before freeze, run the source trial and inspect its private journal. It attempts exactly one candidate per source and records the qualification outcome. A rejection ends that source’s trial. It never launches an agent.

```sh
uv run playwright install chromium
uv run --with pandas==3.1.2 --with pdfplumber==0.11.10 python -m evals.capability.trial \
  --as-of "$TRIAL_TIME_UTC" --private "$BENCH/source-trial"
```

The 14 source and format checks cover Tranco, five PDF sources, CSV and XLSX, three long-page indexes, PyPI and GitHub releases, and HN-linked YouTube captions. Offline fixtures also exercise the reused package and shared-link frames. Each runs its own qualifier and records a locator with an exact value, a code hash, a wall cause, or the first twelve words of a captured prose block. The trial writes `trial-journal.jsonl` privately. A failed source makes the command exit unsuccessfully. Quota failures stop it immediately. Repeating the command with the same timestamp replays available captures and regenerates the journal. Keep the trial directory separate from all task draws.

The pilot command acquires real pages and invokes the task authors and checker. Readable tasks also receive two memory screens.

```sh
uv run playwright install chromium
uv run --with pandas==3.1.2 --with pdfplumber==0.11.10 python -m evals.capability.sample \
  --seed pilot --as-of "$PILOT_TIME_UTC" --private "$BENCH/pilot-draw" \
  --out "$BENCH/pilot-tasks" --runtime "$BENCH/runtime"
```

Give `--as-of` a time including its UTC offset. For a scored draw, use the first sixteen lowercase hex digits of the named block's hash, its timestamp, and new private and public output folders. Record the source snapshots before deleting the private folder. Keep a pilot's public-format files outside the published result. The scored task manifest and draw ledger are suitable for publication after review. The script refuses to overwrite different public output. Use `--block-a-80` only if the predeclared cost cut applies. `CAPABILITY_CHROMIUM` may name an explicit Playwright-compatible Chromium executable. Record its version with the freeze. It uses a new logged-out context and records the version in each capture.

Block A takes 50 unique pages from each source. The pilot takes two A1 pages and one of every other row, in protocol order. It exercises twelve tasks. Row, slot, attempt and purpose are mixed into independent random streams, so revisiting a rejected draw cannot change another row's stream. The task files use one-based ordinals. Character positions and seconds begin at zero. Every candidate gets a decision and reason. URLs attached to a policy denial, private address or exact overlap are suppressed. The draw reuses the same stratum after a checker or memory rejection. Writers get up to 32 seeded blocks per candidate, with an explicit draw rejection on exhaustion.

| Frame | What the sampler selects |
|---|---|
| Packages | The last main-branch commit changing the monthly hugovk JSON at or before the seed instant. Use the first 1,000 rows. A1, B5 and C1 draw a package, take Documentation or Homepage from PyPI, then choose uniformly among distinct same-host HTTP(S) links other than the landing page. On GitHub both the landing and link must stay within the package repository. The draw summary counts kept A1 tasks from GitHub homepage fallbacks and rejections when a landing leaves the repository or offers no repository link. B6 takes version metadata instead. |
| Shared links | HN Algolia stories with at least 200 points and an outside HTTP(S) link. Take the preceding 90 days for A2 and 365 days for B7. Bisect time ranges until every hit fits one response. Deduplicate posted URLs. B7 retains YouTube hosts. |
| B1 | Shuffle the union of package and shared-link candidates and consume at most 1,500. Then shuffle the first 5,000 hosts from the latest Tranco list created at or before the seed instant. Tranco creates each day's list at about 22:00 UTC that day, so an earlier draw uses the previous day's list. First require a plain fetch with a browser user agent to return HTTP 200 with HTML and no detected visitor check. Record its status in the ledger. The decision compares every rendered eight-word run, counting repeated occurrences, with the plain HTML's runs. Use the ledger's pool and qualification counts when reporting screening. |
| B2 | Two apiece from the last 30 days of arXiv submissions (paginated Atom), NIST publication search, OSTI.GOV technical reports, the Court's current and preceding slip-opinion terms, and the RFC Editor XML index. OSTI.GOV replaced GAO reports and testimonies, because GAO's site answers every automated request with HTTP 403. For NIST, discover the displayed pagination, shuffle pages, then shuffle records within each page. The two NIST draws may therefore share an index page. Follow a NIST publication record to its PDF. The OSTI.GOV frame is the Department of Energy technical reports with full text entered by the day before the seed. Read its size from the records API, shuffle offsets without replacement and take each record's full-text PDF. The Court and RFC frames select the listed PDF directly. PDF downloads stream to disk with no size cap. Only PDFs with at least twenty pages and extractable text qualify. |
| B3 | Query the public data.gov.au CKAN catalogue's resource-format facet (exact values `CSV` and `XLSX`), sorted by dataset ID. catalog.data.gov retired its CKAN API in 2026. Shuffle offsets without replacement, then pick a matching download uniformly within that dataset. Five CSV and five XLSX files. Read UTF-8 CSV or the first XLSX sheet with pandas and openpyxl, preserving display strings where supplied. Require 50 data rows, less than 50 MB, distinct headers and a populated unique key. Choose the key, value column and row independently. |
| B4 | Four RFC Editor HTML pages, three W3C Recommendations, three man7 manual pages. Enumerate the RFC XML index, W3C specifications API and man7 alphabetical directory. W3C's latest-version record must identify a Recommendation. When a frame is exhausted, use the remaining RFC, W3C, then man7 stream. Draw a uniform character offset in the entire rendered text. |
| B5 | Sample an eligible visible preformatted code block and retain its heading and prefix in the private recipe. The public gold contains normalized hashes. Rechecking requires exactly one matching heading and prefix even if other blocks moved. |
| B6 | Five PyPI and five GitHub projects. Partition the GitHub search by star count until each shard fits the API's 1,000-item limit. Require at least 20,000 stars; load all REST release pages and require at least ten public releases with notes. Take the first upload of each PyPI version. Choose an inclusive window of 90–365 days ending at least 30 days before the seed. Count all PyPI versions in the window or nominate an inline-code token that is mentioned by exactly one GitHub release in that window. |
| B7 | Read logged-out metadata with yt-dlp and retrieve English caption text only. Select a uniform 60-second window from a video lasting 5–120 minutes. The writer and checker receive the title, description and chapters as exclusions. |
| C1 and C2 | C1 uses further package documentation pages. C2 uses further mixed package/shared draws on ten distinct hosts. Replace the last path component with two words drawn independently from the vocabulary committed in pools_flags.py and four seeded hex digits. A plain curl fetch and a separate Chromium navigation must establish a missing page or generic homepage. |

The GitHub and catalogue searches, live documentation links, publication indexes and HN point counts reflect what the providers returned at acquisition. The date filter cannot reconstruct historical star counts, HN vote counts or index edits. The private HTTP cache retains response bytes for replay. GitHub's public quota, API changes, missing pagination or a transport outage can interrupt a draw. An index or quota failure cannot be scored as a rejected candidate. Resume the same draw after resolving the outage. No API credentials are needed. Provider API changes need a reviewed harness fix and the freeze rules apply.

## Private inputs and manual checks

The overlap loader reads public cases and development panel manifests under `~/.hearth/evals/panels`. Override the eval root with `--private-evals` for a portable copy. Missing panels stop the draw. The standalone check emits only the number of matches.

```sh
uv run python -m evals.capability.overlap "$TASKS/tasks.jsonl"
```

The machine policy file defaults to `~/.config/hearth/policy.toml`. `HEARTH_POLICY_FILE` can name an explicit machine policy. Browser navigation uses a loopback proxy that checks host policy and public DNS addresses. Top-level navigations share the host’s start interval with plain HTTP and obey its concurrency limit. Allowed subresources continue immediately, including scripts, styles, images and GET fetches. The proxy still caps simultaneous connections per host. Chromium suppresses form submissions and other non-GET/HEAD requests, media and WebSockets. A blank view, a B1 page that fails the criterion with suppressed requests, or a questionless Block A capture with suppressed requests requires ordinary logged-out review. It opens independent HTTP and TLS connections. Curl makes its own requests. Source bytes, screenshots, browser DOM, captions and replay recipes stay under the private draw home.

If a challenge, apparent Block A death or failed render needs a person, the sampler stops on that slot. In the private draw folder, read the corresponding `manual/*.pending.json`. It names the URL, the reason for review and the response filename. Open the URL in an ordinary logged-out browser, without signing in or solving a check. Write the observation under `manual/` using that filename, set `captured_at` to the actual timezone-aware capture time and rerun the same command. For example, an invented response for a page that stopped at a login is

```json
{"url":"https://draw.example/article","captured_at":"2030-01-01T12:00:00+00:00","outcome":"walled","cause":"login","text":"Sign in to read this article.","title":"Article","heading":"Sign in"}
```

Use `readable` with copied visible text, `gone` for a confirmed dead page, or `walled` for a login or paywall. Use `visitor_check` when the independent browser cannot read the page through a visitor check. This rejects the candidate with a no-gold reason. Use `no_fact` for a confirmed page with no checkable fact. For a readable documentation landing page supply its visible links as a JSON array named `links`. For a manual code page include `code` as heading/text pairs. No credentials, cookies, saved passes or personal information belong in these observations. Pass `--no-manual` to the sampler or source trial when nobody is available to observe pages. A candidate needing a new observation is logged as rejected with its reason. The sampler refills the slot from its stratum. The trial advances to the next source and marks the trial incomplete. Both commands report the manual-unavailable count per row. Each recheck requests a fresh manual response and archives it after use. A previous observation cannot certify that a page still says the same thing.

The recheck command in the kit README uses the private task recipe from the original draw. It resolves the original column/key, release window, video interval, PDF page or text position. Preserve the entire private draw directory through the after-run check.
