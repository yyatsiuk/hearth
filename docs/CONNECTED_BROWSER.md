# Read through a connected browser

`hearth scrape URL --browser connected` reads one HTML page using a Chrome profile's
existing sign-in. The extension opens an inactive tab, lets JavaScript render, captures
the document, closes its tab, and sends the snapshot through Hearth's existing extractor.
The MCP `scrape` tool accepts `browser="connected"` after the operator enables
`[connected_browser] allow_mcp = true` in configuration (default false).

This is an explicit reader, not an automatic fallback. Installations start disconnected;
the person using the browser chooses each exact site origin and clicks Connect. A site
may still present a login or human-verification challenge. Hearth does not click it.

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
it. Connections expire after 15 minutes without a read; polling does not extend them.
After expiry or a daemon/browser restart, start Hearth and click Connect again. Running
the install command again upgrades Hearth-owned files and preserves the extension ID.
Reload the unpacked extension after an upgrade. `hearth browser uninstall` removes the
native host and staged assets; remove the extension in Chrome too.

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
`retry_on_block=false` and `fallback=false` still prohibit their respective public retry
and paid recovery paths; they do not prohibit this separately requested read. Set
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

This does not establish recovery on arbitrary real login-protected sites or bot walls.
The reproducible acceptance test uses a synthetic session, not anyone's personal account.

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
