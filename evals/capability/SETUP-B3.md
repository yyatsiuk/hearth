# Benchmark 3, one-time owner setup

Build `Dockerfile.wigolo` and `Dockerfile.playwright` against the pinned Claude base
image (see `b3_images.py`). Tag the local builds `capbench-claude-wigolo:0.3.6` and
`capbench-claude-playwright:0.0.86`. Setup records their immutable image IDs in
`runtime/pin.json`. For an existing runtime missing these IDs, run
`uv run python -m evals.capability.b3_setup --images-only` before scoring.
To run a subset, pass e.g. `--arms cc_default cc_hearth3` to `b3_runner`.

The Tavily and PageSift arms (2026-12-14) need two more builds, `Dockerfile.tavily` as
`capbench-claude-tavily:0.2.22` and `Dockerfile.pagesift` as
`capbench-claude-pagesift:1.8.1`. Their IDs go in `runtime/pin-rivals.json` (mode 0600),
never in `pin.json`, whose digest keys the saved grades:
`uv run python -m evals.capability.b3_setup --rival-images`. `cc_tavily` also needs
`CAPBENCH_TAVILY_KEY_FILE` set to the owner's key file in the runner's environment. Each
run copies the key into a read-only mode 0600 file for the server and deletes it
afterwards. Until both IDs are in `pin-rivals.json` (and, for Tavily, the variable is set),
the runner skips these arms without journaling them, so the pass stays incomplete instead
of scoring them.

Keep the separate W1 price prompts out of the main results. With runs and final grades
from both passes, check completeness and compare the matched first-pass results.

```bash
uv run python -m evals.capability.b3_manifest --tasks tasks.jsonl --runs runs.jsonl --grades final.jsonl
uv run python -m evals.capability.b3_analyze --tasks tasks.jsonl --runs runs.jsonl --grades final.jsonl
```

Before grading, use `b3_manifest --tasks tasks.jsonl --runs runs.jsonl --require` to
check both passes for exactly one valid run per scheduled task and arm. By default
the manifest also requires final grades. If any outcome is pending, `grade` saves the
grades and blind queue and exits 1. Adjudicate that queue before the final check.
Add `--partial` to the analyzer for a preview or
`--exclude-flagged-crawl4ai` for the recount without flagged Crawl4AI runs. For the full R8
report, add `--draw draw.jsonl` with the matching public R8 draw log; the report keeps the
combined R8 row and gives separate scores for the original and reserve lists.

The manifest rejects runs that share a transcript and checks each grade against the
SHA-256 of the entire runs file. Regenerate grades after changing that file or when
using grades that predate the stamp. Use a fresh grade output path if the inputs changed.

## Resuming a pass

Exit 75 means a vendor is unavailable. Repeat the command once service resumes.
Exit 1 means the pass needs attention, even if another vendor is unavailable.
For an unclassified failure, `invalid-runs.jsonl` gives the private transcript path
under `transcripts/invalid/`. A failed Grok check skips Grok while other arms run.

If an older batch has unclassified or invalid rows in `runs.jsonl`, stop the runner
and set `BATCH` to the directory containing that file. Run

```bash
uv run python -m evals.capability.b3_runner --batch "$BATCH" --requeue-unclassified
```

This moves rejected rows from both passes to `runs.quarantined.jsonl` with a
`quarantine_reason`, atomically replaces `runs.jsonl` with the remaining rows,
prints the count and exits without calling a vendor. Resume each affected pass with
its original command. The runner skips completed rows.

## Runtime setup

Run `uv run python -m evals.capability.b3_setup` from this checkout. It freezes the
current commit under `~/.hearth-bench/capability/b3/runtime` and writes
`~/.hearth-bench/capability/b3/home/config.toml` with `[fallback.firecrawl] enabled = false`.
The machine policy stays `~/.config/hearth/policy.toml`; the script does not copy it.
The script prints one command and does not run it. Run that printed command yourself.
It sets `HEARTH_HOME` to the bench home, so the native host is registered for that
home and not for `~/.hearth`.

## Chrome profiles

In Google Chrome, add two signed-out profiles, `capbench` and `capbench-gold`, in
the existing Chrome user-data directory
(`~/Library/Application Support/Google/Chrome`). Do not point
`--chrome-user-data-dir` at a new directory: the printed command passes the parent
of Profile Path from `chrome://version`.

`capbench` is the arms profile: hearth's connected browser and the Playwright
extension. `capbench-gold` is only for gold capture and the W2 person check, so a
check completed for gold cannot help an arm. On W tasks the two browser arms
alternate who goes first: an even draw position runs hearth first, an odd one runs
the Playwright extension first. Gold capture refuses to read unless the front
window is `capbench-gold`.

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

## Running in parallel

After setup and `uv sync`, put three disjoint sets of **whole rows** in
`b3/tasks-1.jsonl`, `b3/tasks-2.jsonl` and `b3/tasks-3.jsonl`, in draw order.
Keep each task's `url`, including T1. Run from the checkout in Bash or zsh.
The original setup home stays stopped. Its Chrome launcher reaches only the
connected runner's socket while that runner holds the Chrome lock.

```sh
(
  set -e
  umask 077
  b3="$HOME/.hearth-bench/capability/b3"
  export CAPBENCH_CHROME_HOME="$b3/home"
  export CAPBENCH_PLAYWRIGHT_EXTENSION_TOKEN_FILE="$b3/playwright-extension-token"
  hearth="$b3/runtime/source/.venv/bin/hearth"
  for i in 1 2 3; do
    test -s "$b3/tasks-$i.jsonl"
    d="$b3/runner-$i"
    if test -d "$d/home"; then HEARTH_HOME="$d/home" "$hearth" daemon stop; fi
    mkdir -p "$d/snapshot"
    test -f "$d/snapshot/config.toml" || cp "$b3/home/config.toml" "$d/snapshot/config.toml"
  done
  HEARTH_HOME="$b3/home" "$hearth" daemon stop
  pids=()
  for i in 1 2 3; do
    d="$b3/runner-$i"
    .venv/bin/python -m evals.capability.b3_runner --runtime "$b3/runtime" \
      --tasks "$b3/tasks-$i.jsonl" --home "$d/home" --snapshot "$d/snapshot" \
      --batch "$d/batch" --local-state "$HOME/Library/Application Support/Google/Chrome/Local State" \
      >>"$d/runner.log" 2>&1 &
    pids+=("$!")
  done
  result=0
  for pid in "${pids[@]}"; do wait "$pid" || result=$?; done
  exit "$result"
)
```

Each runner restores its disposable home from its config-only snapshot. Keep
`CAPBENCH_CHROME_LOCK` and `CAPBENCH_PACING_DIR` identical across processes
(defaults under `~/.hearth-bench/capability/`). Attempts on one task host wait
21 seconds after the previous attempt ends. Record parallel execution as a
departure from the protocol's single lane. Resume with the same inputs and batches
after all three processes exit.

## Gold capture permissions

Gold capture drives the `capbench-gold` window with AppleScript (see CAPTURE-B3.md).

1. In the `capbench-gold` profile, choose View → Developer → Allow JavaScript from Apple
   Events.
2. Leave that setting off in every other profile, `capbench` and your own included. Chrome
   keeps it per profile, so it is what tells the gold window apart: the capture runs a
   one-word script in each window's active tab, and Chrome refuses it everywhere else.
   Keep one `capbench-gold` window open on about:blank or any web page (not the new-tab
   page, where Chrome runs no script). It does not have to be in front, and the draw never
   brings Chrome forward.
   The draw stops with a `capbench-gold` error if the setting is off in `capbench-gold` or on
   in any other profile. No macOS Accessibility permission is needed.
3. Start Chrome with `--disable-backgrounding-occluded-windows` (see CAPTURE-B3.md), so the
   gold window reads while it is covered or the screen is locked.
