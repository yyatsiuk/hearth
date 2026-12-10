# Benchmark 3, one-time owner setup

Run `uv run python -m evals.capability.b3_setup` from this checkout. It freezes the
current commit under `~/.hearth-bench/capability/b3/runtime` and writes
`~/.hearth-bench/capability/b3/home/config.toml` with `[fallback.firecrawl] enabled = false`.
The machine policy stays `~/.config/hearth/policy.toml`; the script does not copy it.
The script prints one command and does not run it. Run that printed command yourself.
It sets `HEARTH_HOME` to the bench home, so the native host is registered for that
home and not for `~/.hearth`.

## Chrome profile

In Google Chrome, add a signed-out profile named `capbench`. Use the existing Chrome
user-data directory (`~/Library/Application Support/Google/Chrome`). Do not point
`--chrome-user-data-dir` at a new directory: the printed command passes the parent
of Profile Path from `chrome://version`.

## Hearth extension

After the printed `browser access on` command, Chrome shows the unpacked extension
directory. In the `capbench` profile:

1. Open `chrome://extensions` and turn on Developer mode.
2. Click Load unpacked and select the directory the command printed.
3. Open the Hearth extension and click Connect.

## Playwright extension

In the same `capbench` profile, install the Playwright MCP browser extension that
`@playwright/mcp@0.0.86 --extension` drives. Copy the extension token it shows into
`~/.hearth-bench/capability/b3/playwright-extension-token`, one line, mode `0600`.
Point `CAPBENCH_PLAYWRIGHT_EXTENSION_TOKEN_FILE` at that file. The token is read at
run time and is not an argument and not a log line.
