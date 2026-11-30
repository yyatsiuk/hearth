# Automatic browser recovery

By default, a normal scrape that meets a detected bot challenge retries the page once in
a separate owned background Chrome that does not announce automation, then continues to
open/archived copies and optional paid recovery if the page is still blocked. The
ordinary first read is unchanged. The retry uses the same CLI, MCP tool and extractor.

```bash
hearth scrape 'https://example.com/article' --browser-recovery
hearth scrape 'https://example.com/article' --no-browser-recovery
hearth scrape 'https://example.com/article' --browser-recovery --timeout 90
```

MCP `scrape` accepts `browser_recovery=true|false` and `timeout_s`. Omitted recovery
uses the daemon's `[browser_recovery] enabled` setting, including when an older client
omits the field. The shipped setting is `true`. Pass `--no-browser-recovery` or MCP
`browser_recovery=false` to turn it off for one read, or set `enabled = false` to turn
it off for the install.

```toml
[browser_recovery]
enabled = true # false turns the retry off
timeout_s = 40
profile = "fresh" # fresh | persistent
```

The default was `false` until the November 20 comparison. A session opened before the
change still runs its old code, and its policy fingerprint must match the updated
daemon's, so the fingerprint counts an unset `enabled` as the old `false`. Such a session
keeps working, and the updated daemon retries for it too. As a result the fingerprint
cannot tell an unset `enabled` from `enabled = false`. The daemon rereads `config.toml`
before each read, so a change there takes effect. It takes environment variables from
the process that started it, so `HEARTH_BROWSER_RECOVERY__ENABLED=false` set for one
agent alone may not reach it; set `enabled = false` in `config.toml`.

The retry runs inside the read's own deadline: 30 seconds when the caller gives none, the
caller's `--timeout` / `timeout_s` otherwise (docs/DESIGN.md section 5, One budget). It gets
the time left, at most `timeout_s` (40), less 2 seconds for closing its Chrome (12 on a kept
profile), and it is not started with less than 10 seconds for itself; the reply then says
it was not tried. Until 2026-11-26 the retry added up to 43 seconds past the deadline. A
challenge answered with HTTP 403 and `cf-mitigated: challenge` is no longer waited out by
the ordinary read first, so the retry starts about 2 seconds into the read instead of 17.
Queue time is excluded only for the existing bulk scheduling contract.

By default the new browser has a fresh disposable profile. It removes Chrome's automation flag
and uses `AutomationControlled` disabling; the ordinary reader still announces
automation. Initial navigation uses a small raw CDP guard, then stock Playwright reads
the rendered page. There are no page clicks, CAPTCHA-solving service, personal cookies,
profile copying or proxy rotation. A challenge that requires interaction remains blocked.

Host admission, `retry_on_block`, pacing, private-address checks and selected egress
routes apply to both attempts. Rate limits and retained `Retry-After` stop all further
recovery. Successful documents report `tier=browser_recovery` and retain their actual
snapshot. Thin results, readings with fewer than 50 alphabetic text units after stripping URL
targets, and failed attempts retain the original wall.
An exception during the optional retry preserves the original status, evidence and next
step, records `browser_recovery_failed`, and ends recovery for that read.
The browser skips explicit
human-verification forms and firewall reference pages. With the default request timeout,
a retry still showing a stable HTTP 403 interstitial after 31 active seconds gives up. Cache identity separates
enabled and disabled reads, so a block cached with recovery off does not stop a scrape's
attempt. An `ok` reading is the same either way (recovery acts only on a block): since
2026-11-30 a scrape that finds nothing under its own key takes an `ok` reading of the page
itself cached with recovery off, by a batch, an `evidence` call or a deep search
(`same_with_recovery`). A cached block, a copy or a paid reading is still read again.

Crawls, deep-search glances and `evidence` page reads never use this tier. The default
does not enable it for batch or eval jobs; those require an explicit per-request
selection. The pages a search reads for `scrape_top` are ordinary scrapes and use it. Recovery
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
on both halves, and the maintainer then made recovery the default. The audit credited
23 gains on 11 hosts with one kind of check. Both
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
