# Automatic browser recovery

When enabled, a normal scrape retries a detected bot challenge once in an owned
background Chrome, then continues to open/archived copies and optional paid recovery
if the page is still blocked. It uses the same CLI, MCP tool and extractor.

```bash
hearth scrape 'https://example.com/article' --browser-recovery
hearth scrape 'https://example.com/article' --no-browser-recovery
hearth scrape 'https://example.com/article' --browser-recovery --timeout 90
```

MCP `scrape` accepts `browser_recovery=true|false` and `timeout_s`. Omitted recovery
uses the daemon's `[browser_recovery] enabled` setting, including when an older client
omits the field. The shipped setting is `false`. With the setting enabled, pass
`--no-browser-recovery` or MCP `browser_recovery=false` to turn it off for one read.

```toml
[browser_recovery]
enabled = false
timeout_s = 40
profile = "fresh" # fresh | persistent
```

The ordinary read starts with 30 seconds. With no explicit caller timeout, recovery
can extend that budget, up to 120 seconds of active time across all tiers. An explicit
`--timeout` / `timeout_s` is a hard cap, including an explicit 30 seconds. Recovery
skips when there is insufficient time for the attempt and cleanup. The default recovery
attempt gets 40 seconds. With no caller timeout the controller asks for 43 remaining
seconds on a fresh profile or 53 on a kept profile, within the 120-second ceiling. Queue time is
excluded only for the existing bulk scheduling contract.

By default the new browser has a fresh disposable profile. It removes Chrome's automation flag
and uses `AutomationControlled` disabling; the ordinary reader still announces
automation. Initial navigation uses a small raw CDP guard, then stock Playwright reads
the rendered page. There are no page clicks, CAPTCHA-solving service, personal cookies,
profile copying or proxy rotation. A challenge that requires interaction remains blocked.

Host admission, `retry_on_block`, pacing, private-address checks and selected egress
routes apply to both attempts. Rate limits and retained `Retry-After` stop all further
recovery. Successful documents report `tier=browser_recovery` and retain their actual
snapshot. Thin results, readings with fewer than 50 alphabetic text units after stripping URL
targets, and failed attempts retain the original wall. The browser skips explicit
human-verification forms and firewall reference pages. With the default request timeout,
a retry still showing a stable HTTP 403 interstitial after 31 active seconds gives up. Cache identity separates
enabled and disabled reads; cached blocks do not start another browser attempt.

Crawls and deep-search glances never use this tier. Config defaults do not enable it
for batch or eval jobs; those require an explicit per-request selection. Recovery
shares ordinary browser capacity and starts at most two additional Chrome processes
concurrently. Fresh profiles are removed when the attempt finishes.

## Keeping clearance between runs

Set `[browser_recovery] profile = "persistent"` to retain the recovery browser's cookie
store after a successful, non-thin read. CLI and MCP use this setting through the same
engine. Each host, route configuration/credential identity, browser binary and mode gets
separate state under `$HEARTH_HOME/chrome`. No personal browser profile is imported.

Only cookies and Hearth's ownership metadata survive. Workers, caches, preferences and
old debugging endpoints are removed before launch and after shutdown. This deliberately
does not preserve a complete browsing profile: cached pages and background workers must
not stand in for a newly admitted network read. Cookie files are credentials; profile
directories are private, and their values never enter the returned document or logs.

A nonblocking file lock allows one writer per profile. A busy profile uses a disposable
one; expired or unaccepted idle profiles are reclaimed before each persistent launch.
Profiles expire seven days after creation. At most 24 kept profiles are allocated;
at capacity, new hosts use disposable state until expiry or reset. Each kept cookie store is capped
at 10 MiB. A failed, blocked or thin read discards its kept profile after verified shutdown.
No browser remains running between successful reads. After a killed owner, the next read
of that profile verifies and stops the orphan before launch; immediate cleanup after
SIGKILL is not promised.

`meta.recovery_profile` reports `fresh`, `kept_new`, `warm`, `fresh_busy` or
`fresh_capacity`. Warm means a retained cookie store was loaded; it does not prove the
site accepted a clearance cookie. Fresh remains the default pending repeat-read evidence.
Kept profiles reserve extra cleanup time for Chrome to flush its cookies.

```bash
hearth recovery reset
```

Reset deletes idle kept profiles and reports busy profiles it skipped. It is independent
of the user-assisted `hearth unlock` / `hearth passes` store; resetting recovery profiles
does not remove those passes.

This is an experimental access improvement, not a promise of complete content. The
[48-host, 143-call comparison](evals/browser-recovery-2026-11-17.md) found six scored
gains and no losses against each of two baselines, with five recovery-tier wins where
both baseline reads failed. All 60 candidate control passages survived. The preset
ten-gain threshold was missed, so no held-out confirmation or default-on promotion
followed. This supersedes the earlier 24-page exploratory panel.

The [November 20 comparison](evals/browser-recovery-2026-11-20.md) met the frozen rule
on both halves. The audit credited 23 gains on 11 hosts with one kind of check. Both
ordinary reads of one paper returned an archived PDF. The candidate returned only
page numbers, which the revised text gate rejects.

Captchas, iframe-based challenges, login walls and incomplete JavaScript applications
can remain unreadable. Persistence and browser-like HTTP were not mixed into that
comparison; their local mechanism tests do not establish additional live recovery.

The separate [driver comparison](evals/recovery-drivers-2026-11-17.md) found no observed
Patchright gain on two hosts with complete comparisons. Delaying stock inspection
recovered one page once, on that host's first call; this has not been replicated.
A third host was stopped after a login wall. Both drivers passed the same local guard
tests. Hearth retained stock Playwright and its immediate inspection start.
