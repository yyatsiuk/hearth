# For site operators

When reading a site, hearth does not click, type, solve a CAPTCHA or other check, log in on its own or rotate IP addresses. All reads follow host policy and pacing. Crawls also consult `robots.txt`. An individual URL read skips that check.

An ordinary scrape uses Chrome that announces automation. After each Chrome read, hearth also asks the page once over plain HTTP with its own `hearth/<version>` client; once a host's pages read the same both ways, hearth reads that host over HTTP first. After a detected bot check, it retries once in a separate background Chrome owned by hearth that does not announce automation. A check requiring interaction stays blocked. If hearth looks up an archived or open-access copy, it sends the URL to that service and labels the copy with its date when available.

| Behaviour | Default | How to turn it off |
|---|---|---|
| Retry in a second browser | On | Use `--no-browser-recovery` or disable the retry in [browser recovery settings](BROWSER_RECOVERY.md). |
| Look up archived or open copies | On | Set `archive` and `open_copy` to `false` in [copy settings](CONFIGURATION.md#copies-of-blocked-and-gone-pages). |
| Reuse cookies after you pass a check in an ordinary Chrome window | On request: yours, or an agent's `unlock` call | Close the window, use `--tools small`, or [forget the saved pass](USAGE.md#pages-behind-a-check). |
| Read through your signed-in Chrome on granted sites, or unprotected sites in any-site mode | Off | Disconnect in the extension or [turn off browser access](CONNECTED_BROWSER.md). |
| Compare with and then prefer plain HTTP (`hearth/<version>`) on hosts that read the same | On | Set `enabled = false` under `[http_first]` in [HTTP first](CONFIGURATION.md#http-first). |
| Send eligible blocked pages to Firecrawl within a credit cap | Off | Use `--no-fallback` or disable [paid recovery](CONFIGURATION.md#firecrawl-recovery-optional). |
| Plain HTTP for every public HTML page, or a retry of a blocked file with Chrome's network signature (optional reader) | Off | Set `public_html` and `enabled` to `false` in [HTTP reader settings](BROWSER_HTTP.md). |
| Read video captions and metadata only | On video URLs | Skip video URLs or deny the video host in [host policy](CONFIGURATION.md#host-policy). |
