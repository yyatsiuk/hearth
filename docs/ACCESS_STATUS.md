# Web access delivery status

The access features below are merged into main. Availability does not mean a feature
is enabled or proven to improve every site.

| Feature | Delivery | Evidence and limits |
|---|---|---|
| Stop after a rate limit | [PR12](https://github.com/yyatsiuk/hearth/pull/12) | Prevents later paid escalation, including Retry-After: 0. Native HTTP and connected redirects also stop at response headers. |
| Automatic owned-browser recovery | [PR13](https://github.com/yyatsiuk/hearth/pull/13) | Normal CLI/MCP retry after a detected bot check, on by default. The November 20 study attributed 23 gains to recovery. |
| Reproducible blocked-page benchmark | [PR14](https://github.com/yyatsiuk/hearth/pull/14) | Frozen readers, separate baselines, durable attempts, rate-limit stops and paired scoring. Larger run: 48 hosts, 143 calls. |
| Recovery cookies retained between runs | [PR15](https://github.com/yyatsiuk/hearth/pull/15) | Dedicated bounded profiles, one writer, expiry/reset and crash recovery. Real-browser tests prove cookie reuse and fresh content; additional live clearance benefit is unmeasured. Fresh remains the default. |
| Public HTML over identified HTTP | Available via CLI and MCP | [34 live URLs and 181 archived articles](evals/public-html-http.md). Zero verified new blocked-page recoveries. |
| Browser-like HTTP/TLS using curl_cffi | [PR16](https://github.com/yyatsiuk/hearth/pull/16) | Optional typed-document recovery through the existing relay and parsers. Functional CLI/MCP tests pass; tiny public pilot found no gain. Off by default. |
| Read through a granted signed-in browser | [PR17](https://github.com/yyatsiuk/hearth/pull/17) | Explicit single-page CLI/MCP reader. Installed-wheel fixture proves the native host/extension/authenticated JavaScript path. Automatic CLI/MCP login fallback additionally verified on stock Django admin 5.2.19, served locally with a disposable account. External account and subscription coverage is untested. |
| Paid hosted fallback | [Firecrawl integration](CONFIGURATION.md) | Opt-in after local and copy recovery, with a monthly budget. Stats and doctor show credits per recovered read for tracked calls. |

## Use the shipped features

- Automatic retry after a bot check: on by default. `--no-browser-recovery` or MCP
  `browser_recovery=false` turns it off for one read, and
  `[browser_recovery] enabled = false` for the install. See
  [browser recovery](BROWSER_RECOVERY.md).
- Keep recovery cookies: `[browser_recovery] profile = "persistent"`.
  `hearth recovery reset` removes idle kept state.
- Public HTML over identified HTTP is included in the core install. Use
  `hearth scrape URL --browser-http`; the optional `browser-http` extra adds native
  transport for typed files. [HTTP reader](BROWSER_HTTP.md)
- Existing session: install and grant the extension, then
  `hearth scrape URL --browser connected`. MCP additionally requires
  `[connected_browser] allow_mcp = true`. See [connected browser](CONNECTED_BROWSER.md).
  For automatic login fallback on ordinary single-page scrapes, also add the application
  origin to `connected_browser.login_fallback_origins`. For a read through the profile
  after a visitor check, add a shop origin to
  `connected_browser.visitor_check_fallback_origins` with a `[[connected_read_limits]]`
  path limit. Both default lists are empty.

## Evaluation

On a local installation of django-allauth 65.22.1, both CLI and stdio MCP recovered
the protected page behind the stock email-code login. Both had returned the login
wall before this change. The reads used an existing session and sent no emails or
forms. [Setup and verification](CONNECTED_BROWSER.md)

[The November 17 comparison](evals/browser-recovery-2026-11-17.md) reports both baselines
separately: quote-matched wall pairs 6→12, six gains and zero losses among valid pairs; control passages
59/60 and 57/60→60/60. Five gains are attributable recovery-tier wins after both
baselines failed (five of 13 consistently blocked pages). One excluded candidate call
was daemon-busy on a page both baselines read; counting it as failure adds a loss.
The statistical signal does not survive conservative sensitivity checks. Quote matching
does not prove completeness; some returned pages
include advertising or navigation noise.

On November 20, the larger development and held-out halves both passed. The owner
audited 23 recovery-tier gains on 11 hosts with one protection label. One recovery
read returned only a numeric page index. The revised reader retains the original wall
for that result. [Larger comparison and acceptance replay](evals/browser-recovery-2026-11-20.md)

[The HTTP pilot](evals/browser-http-2026-11-17.md) has one valid pair, both Cloudflare
walls, plus an ordinary timeout. It provides no reason to enable native HTTP by default.

[The driver comparison](evals/recovery-drivers-2026-11-17.md) ran seven of nine planned
calls; one host was stopped after a login wall. On the two complete host triples,
stock immediate inspection and Patchright each recovered 0/2 pages; delayed stock
inspection recovered 1/2 (1/3 across all its calls). Both drivers passed the same 20
local guard tests. The delayed gain occurred on that host's first call and is
unreplicated. Hearth retained stock Playwright and its immediate inspection start.

The offline extraction set has 129 captures. Two accepted-record failures (Blind's
saved timeout and TechCrunch missing passages) reproduced on main before these changes;
a Gutenberg capture is rate-limited. The accepted record was not rewritten.

## Pending or conditional

- Reddit credentials for testing the Reddit adapter are deferred by a maintainer decision.
- External signed-in application/subscription coverage and branded-Chrome/Linux setup
  have not been established; personal-account cases require the operator's own grants.
- Recovery profile persistence has local mechanism evidence, not a measured public
  clearance improvement.
- The driver/inspection comparison is closed; no Patchright adoption, new delay
  setting or custom replacement driver is supported by the current evidence.
- Firecrawl's monthly cost per recovered read is available in `hearth stats` and
  `hearth doctor`. The 119 archived Firecrawl benchmark responses lack billing
  metadata and cover none of the 881 URLs in the blocked-page benchmark. A
  real-world cost per recovery for the remaining blocked pages requires
  paired reads with recorded charges. Declared-agent registration and paid-access
  enrollment remain open.
- The November 20 study obtained held-out confirmation, and recovery is now on by
  default. The failed-read latency after the new stop condition has only been measured
  locally.
