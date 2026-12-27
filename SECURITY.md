# Security

Report privately through the repository's Security tab: **Report a vulnerability**.
Include the affected version or commit, what an attacker controls, and a reproduction.
Keep vulnerability details out of public issues.

## Supported versions

hearth is alpha. Only the latest release receives security fixes.

## What hearth defends against

hearth fetches untrusted pages on behalf of an agent, so these boundaries matter:

- **Daemon API.** CLI, MCP and the extension's native host reach the daemon over an
  AF_UNIX stream socket (0600) in a user-owned directory (0700). Processes running as
  your OS user can connect. The API has no TCP address.
  Python has no Unix sockets on Windows, so there the daemon listens on a random port of
  `127.0.0.1` and refuses every request without a random 256-bit token. The token is in
  `run\hearthd.endpoint`, readable by your account, administrators and the system, and
  changes at each start. A web page or another account can reach the port but gets HTTP 401.
- **Chrome's sandbox.** hearth always starts Chrome with its sandbox. On Linux, where a system
  can refuse it, the read fails with `browser_sandbox`; only `browser.sandbox = false` in your own
  configuration turns it off, and `hearth doctor` then warns. hearth's Chrome window on Linux is
  on a private Xvfb display that needs a random key from an owner-only folder.
- **Local TCP services.** The egress relay accepts IPv4 connections on an ephemeral
  `127.0.0.1` port and requires generated proxy credentials. The ordinary headless reader
  and standalone executable launches of the hidden reader use a private DevTools
  pipe. Hidden macOS app-bundle launches and all recovery launches use an ephemeral loopback
  DevTools port that other local processes can control while Chrome runs. Recovery also opens a temporary IPv4 loopback port
  that answers every connection with HTTP 404. Loopback is shared by local users.
  SearXNG, while hearth runs it, listens without authentication on an ephemeral `127.0.0.1` port.
  In a container it listens on `0.0.0.0:8080` inside, reachable by peers
  on its Docker network, and the supplied Compose file publishes it without authentication
  on host IPv4 loopback, normally `127.0.0.1:8081`.
- **SearXNG outside a container.** Setup checks its source and every package against fixed
  checksums and builds nothing from source. SearXNG reads the replies of search engines, so a flaw in
  it would act on this machine, where a container would contain it. hearth therefore limits
  the process before SearXNG loads. This is a second line of defence, not a promise. SearXNG gets none of your shell's variables, and everywhere:
  - It can write only in a folder made new for each start. The settings hearth gives it, and what hearth reads back, are in another one.
  - It cannot read files in your home folder, start programs, signal other programs or read their
    environment, or use Unix sockets, behind which Docker, D-Bus and SSH agents listen.
  - It can use the internet and other computers on your network, and listen on local ports.

  On macOS (the system's sandbox) it can read files outside your home folder that your account can
  read, and sees names and sizes inside it. It cannot connect to this computer, a local name server on port 53 excepted, or look up
  system services such as the keychain. On Linux (Landlock and a seccomp filter; x86-64 and arm64) it can
  read only system folders such as `/usr` and `/etc` and its own Python. From kernel 6.7 on, TCP connections go to ports 53,
  80 and 443 only, on this computer too; UDP is not limited, and before 6.7 it can connect to
  any local TCP port, the debugging port of hearth's Chrome window included. It can still change permissions and times of files
  you own. Before kernel 6.2 it can empty, not rewrite, a file it may read and you may write, such as its own
  program files. The filter names single system calls, so rarer ones that no one has listed stay open.
  Before kernel 5.13, with Landlock switched off, or where another sandbox around hearth refuses, SearXNG runs with
  all rights of your account; search works and `hearth doctor` warns.
  To keep it in a container, see [Leave Docker](docs/USAGE.md#leave-docker).
- **Search queries.** `search`, and `evidence` without URLs, send the query text to
  [Keenable](docs/CONFIGURATION.md#engines), and, when its answer does not serve, from the
  local SearXNG to the other enabled engines: by default Yahoo, DuckDuckGo, Yandex and
  Naver. Set `[search] disabled_engines` in `$HEARTH_HOME/config.toml`, and run `hearth setup` if SearXNG is in a container,
  to remove named engines from the managed server across setups and upgrades. Hearth checks
  those exclusions before dispatching queries, including doctor probes and script-specific
  searches. [Engines](docs/CONFIGURATION.md#engines)
- **Private-network access.** By default the public reader checks destinations on
  navigation, redirects and subresource requests. It rejects private, loopback, link-local,
  CGNAT and reserved addresses, including IPv4-mapped forms. The relay connects to an
  admitted address. The public reader can allow private hosts if explicitly configured.
  In [connected-browser mode](docs/CONNECTED_BROWSER.md#deliberate-limits),
  grants and host policy govern the document. Its dependencies use your Chrome profile's
  DNS, VPN and network access, which can include private addresses.
- **Prompt injection.** Page content is returned between delimiters carrying a fresh
  random token and is labelled untrusted. Agents must treat it as data.
- **File writes.** The paths of `save`, `map`, `crawl` and `-o` are confined to the client's working directory,
  temp directories, `$HEARTH_HOME/out` and configured roots, with symlink escapes refused.
- **Local cache.** `$HEARTH_HOME/cache.db` holds page text, URLs, retained PDF, workbook or publisher
  inputs, and search queries and results. By default ordinary pages last 24 hours, files
  and published transcripts 7 days, and searches 15 minutes. Blocks, incomplete readings,
  substitute copies and the site's own 404/410 last up to 10 minutes. Stock lasts up to
  1 minute, weather alerts 30 seconds and forecasts 5 minutes. Other time-sensitive
  publisher records last 1 minute, 5 minutes or 1 hour, depending on the feed.
  Expiry stops reuse immediately. After a write or daemon startup, maintenance usually
  removes expired rows and their inputs within a minute. It yields to writers, zeroes the
  deleted content and truncates the SQLite write-ahead log once open readers release it.
  A stopped or idle daemon can leave expired rows on disk until the next pass.
  The database, its `-wal` and `-shm` files and both maintenance locks are mode 0600; on
  Windows, here and below, the permissions of the folder protect the files instead.
  Run `hearth cache clear` to remove all cached readings, inputs and searches. Credit
  accounting and HTTP-first host records have no time expiry and survive clearing.
- **Secrets.** Provider and proxy credentials are references (`env:`, `keychain:`, the
  Firecrawl CLI file), never stored values, and never reach output, cache or logs. Logs
  hold no page content or URL queries. Hearth diagnostic messages may contain exception
  classes, internal labels, numbers and hosts or origins. Dependency messages keep only
  metadata. Messages have a 128-character limit. Tracebacks keep up to 16 frames and 16
  exception classes. A startup failure records its class here and its detail in daemon stderr.
- **Read journal.** The daemon writes owner-only files at
  `$HEARTH_HOME/logs/reads/reads-YYYY-MM-DD.jsonl`. A page record holds its UTC start,
  duration, requested host, changed final host, tier, status, block kind, cache hit,
  word count, egress route and originating command or MCP tool. A search records its result
  count and status. Each includes the surface and, on macOS and Linux, the Unix socket peer
  and up to three ancestors (process names, IDs and start times). URL paths, fragments,
  questions, search text, command lines and working directories are excluded.
  The daemon keeps today and the preceding 89 UTC dates, pruning at startup and daily.
  Delete the `logs/reads` folder to remove this history. Separate rotated request logs
  can still supply older, site-only history to `hearth reads`.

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
which you can extend, stays excluded, and so do loopback, link-local, private-network,
`.local` and `.internal` addresses unless you name one in `allow_protected`.

`allow_mcp` is a switch on the MCP server, not a credential. The daemon applies it when a
request says `source = "mcp"`, which the packaged MCP server always sends and the command
line never does. It does not stop another process of your own user that talks to the daemon
socket or runs `hearth scrape --browser connected` and so presents itself as the command
line: that process can already do what the command line can. Every client of the socket
runs as you; hearth does not try to tell them apart.

Out of scope: the security of the sites you choose to read, and what a site does with a
session you connect.
