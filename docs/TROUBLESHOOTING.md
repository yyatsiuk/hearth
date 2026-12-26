# Troubleshooting

Start with `hearth doctor`. It checks Chrome, the daemon, search and each agent
registration, and prints a repair step for what fails. `hearth doctor --verbose` tests each
search engine; `hearth doctor --quick` skips the live search queries.

## Install and setup

- **Your shell cannot find `hearth`.** Run `uv tool update-shell`, open a new shell, then
  run `hearth setup`.
- **Chrome is somewhere else.** hearth looks in `/Applications` and `~/Applications`. Set
  `[browser] chrome_app` in `~/.hearth/config.toml` to the absolute path of the `.app` or the
  executable. On Linux it looks for Google Chrome and then the distribution's Chromium, and on
  Windows for Chrome and then Edge, in their usual folders.
- **Web search was not installed.** Setup says what failed: the download from github.com, or the
  packages from PyPI. Run `hearth setup` again; it starts over and keeps an installed version
  until the new one is complete. The reader works without it.
- **"SearXNG runs without a sandbox."** Search works. The system lacks Landlock (Linux before 5.13, or
  switched off), or hearth itself runs inside another sandbox. [What that means](../SECURITY.md)
- **Search runs in Docker, and Docker is stopped.** Start it, then run `hearth setup` again. On
  macOS and Linux you can [leave Docker](USAGE.md#leave-docker).
- **Port 8081 is taken.** This matters only for a container: a fresh setup picks a free port and saves it. For an existing
  container, see [Search configuration](CONFIGURATION.md#search).
- **The agent does not list hearth's tools.** Open a new agent session after registering.
  A host that caches tool definitions needs its tool list refreshed or a reconnect after an
  update.

## Search

- **Search is degraded.** Some engines refuse some networks, and `hearth doctor` shows which.
  General search needs at least two working engines. hearth enables four. Google is not
  among them: it refuses automated searches.
- **A search returns nothing.** Every search reply ends with the health of each engine, so
  an empty result with failing engines means the engines failed, not that nothing exists.

## Pages

- **A page is `blocked`.** Do not retry in a loop. If the result names `hearth unlock`, run
  it and pass the check in the window it opens; the next read uses the pass. A bare 403 can
  also mean the site refused access. After a detected bot check, a recovery retry can run
  within the read's deadline (30 seconds by default, up to 120 with `--timeout`). The
  remaining time must cover startup and cleanup. `--no-browser-recovery`, MCP
  `browser_recovery=false` or `[browser_recovery] enabled = false` turns the retry off.
  A `browser_recovery_failed` warning means the public reader's
  block still stands. [Browser recovery](BROWSER_RECOVERY.md)
- **The header says `Read instead:`.** The page was blocked or gone or its site was down, and hearth read the
  Internet Archive's copy or an open-access copy of the paper. The note gives an archive
  capture's date; archived prices and availability carry that date. When the live page has a
  check a person can pass, the reply also gives its unlock command.
  [Copies of blocked and gone pages](CONFIGURATION.md#copies-of-blocked-and-gone-pages)
- **A Reddit page is `blocked`.** Reddit refuses anonymous clients; add your own app
  credentials under `[adapters.reddit]`. [Settings](CONFIGURATION.md#settings)
- **A scanned PDF says text recognition "did not finish before the time limit".** On
  macOS hearth reads scanned pages with the system's text recognition, which normally takes
  well under a second a page. On macOS 27 the first recognition of a process can stall while the system prepares
  its model: half a minute in our measurements, and once for much longer while many
  processes were asking at the same time. Other projects report the same on macOS 27
  ([sw33tLie/macshot#439](https://github.com/sw33tLie/macshot/issues/439)). After a
  timed-out read hearth warms the recogniser in the background, so retry the read a minute
  later, from the page the reply names, with a longer `--timeout` if needed. `hearth doctor`
  shows whether text recognition answers (the `PDF OCR` line). The reply also gives the path
  of the saved PDF.

## Daemon

- **“hearth was updated while this session was open.”** Reconnect hearth in this agent
  session, or start a new session. The client saw an update while loading its own code,
  or the installed code could not bring up a compatible daemon.

- **Config changes do nothing.** A running daemon rereads `config.toml` when the file
  changes, but settings it uses at startup (for example `[browser]`) and its environment
  variables keep their old values. Run `hearth daemon stop`; the next call starts a fresh
  daemon with the new settings.
  [Settings](CONFIGURATION.md#settings)
- **A hearth Chrome is still running.** `hearth doctor --quick` lists abandoned hearth
  browser processes it can identify, with the command to stop them.
- **Logs.** `hearth daemon logs --lines 50`, or the files in `~/.hearth/logs/`.
  [Daemon and logs](CONFIGURATION.md#daemon-and-logs)

## Linux and Windows

Each has its own page: [hearth on Linux](LINUX.md#troubleshooting) and
[hearth on Windows](WINDOWS.md#troubleshooting).
