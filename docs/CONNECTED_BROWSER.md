# Read through a connected browser

`hearth scrape URL --browser connected` reads one HTML page using a Chrome profile's
existing sign-in. The extension opens an inactive tab, lets JavaScript render, captures
the document, closes its tab, and sends the snapshot through Hearth's existing extractor.
The MCP `scrape` tool accepts `browser="connected"` after the operator enables
`[connected_browser] allow_mcp = true` in configuration (default false).

Installations start disconnected. By default, reads through a profile require an explicit request;
the person using the browser chooses each exact site origin and clicks Connect. A site
may still present a login or human-verification challenge. Hearth does not click it.

## What you will see

Hearth adds one background tab to your Chrome window and closes it when the read
finishes. In ten reads of the same local JavaScript article on macOS, Chrome for Testing
159.0.8154.6 held the tab for a median of **600 ms** (594–641 ms). All ten tabs opened
inactive. Chrome reported zero window focus changes, and the fixture app stayed
in the background in all 245 samples. A slow site can keep the tab open longer.

Chrome can show **“Hearth connected reader” started debugging this browser**, with a
Cancel button. We measured two disposable windows against the same local fixture.

- In the Chrome 159 background window, Chrome created the banner within 38 ms of the
  tab opening. Its native UI marked the banner invisible in every sample, the active
  page kept its height, and Chrome removed the banner 4.95–5.03 seconds after tab closure.
- In a Chrome for Testing 148.0.7778.96 window that was already frontmost before the
  read, the banner became visible within 72 ms. It reduced the page height by 56 pixels
  and disappeared 5.10–5.17 seconds after tab closure. The median tab lifetime over ten
  reads was 603 ms. The selected tab, window focus and app activation stayed the same.

The site receives each visit as you. A shop can record it in your account's browsing
history, update recommendations, or mark something as read. Hearth allows one connected
read at a time. The connection lapses after 15 idle minutes. Only an explicit connected
read renews that timer. To stop now, click **Disconnect** in the extension or run
`hearth browser disconnect`. To remove the connection permanently, run
`hearth browser uninstall` and remove the extension from Chrome.

## Automatic fallback for a signed-in application

After installing the extension, add the application origin to your Hearth configuration
and grant that same origin in the extension. For example:

```toml
[connected_browser]
login_fallback_origins = ["https://docs.example.com"]
allow_mcp = true  # needed only for MCP
```

With the profile connected, use ordinary `hearth scrape URL` or MCP `scrape(url=...)`.
The public reader runs first. A freshly rendered HTTP 401 with a sign-in title or
password field, or an HTTP 200 login page with a password field, permits one read of the original
URL with the granted session. An HTTP 200 email-code login also qualifies when it has a
recognized English sign-in title and a visible same-origin POST form containing an email
field and a submit button such as “Request Code”. Hearth opens the requested page using the existing session.
The form stays untouched. By default a caller may open any path on a listed application
using your session. To narrow this, configure a path limit below. Origin entries include
the scheme and non-default port, with no path, wildcard, or trailing slash. The default
list is empty.

Fallback document navigations stay on the original origin, even if you granted another
origin. Rate limits, host policy and `retry_on_block=false` stop automatic reads. The
connected attempt shares the ordinary scrape's deadline. Successful reads carry the
`connected_browser` tier and `connected_login_fallback` warning. If the session is
unavailable or expired the original login result is returned. A rate limit received
during the connected read is returned to the caller. Automatic reads do not renew the
profile's idle timer. An unavailable connection, a failed page read or less than three
seconds remaining adds the `connected_login_fallback_unavailable` warning to the public
result. A configured hourly ceiling has its own warning. HTTP
authentication prompts such as Basic or Negotiate are excluded.

Use `--browser public` or MCP `browser="public"` to force a public-only read. Use
`--browser connected` for an explicitly requested private intranet page when the public
reader cannot reach its address, or when a login uses an external identity provider.
Bulk operations, outline and search use the public reader.

## Limit a connected site to product pages

For a shop that also hosts your orders and account settings, restrict the connected
grant to product paths. Add one entry per exact origin to `config.toml`.

```toml
[[connected_read_limits]]
origin = "https://shop.example.com"
path_prefixes = ["/products"]
automatic_reads_per_hour = 4
```

The entry limits an existing grant. The extension still needs that exact site grant
and a connected profile. Automatic login reads also require a separate entry in
`login_fallback_origins`. A public visitor check continues through the ordinary
recovery ladder. If a connected read itself sees a recognized visitor check, Hearth
returns `blocked` with empty Markdown.

With this entry, both explicit and automatic connected reads may open `/products` and
`/products/123`. Hearth refuses `/products-old`, `/orders` and `/account`. It checks
the requested URL before opening a tab, redirects before sending the next document
request, and the final URL before releasing the capture. A read started on a
path-limited site must stay on that origin. Path-limited URLs accept literal ASCII path
segments (letters, digits, dots, hyphens, underscores and tildes). Routes containing
percent escapes, repeated slashes, query strings or fragments are refused. Omitting
`path_prefixes` allows every path on that origin, including account and orders pages.
The limit covers top-level documents. Product-page JavaScript can still fetch and
display account-specific data as part of that product page.

Each listed origin gets four automatic attempts per rolling hour by default. An attempt
counts even if the page fails. At the ceiling the public login result carries an hourly
limit warning. Zero disables automatic attempts for that origin. Explicit reads remain
subject to the path limit and host pacing and do not consume this allowance. A local
database stores an origin digest and attempt time, so reconnecting or restarting Hearth
preserves the count. An empty limits list is the installation default.

## Setup

1. In the Chrome profile you want to use, open `chrome://version`. Find **Profile Path**;
   the parent of the final profile directory is the Chrome user data directory.
2. Run `hearth browser install --chrome-user-data-dir '/path/to/chrome/user/data'`.
   This stages the extension under Hearth's home, registers its native host, and starts
   this installation's daemon. It does not load an extension or select a browser profile.
3. Open `chrome://extensions`, enable Developer mode, choose **Load unpacked**, and select
   the extension directory printed by the command. Managed installations may prohibit
   unpacked extensions or debugger access; Hearth does not override those settings.
4. Open the Hearth extension popup. Add an origin such as `https://docs.example.com`,
   approve Chrome's site permission, and click **Connect**. Grants include the scheme and
   port; granting one site does not grant its subdomains or another port.
5. Run `hearth scrape 'https://docs.example.com/page' --browser connected`.

Only one profile and one read can be connected to a daemon at a time. Use
`hearth browser status` to inspect the connection, or `hearth browser disconnect` to stop
it. Polling does not extend the connection.
After expiry or a daemon/browser restart, start Hearth and click Connect again. Running
the install command again upgrades Hearth-owned files and preserves the extension ID.
Reload the unpacked extension after an upgrade. `hearth browser uninstall` removes the
native host and staged assets; remove the extension in Chrome too.

In a local test with django-allauth 65.22.1 on Django 5.2.19, a signed-out read
redirected to the stock email-code page. Before this change, both normal CLI and MCP
reads returned the login wall. Afterward, both returned the protected note via the
granted session. The two reads sent zero form submissions or emails. [Stock login form](https://github.com/pennersr/django-allauth/blob/65.22.1/allauth/templates/account/request_login_code.html)

Setup currently supports macOS and Linux. The real-browser integration fixture has been
run on macOS with Chrome for Testing 156; Linux has not been live-verified.

## What the read can do

- Uses the browser's existing session; Hearth neither reads cookies nor copies them to
  its daemon, files, another browser, or an external provider.
- Runs JavaScript, ordinary fetches and page dependencies. It gives the owned tab DOM
  visible/focused semantics so animation frames and intersection-based rendering work,
  while keeping the actual Chrome tab inactive. Chrome displays its debugger banner;
  the person can cancel it.
- Applies exact grants, host deny rules, `connected_browser=false`, pacing and cooldowns
  before each document navigation, including redirects. URL queries and SPA fragments
  are preserved. Egress-pinned hosts are refused because the extension cannot enforce
  Hearth's transport pins on an existing browser.
- Returns ordinary Markdown with wall detection, code, headings, tables and output
  budgets. Captures and extracted documents are not cached. Explicit `save_to`/`-o`
  still writes the requested result to the caller's chosen permitted destination.
- Closes only the tab it created on success, refusal, timeout, disconnect or cancellation.
  A same-browser-session journal cleans up a leftover owned tab after a worker restart.

## Deliberate limits

Grants and Hearth policy govern **documents opened and captured**, not every resource a
page loads. Dependencies execute with normal browser access, including requests to other
origins. Browser DNS, VPN and network settings apply; this path does not use the public
reader's DNS/private-address guard. Grant only sites you want to run in this profile.
`retry_on_block=false` also vetoes automatic login fallback. Explicit connected reads
remain available under a separate host permission. The paid provider uses `fallback=false`. Set
`connected_browser=false` or `deny=true` to prohibit this reader for a host.

The tab's added CSP allows scripts and same-origin behavior but prevents popups, downloads,
form submissions, frames and embedded objects. Service-worker interception of the document
is bypassed so a synthesized response cannot skip this CSP. Offline or service-worker-only
applications, embedded document content, PDFs/downloads, screenshots and `wait_for` are
unsupported in this first version. Very deeply nested DOMs and Unicode hostnames with
ambiguous policy/browser IDNA identity are refused. Inputs, textareas, selections,
editable regions and token metadata are removed before extraction, with an omission
warning. Static text inside forms remains readable. Ordinary article text may still
be sensitive. Links and image URLs may contain access tokens. Editors without
`contenteditable` (including some Monaco/CodeMirror views) are not recognized as drafts.
Reads start settling at DOM readiness, bounded by the caller's budget and an eight-second
cap; a still-loading page carries `connected_browser_incomplete`. Blocked and inline frame
nodes are excluded and marked `connected_browser_frames_omitted`; any actual foreign
frame document refuses the entire capture.

A local Django 5.2.19 admin installation provided a second application check. A fresh
SQLite database contained one test group. Anonymous access to the groups list
redirected to Django's HTTP 200 login form. Using a disposable staff session and the
stock Django admin templates, the ordinary CLI and MCP both returned the named group.
The group text did not appear in Hearth's runtime files. External account coverage
remains unverified.

## Evidence and source reuse

Run `uv run pytest -q -m browser tests/browser/test_connected_read.py`. It uses the actual
CLI, MCP tool, daemon, native host and production extension in a new disposable profile:
the public read reaches a login wall, then the connected read recovers an authenticated
article rendered through animation frames, IntersectionObserver and fetch. Assertions
check an exact passage, code, a table, form-value exclusion, blocked cross-origin redirect,
timeout cleanup, grant removal and extension-worker restart cleanup. Expanded cases
cover strict cookies, an expired session, inputs and editable drafts, static form text,
blocked automatic form submission and popups, omitted frames, unfinished image loads,
and uncached repeat reads. The native protocol rejects stale extensions with an update
message before opening a daemon connection. Unit tests also prove MCP is disabled by
default and that connected reads do not call the public engine or cache.

MCP's opt-in is a client feature switch, not a boundary against a local agent that can
run the CLI. The CLI can read already-granted origins. Even a top-level GET may change
account state (for example logout or mark-as-read). Choose grants accordingly. Every
output `offset` re-reads the live page; use `save_to`/`-o` for a stable long-document copy.
HTTP 429 or any Retry-After, including on a redirect, stops before the next document
request and records the cooldown.

These tests establish the synthetic mechanism. Real applications may depend on blocked
frames or service workers, and JavaScript can still issue requests with side effects
(for example marking a notification read). Branded Chrome setup and Linux installation
have not been exercised end to end. No personal browser was installed or read.

The extension reuses the owned-tab and fixed-identity design from Microsoft's
[Apache-2.0 Playwright extension](https://github.com/microsoft/playwright/blob/1a8c66d5ab4d38a438a5af196fb85bb2f6cebd26/packages/extension/src/ownedTab.ts).
Its native bridge follows Chrome's documented
[native messaging framing](https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging),
also used by the [MIT mcp-chrome project](https://github.com/hangwin/mcp-chrome).
These are architectural/API reuse, not copied vendor modules or new runtime dependencies.
