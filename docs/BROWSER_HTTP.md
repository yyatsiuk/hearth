# HTTP reading for public HTML and typed files

Enable HTTP reading for one CLI or MCP scrape with `hearth scrape URL --browser-http`
or `browser_http=true`. For automatic use on ordinary HTML, set `public_html` in
Hearth's config. The existing `enabled` key controls typed files independently.

```toml
[browser_http]
public_html = true
timeout_s = 8
```

### Public HTML

For an ordinary public page, Hearth sends a bounded GET identifying itself as
`hearth/<version>`. The direct client advertises HTML and negotiates HTTP/2 when
available. It uses normal host admission and pacing and stores no cookies.
A successful static read has tier `direct` and `meta.html_source="http"` in CLI JSON.
The parser preserves article Markdown including links, lists and indented code.
Chrome can render a complete anonymous HTML response without a second document GET.
Scripts, styles, CSP and subresource admission still apply. CLI JSON records tier
`browser` and `meta.html_source="http_rendered"` when Chrome actually used that
response. Cookie-setting responses, redirects, variants and private responses keep
the normal browser navigation. Explicit refusals end the origin read. This path
comes with the core install.

In the [34-page public HTML evaluation](evals/public-html-http.md), the identified
reader recovered zero additional historically blocked pages. The option defaults to off.

### Typed files

Install the optional native file transport (the `browser-http` extra, which adds curl_cffi) by
reinstalling the tool with the extra:

```bash
uv tool install --compile-bytecode --python 3.13 --force 'hearth-reader[browser-http] @ git+https://github.com/yyatsiuk/hearth'
```

In a checkout, run `uv sync --extra browser-http`.
The file tier runs only after a typed URL's ordinary HTTP request encounters a detected bot
challenge. It reuses the existing PDF, Office and text readers and the normal CLI/MCP
daemon. It does not parse HTML, use a personal account, retain cookies, solve a CAPTCHA,
or retry a plain 403. Missing dependencies and unsuccessful optional reads preserve the
original wall and let the remaining eligible tiers continue. A rate limit stops retries.
An unavailable required proxy route remains an error rather than falling back to direct
network access. The attempt fits within the caller's existing deadline.

`--no-browser-http` or `browser_http=false` disables it for a request. Crawl and deep-read
skip it. Batch reads never use it: `batch_scrape` and `hearth batch-scrape` have no option for it, and
an unset option means off in a batch or eval job whatever the config says. Only the eval kit
can turn it on, with `hearth eval capture --public-html` and `hearth eval run --live --public-html`,
for ordinary HTML pages. Fresh requests bypass cached
results. Cached native results retain their tier and are checked against current policy.

The pinned curl_cffi 0.17.0 Chrome 152 fingerprint uses TLS and HTTP/2 through the existing
guarded relay. HTTP destinations use HTTP/1.1. TLS verification stays enabled. The bridge
selects the configured route, pins admitted addresses and strips its own credentials and
dispatch token. Environment `NO_PROXY` cannot bypass it. Each redirect has a new session,
bridge and host admission; origin credentials do not cross origins.

Native callbacks cap decoded content at 5 MiB, or 50 MiB for PDFs, and origin headers at
64 KiB. Redirects and rate limits stop at the headers; HTTP/2 trailers cannot overwrite
them. Non-streaming callbacks avoid curl_cffi's unbounded streaming queue. Cancellation
closes the session and relay. There is no application retry loop around native failures.

Local tests cover verified TLS and HTTP/2, compressed size caps, cancellation, zero-delay
rate limits, redirect routing, credential stripping, proxy bypass, and normal CLI/MCP
reads. These are mechanism tests, not proof that a public site's protection is passed.
Fresh ordinary reads remain the default until public comparisons justify a change.

Licenses checked before adding the extra:
[curl_cffi (MIT)](https://github.com/lexiforest/curl_cffi/blob/main/LICENSE) and
[curl-impersonate (MIT)](https://github.com/lexiforest/curl-impersonate/blob/main/LICENSE).
Proxy-header handling follows libcurl's
[separate header mode](https://curl.se/libcurl/c/CURLOPT_HEADEROPT.html).

A [two-document public pilot](evals/browser-http-2026-11-17.md) found no gain: the one
valid pair returned Cloudflare walls in both transports; the other baseline timed out.
