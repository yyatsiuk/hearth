# Security

Please report vulnerabilities privately with GitHub's **Report a vulnerability** button on
this repository's Security tab, not in a public issue. Include the version or commit, what
an attacker controls, and a reproduction.

## What hearth defends against

hearth fetches untrusted pages on behalf of an agent, so these boundaries matter:

- **Local access.** The daemon listens only on a Unix socket with mode 0600 inside a 0700
  directory. There is no TCP listener, so other machines and web pages cannot reach it.
  SearXNG binds to `127.0.0.1` only.
- **Server-side request forgery.** Every URL, redirect, subresource and DNS answer is
  checked against a private-network guard (private, loopback, link-local, CGNAT, reserved
  and IPv4-mapped addresses), and connections are pinned to the admitted addresses.
- **Prompt injection.** Page content is returned between delimiters carrying a fresh
  random token and is labelled untrusted. Agents must treat it as data.
- **File writes.** `save_to` and `out_dir` are confined to the client's working directory,
  temp directories, `$HEARTH_HOME/out` and configured roots, with symlink escapes refused.
- **Secrets.** Provider and proxy credentials are references (`env:`, `keychain:`, the
  Firecrawl CLI file), never stored values, and never reach output, cache or logs. Logs
  hold no page content or URL query strings.

hearth never signs in to a site on its own: the public reader reports a page behind a login
as `login_wall`. Two features use a person's own session, and only when that person sets
them up. `hearth unlock` opens an ordinary Chrome window where you pass a site's check
yourself; hearth keeps the cookies the site sets as a pass in `$HEARTH_HOME/passes.json`
(mode 0600) and never shows them. The [connected browser](docs/CONNECTED_BROWSER.md) reads
through your own signed-in Chrome profile after you install its extension. By default it
reads only the exact sites you grant, and MCP use needs a separate opt-in
(`[connected_browser] allow_mcp = true`). If you turn on any-site mode
(`hearth browser access on`), any local agent that can call hearth can read any
unprotected site as you, including over MCP unless `allow_mcp = false`; a built-in list
of financial, mail, messaging, account, cloud, password, patient and government hosts,
which you can extend, stays excluded.

Out of scope: the security of the sites you choose to read, and what a site does with a
session you connect.
