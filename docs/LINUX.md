# hearth on Linux

hearth runs on Linux with everything it does on a Mac: reads in a Chrome window that nobody
sees, scanned PDFs, web search, the window for passing a site's check, and reads through your
own signed-in Chrome.

> **Status, 2026-12-16: new.** We followed this guide on GitHub's machines with Ubuntu 22.04,
> 24.04 (also on ARM) and 26.04, and in containers with Debian 12 and 13, Fedora 43 and Arch.
> Nobody has used hearth on a real Linux desktop yet; a stand-in took its place in the tests.
> WSL is untested. [Check it on your machine](#check-it-on-your-machine) takes 15 minutes.

## Install

**1. The programs hearth uses.** Only Git and a browser are required.

Ubuntu, and distributions built on it:

```bash
sudo apt update
sudo apt install git curl libatomic1 xvfb tesseract-ocr
curl -Lo chrome.deb "https://dl.google.com/linux/direct/google-chrome-stable_current_$(dpkg --print-architecture).deb"
sudo apt install ./chrome.deb
```

Debian 12 or 13:

```bash
sudo apt update
sudo apt install git curl libatomic1 chromium xvfb tesseract-ocr
```

Fedora:

```bash
sudo dnf install git curl libatomic chromium xorg-x11-server-Xvfb tesseract
```

Arch:

```bash
sudo pacman -S --needed git curl chromium xorg-server-xvfb tesseract tesseract-data-eng
```

| Program | What hearth does without it |
|---|---|
| Google Chrome or Chromium | Cannot read pages that need a browser |
| Xvfb, a screen in memory | Reads in headless Chrome, which protected sites refuse more often. `unlock` is not available |
| Tesseract | Returns scanned PDF pages without text. Other languages are packages of their own, such as `tesseract-ocr-deu`. hearth uses every installed one, and each makes a page slower, so install only those you read |
| libatomic | Cannot start a browser. Desktops usually have it |

On Ubuntu, take Google Chrome as shown. Its own `chromium-browser` is a snap, which cannot use
hearth's hidden folder, and Ubuntu refuses the sandbox to a browser that Playwright downloads.
If both are installed, hearth uses Google Chrome. `[browser] chrome_app` in
`~/.hearth/config.toml` names another one.

**2. hearth itself.**

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv, if you do not have it
uv tool install --compile-bytecode --python 3.13 git+https://github.com/yyatsiuk/hearth
hearth setup
hearth scrape https://example.org
```

If your shell cannot find `uv` or `hearth`, open a new terminal.

`hearth setup` finds Claude Code, Claude Desktop, Codex, Cursor and Antigravity and asks before
adding hearth to each. Open a new agent session afterwards. For another agent, it prints the
command to add as a local (stdio) MCP server.

Setup also installs web search, which needs no Docker. It uses `uv`, or Python's own `venv` and
`pip` where `uv` is missing. [How it runs](CONFIGURATION.md#search)
From kernel 5.13 on, hearth confines it with Landlock ([limits](../SECURITY.md)); without that it
still works, and `hearth doctor` says that it runs without a sandbox.

[Update and uninstall](USAGE.md#install-and-update)

## What works

| | Linux |
|---|---|
| `scrape`, `batch_scrape`, `map`, `crawl`, `changes`, the docs library | Yes |
| Pages that need a browser | Yes, in a Chrome window on a private screen (Xvfb) that nobody sees |
| PDF, Word, PowerPoint, Excel, CSV, video captions | Yes |
| Scanned PDF pages (text recognition) | Yes, with Tesseract |
| `search`, and `evidence` without URLs | Yes; setup installs it |
| `unlock` (you pass a site's check in a window) | Yes, on a desktop and with Xvfb |
| Connected browser (reads through your own signed-in Chrome) | Yes: [setup](CONNECTED_BROWSER.md#setup) |

## A server without a desktop

Everything but `unlock` and the connected browser works over SSH and on a server. Xvfb needs no
desktop and no graphics card.

## Containers and root

Chrome shields the computer from web pages with a sandbox. Two common setups refuse it, and
hearth then reports `browser_sandbox`: Docker's default limits, and any run as root. Run hearth
as an ordinary user, and choose one:

- **Keep the sandbox.** Start the container with a seccomp profile that lets Chrome build it,
  such as [the one Playwright publishes](https://playwright.dev/python/docs/docker):
  `docker run --security-opt seccomp=seccomp_profile.json …`
- **Turn it off**, if the container holds nothing you would not show a hostile web page. A page
  that breaks out of Chrome then reaches all that this user can. `hearth doctor` keeps a warning
  about it.

  ```toml
  # ~/.hearth/config.toml, or HEARTH_BROWSER__SANDBOX=false
  [browser]
  sandbox = false
  ```

Never turn it off on your own computer. Start the container with `--init` as well, which clears
away Chrome's finished processes.

For a SearXNG in another container on the same private network, set
`HEARTH_SEARCH__SEARXNG_URL=http://searxng:8080` to its address.

## How it differs inside

- **The private screen.** Each Chrome that hearth starts gets its own Xvfb, behind a random key
  in a folder only you can open. It never appears on your desktop, under X11 or Wayland, and ends
  with Chrome.
- **`unlock`** opens an ordinary Chrome window on your desktop and posts a notification through
  `notify-send` (package `libnotify-bin` on Ubuntu and Debian). It finds your desktop even if an
  agent started hearth without telling it which one.
- **Passwords.** hearth's Chrome never asks for your keyring. It has its own empty profile.

## Troubleshooting

Start with `hearth doctor`. Its `Chrome` line names the browser, says whether it has a window,
and names the package to install if something is missing.

- **`browser_sandbox` on Ubuntu.** hearth found only a browser that Ubuntu refuses the sandbox.
  Install Google Chrome as above.
- **`browser_sandbox` elsewhere.** [Containers and root](#containers-and-root)
- **`browser_driver`.** Install libatomic, as above.
- **`hearth unlock` says there is no display.** Run it in a terminal on your desktop, not over
  SSH.
- **A scanned PDF has gaps or wrong letters.** Install the Tesseract package of its language.
- **Anything else.** [Troubleshooting](TROUBLESHOOTING.md)

## Check it on your machine

About 15 minutes. Copy the output of each step and [open an issue](https://github.com/yyatsiuk/hearth/issues)
with what failed, or to say that everything worked. Issues are public, and the output can contain
your user name in paths and the pages you read; replace what you want to keep private.

**1. The machine**

```bash
. /etc/os-release; echo "$PRETTY_NAME $(uname -m) $XDG_CURRENT_DESKTOP $XDG_SESSION_TYPE"
uv --version; hearth --version
```

**2. Setup.** The browser line should end with "runs in a window nobody sees".

```bash
hearth setup --no-search
hearth doctor --verbose
```

**3. Different kinds of pages.** Each should print readable text, and no window should appear.

```bash
hearth scrape https://example.org
hearth scrape https://quotes.toscrape.com/js/
hearth scrape https://raft.github.io/raft.pdf --query "randomized election timeouts"
hearth scrape "https://www.youtube.com/watch?v=aircAruvnKk" --query "neuron"
```

**4. A page with a check.** The next time a read says `blocked` and names a `hearth unlock`
command, run it. An ordinary Chrome window should open on your desktop. Pass the check there.
Say whether the window opened, closed by itself, and whether hearth then read the page.

**5. An agent.** Run `hearth setup --register`, accept your agent, and open a new session. Ask:
"Use hearth to read https://example.org and tell me its first sentence." Close the agent, open it
again and ask once more.

**6. Nothing left behind.** The last command should print nothing unless an agent has hearth open.

```bash
hearth daemon stop
pgrep -af "hearth|Xvfb"
```

**If something fails,** add the last log lines. They hold site names and error types, never page
text:

```bash
hearth daemon logs --lines 80
```
