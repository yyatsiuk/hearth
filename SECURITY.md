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

Out of scope: pages behind a login (hearth has no login support and reports such pages as
`login_wall`), and the security of the sites you choose to read.
