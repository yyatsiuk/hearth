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
uses `[browser_recovery] enabled` in config; the shipped default is `false` pending
a larger independent evaluation. Enabling the setting makes single scrapes use the
fallback automatically. No separate script or service is needed.

```toml
[browser_recovery]
enabled = false
timeout_s = 40
```

The ordinary read starts with 30 seconds. With no explicit caller timeout, recovery
can extend that budget, up to 120 seconds of active time across all tiers. An explicit
`--timeout` / `timeout_s` is a hard cap, including an explicit 30 seconds. Recovery
skips when there is insufficient time for the attempt and cleanup. Queue time is
excluded only for the existing bulk scheduling contract.

The new browser has a fresh disposable profile. It removes Chrome's automation flag
and uses `AutomationControlled` disabling; the ordinary reader still announces
automation. Initial navigation uses a small raw CDP guard, then stock Playwright reads
the rendered page. There are no page clicks, CAPTCHA-solving service, personal cookies,
profile copying or proxy rotation. A challenge that requires interaction remains blocked.

Host admission, `retry_on_block`, pacing, private-address checks and selected egress
routes apply to both attempts. Rate limits and retained `Retry-After` stop all further
recovery. Successful documents report `tier=browser_recovery` and retain their actual
snapshot. Thin results and failures retain the original wall. Cache identity separates
enabled and disabled reads; cached blocks do not start another browser attempt.

Crawls and deep-search glances never use this tier. Config defaults do not enable it
for batch or eval jobs; those require an explicit per-request selection. Recovery
shares ordinary browser capacity and starts at most two additional Chrome processes
concurrently. Recovery profiles are removed when the attempt finishes.

This is an experimental access improvement, not a promise of complete content. The
earlier 24-page panel had eight useful-content gains, one control with missing passages,
and no held-out confirmation. That panel predates the integration and budget fixes in
this version. It is not the acceptance result for this source. Captchas, iframe-based
challenges, login walls and incomplete JavaScript applications can remain unreadable.
