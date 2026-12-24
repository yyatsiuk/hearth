# hearth on Windows

hearth runs natively on Windows 11: the command line, the MCP server for your agents, the
background daemon and browser reads. WSL is not needed.

> **Status, 2026-12-16: new.** We installed and used hearth on GitHub's Windows Server 2025
> machines: setup, reads with Chrome and Edge, PDFs, Office files, a TED talk's captions, crawls,
> the docs library, Claude Code and Codex, and the test suite. YouTube refuses those machines, so
> its captions are untested there. Nobody has used hearth on a Windows 11 desktop yet, or web
> search with Docker Desktop on Windows. [Check it on your machine](#check-it-on-your-machine)
> takes 20 minutes and covers all three.

## Install

You need Windows 11, [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git.
Google Chrome is best for pages that need a browser; without it hearth uses Microsoft Edge,
which is part of Windows. Run these in PowerShell:

```powershell
winget install --id=astral-sh.uv -e
winget install --id=Git.Git -e
```

Open a new PowerShell window so that it finds both programs, then:

```powershell
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
hearth setup
hearth scrape https://example.org
```

If PowerShell cannot find `hearth`, run `uv tool update-shell` and open a new window.

`hearth setup` finds Claude Code, Claude Desktop, Codex, Cursor and Antigravity and asks before
adding hearth to each. Open a new agent session afterwards. For another agent, it prints the
command to add as a local (stdio) MCP server. JSON needs each backslash doubled:

```json
{
  "mcpServers": {
    "hearth": { "command": "C:\\Users\\you\\.local\\bin\\hearth.exe", "args": ["mcp"] }
  }
}
```

Web search is optional and needs [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/)
with its default WSL 2 backend: SearXNG, the program behind it, does not run on Windows itself. Start it, then run `hearth setup` again.

### Update and uninstall

Windows does not let a running program be replaced. Close the agents that use hearth and stop
the daemon first:

```powershell
hearth daemon stop
uv tool upgrade --compile-bytecode hearth-reader
hearth setup
```

Then open your agents again. One that stayed open during the update says that hearth must be
reconnected.

To uninstall, remove the `hearth` entry from each agent's configuration, then run these. Skip
`docker` if you never set up web search; `docker compose ls` shows the name to use for `PROJECT`.

```powershell
hearth daemon stop
docker compose -p PROJECT down --volumes
uv tool uninstall hearth-reader
Remove-Item -Recurse "$HOME\.hearth"    # settings, cache and the docs library
```

## What works and what does not

| | Windows |
|---|---|
| `scrape`, `batch_scrape`, `map`, `crawl`, `changes`, the docs library | Yes |
| Pages that need a browser | Yes, in headless Chrome or Edge. macOS uses a hidden ordinary window, which some protected sites accept more often |
| PDF, Word, PowerPoint, Excel, CSV, video captions | Yes |
| Scanned PDF pages (text recognition) | No. They come back without text, and the reply says so |
| `search`, and `evidence` without URLs | Yes, with Docker Desktop or a SearXNG server you already run |
| `unlock` (you pass a site's check in a window) | No |
| Connected browser (reads through your own signed-in Chrome) | No |

## How it differs inside

- **Files.** State is in `%USERPROFILE%\.hearth`. Only your Windows account, administrators and
  the system can open it, through the permissions of your user folder. If you move it to another
  drive with `HEARTH_HOME`, use Python 3.12.4 or later, which restricts the new folder the same way.
- **The daemon's address.** Python has no Unix sockets on Windows, so the daemon listens on a
  random port of `127.0.0.1`. Every request needs a random token that is written to
  `.hearth\run\hearthd.endpoint` and changes at each start. Web pages and other accounts on the
  computer cannot read that file. [Security](../SECURITY.md)
- **Closing an agent** does not stop the daemon. It exits after 30 idle minutes, or with
  `hearth daemon stop`. The exception is an agent built on Python's MCP SDK: Windows ends all that
  such an agent started, the daemon included. The next call starts it again in about 4 seconds.

## Troubleshooting

- **`hearth daemon stop` or an update says a file is in use.** An agent still runs
  `hearth mcp`. Close it and try again.
- **Saving a page.** Use `hearth scrape URL -o page.md`. `>` in Windows PowerShell 5 rewrites the
  text in another encoding and damages letters outside English.
- **Addresses with `&`.** Put the URL in quotes.
- **A read needs a browser and none is found.** Install Google Chrome, or point
  `[browser] chrome_app` in `%USERPROFILE%\.hearth\config.toml` at a Chrome executable. Use single
  quotes around a Windows path in that file.
- **Anything else.** Start with `hearth doctor`, then [Troubleshooting](TROUBLESHOOTING.md).

## Check it on your machine

About 20 minutes. Copy the output of each step and [open an issue](https://github.com/yyatsiuk/hearth/issues)
with what failed, or to say that everything worked. Issues are public, and the output can contain
your Windows user name in paths and the pages you read; replace what you want to keep private.

**1. The machine**

```powershell
Get-ComputerInfo OsName, OsVersion, OsArchitecture
uv --version
hearth --version
```

**2. Setup.** Without Docker, `Web search` says `FAIL`; that is expected. No other line should.

```powershell
hearth setup --no-search
hearth doctor --quick
```

**3. Different kinds of pages.** Each should print readable text, and no extra window should
flash on the screen.

```powershell
hearth scrape https://example.org
hearth scrape https://quotes.toscrape.com/js/
hearth scrape https://ja.wikipedia.org/wiki/東京 --query "人口"
hearth scrape https://raft.github.io/raft.pdf --query "randomized election timeouts"
hearth scrape "https://www.youtube.com/watch?v=aircAruvnKk" --query "neuron"
hearth scrape https://example.org -o page.md
Get-Content page.md -Encoding utf8
```

**4. The daemon.** `status` should show the same `pid` twice, then another one after the stop.
The last command should print nothing unless an agent has hearth open.

```powershell
hearth daemon status
hearth daemon status
hearth daemon stop
hearth scrape https://example.com
hearth daemon status
hearth daemon stop
Get-CimInstance Win32_Process | Where-Object CommandLine -match 'hearth' | Where-Object Name -match 'python|chrome|msedge' | Select-Object Name, ProcessId
```

**5. An agent.** Run `hearth setup --register`, accept your agent, and open a new session. Ask:
"Use hearth to read https://example.org and tell me its first sentence." Close the agent, open it
again and ask once more. Say whether both worked and roughly how long the first answer took.

**6. Two at once.** Run a `hearth scrape` in two PowerShell windows at the same moment after
`hearth daemon stop`. Both should answer.

**7. Search, only if you use Docker Desktop.**

```powershell
hearth setup
hearth search "raft consensus algorithm"
```

**8. After sleep or a restart.** Put the computer to sleep for a few minutes, or restart it, and
read one page again.

**If something fails,** add the last log lines. They hold site names and error types, never
page text:

```powershell
hearth doctor --verbose
hearth daemon logs --lines 80
Get-Content "$HOME\.hearth\logs\*.stderr.log" -Tail 40
```
