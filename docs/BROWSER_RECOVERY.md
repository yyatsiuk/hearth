# Automatic browser recovery

By default, a normal scrape that meets a detected bot challenge retries the page once in
a separate owned background Chrome that does not announce automation, then continues to
open/archived copies and optional paid recovery if the page is still blocked.

```bash
hearth scrape 'https://example.com/article' --browser-recovery
hearth scrape 'https://example.com/article' --no-browser-recovery
hearth scrape 'https://example.com/article' --browser-recovery --timeout 90
```

MCP `scrape` accepts `browser_recovery=true|false` and `timeout_s`. Omitted recovery
uses the daemon's `[browser_recovery] enabled` setting, which defaults to `true`. Pass `--no-browser-recovery` or MCP
`browser_recovery=false` to turn it off for one read, or set `enabled = false` to turn
it off for the install.

```toml
[browser_recovery]
enabled = true # false turns the retry off
timeout_s = 40
profile = "fresh" # fresh | persistent
```

The daemon rereads `config.toml` when the file changes. To turn off recovery for all
agents using the daemon, set `enabled = false` in that file; it applies to the next read.
The daemon inherits environment variables from the process that started it and keeps them
until `hearth daemon stop`.

The retry runs inside the read's own deadline: 30 seconds when the caller gives none, the
caller's `--timeout` / `timeout_s` otherwise (docs/DESIGN.md section 5, One budget). It gets
the time left, at most `timeout_s` (40), less 2 seconds for closing its Chrome (12 on a kept
profile), and it is not started with less than 10 seconds for itself; the reply then says
it was not tried. Queue time is excluded only for bulk scheduling.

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
attempt. On a cache miss a scrape can reuse an `ok` reading of the original page made with
recovery off, including by a batch, an `evidence` call or a deep search (`same_with_recovery`).
A block, copy or paid reading from a different reader still requires a new read. For ten minutes after a failed public recovery, the same reader answers a repeat of that address from memory. It reads another address on the origin normally. A success clears the record, and a refusal reports the earlier failure’s age and skips recovery. Use `--fresh` for a full attempt once any server-requested pause ends.

Crawls, deep-search glances and `evidence` page reads never use this tier. Batch and eval
jobs never use it: an unset option means off there whatever the config says, `batch_scrape`
has no option to set it, and the eval kit sets it off. The pages a search reads for `scrape_top` are ordinary scrapes and use it. Recovery
shares ordinary browser capacity and starts at most two additional Chrome processes
concurrently. Fresh profiles are removed when the attempt finishes.

## Local DevTools access

The ordinary headless reader and the macOS hidden reader launched from a standalone
executable use an inherited pipe. A macOS app bundle launches via `open -g -j` to keep
it hidden and avoid taking focus. LaunchServices can forward standard streams, while
Chrome requires descriptors 3 and 4 for its DevTools pipe. Recovery in either mode
opens two independent sessions. Its network guard attaches before navigation and
Playwright attaches later for capture. Playwright's `connect_over_cdp` accepts a
WebSocket endpoint for an existing browser and cannot attach to its inherited pipe.

These launches ask Chrome for an ephemeral loopback port. Hearth finds a process using
its profile and reads the browser WebSocket URL from that profile. This check does not
authenticate the listener. Other local processes can discover the port and control the
browser while it runs.
The ordinary reader closes after the idle timeout (120 seconds by default), and recovery
closes its browser at the end of each attempt even when it keeps the cookie store.

## Keeping clearance between runs

Set `[browser_recovery] profile = "persistent"` to retain the recovery browser's cookie
store after a successful, non-thin read. CLI and MCP use this setting through the same
engine. Each host, route configuration/credential identity, browser binary and mode gets
separate state under `$HEARTH_HOME/chrome`. No personal browser profile is imported.

Only cookies and Hearth's ownership metadata survive. On Windows, Chrome's key for those
cookies survives too. Workers, caches, preferences and
old debugging endpoints are removed before launch and after shutdown. This deliberately
does not preserve a complete browsing profile: cached pages and background workers must
not stand in for a newly admitted network read. Cookie files are credentials; profile
directories are private, and their values never enter the returned document or logs.

A nonblocking file lock allows one writer per profile. A busy profile uses a disposable
one; expired or unaccepted idle profiles are reclaimed before each persistent launch.
Profiles expire seven days after creation. At most 24 kept profiles are allocated;
at capacity, new hosts use disposable state until expiry or reset. Each kept cookie store is capped
at 10 MiB. A failed, blocked or thin read discards its kept profile after verified shutdown.
No browser remains running between successful reads. If the process keeping the profile is killed, its next read verifies and stops the orphan
before launch.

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

In the [48-host, 143-call comparison](evals/browser-recovery-2026-11-17.md), enabling
recovery gained six scored reads and lost none against each of two runs with recovery
off. Five recovery reads succeeded where both ordinary reads failed. With recovery
enabled, all 60 required control passages survived. The threshold for a held-out
confirmation was ten gains.

In the [November 20 comparison](evals/browser-recovery-2026-11-20.md), recovery met the
decision rule on both halves. In that study, recovery gained 23 reads across 11 hosts
with the same kind of check. One apparent success was a miss. Both ordinary reads of a paper returned an
archived PDF, while the recovery read returned only page numbers. The recovery text
check now requires alphabetic content.

Captchas, iframe-based challenges, login walls and incomplete JavaScript applications
can remain unreadable. Persistence and browser-like HTTP were not mixed into that
comparison; their local mechanism tests do not establish additional live recovery.

The separate [driver comparison](evals/recovery-drivers-2026-11-17.md) found no observed
Patchright gain on two hosts with complete comparisons. Delaying stock inspection
recovered one page once, on that host's first call; this has not been replicated.
A third host was stopped after a login wall. Both drivers passed the same local guard
tests. Hearth retained stock Playwright and its immediate inspection start.
