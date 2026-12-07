# Repeat the web capability benchmark

Run the commands from the repository root. The protocol fixes the draw, five arms, statistics and publication rules. The draw guide describes each source frame, rejection, capture and manual observation. [Protocol](PROTOCOL.md) · [Draw and refresh](DRAW.md)

## Rehearse offline

Python 3.12 or 3.13 and uv are sufficient. The fixture generates its own pages, tool events, two model voters and one human decision. Its SVGs and results are labelled as invented.

```sh
uv sync --frozen
BENCH="$HOME/.hearth-bench/capability"
uv run python -m evals.capability.fixture --out "$BENCH/invented"
uv run pytest -q tests/unit/test_capability*.py
./scripts/check.sh
```

An invented rows file and both rendered charts are included in [example](example/rows.json). Regenerate the two SVGs with `uv run python -m evals.capability.chart evals/capability/example/rows.json`.

Inspect `fixture.json`, the draw ledger, gold change, blind queue and the two SVGs under the fixture output. Repeating with a new output directory exercises deterministic sampling and grading again.

## Pin the clients

Use Claude Code 2.1.318 and Codex CLI 0.170.0 under `~/.local/bin`. On macOS the native Claude binary reads a subscription token supplied in memory from the existing login. A subscription token already supplied through `CLAUDE_CODE_OAUTH_TOKEN` also works. When the keychain token has expired or has 15 minutes or less left, the harness runs one short Claude Code prompt on the user’s subscription as upkeep outside all trials. Codex gets a private temporary home containing only its ChatGPT login. The benchmark keeps a refreshed login in the owner-only `~/.capbench-login` directory for subsequent runs. A change to the source login takes precedence. Both clients start outside the source tree. No API key is used.

The Docker build context is the Dockerfile alone. The image contains the pinned Linux Claude binary, Python, pip, curl, git and Node. The run gets a fresh container, a non-root account, an empty working directory, and an anonymous pipe for the subscription login. The environment contains its file descriptor number. The Docker log driver is disabled. The immutable local image ID is recorded with the build revision. Keep this image to repeat the precise environment.

```sh
RUNTIME="$BENCH/runtime"
docker build -t capbench-claude:2.1.318 - < evals/capability/Dockerfile
HEARTH_COMMIT=$(git rev-parse origin/main)
uv run python -m evals.capability.pin "$RUNTIME" "$HEARTH_COMMIT"
uv run python -m evals.capability.runner --runtime "$RUNTIME" \
  --tasks "$BENCH/invented/tasks.jsonl" --batch "$BENCH/preview" --dry-run
```

The dry run prints five argument vectors plus their working directories for one invented task. It starts zero agents. To pin another build, use its full Git commit and a new runtime folder. The dated SearXNG image in that commit’s compose.yaml must be available locally. The installer clones that revision into the runtime and installs its frozen dependencies without an editable link.

For each hearth arm in each pass the runner reserves a fresh home, writes typed settings there and uses the installed binary with `mcp --tools core`. It preserves machine policy, sets the search interval to 21 seconds and starts the dedicated `capbench-searxng` on loopback port 18182. Each pass verifies the SearXNG image digest and mounted settings hash from the pin. It serializes the runs and stops only the batch’s own daemon. The private pass directory contains the configuration, a task hash, pins, runs and transcripts. Use the same arguments and `--resume` to continue a checkpoint. The runner snapshots the stopped Hearth home before an attempt and restores it on invalidation or interruption. The invalid-attempt journal keeps the task, arm, check, cause, reason and time. A pair that fails twice with INVALID is deferred. Its third INVALID across invocations earns a final NO ANSWER. Arm failures earn a tagged NO ANSWER on their first occurrence. Three consecutive failures stop the invocation. The runner saves a measured answer before stopping its Hearth daemon. A shutdown failure leaves `operator-attention.json` in the pass directory. Use `--resume` to retry cleanup and continue with outstanding pairs.

## Pilot after phase-one review

Use a new private pilot directory. Keep the original timestamp on a resumed draw. The default overlap check requires the maintainer’s development panel manifests. A reproducer who lacks them can repeat the frozen public tasks and report that the private overlap screen was unavailable for a new draw.

```sh
PILOT="$BENCH/pilot"
mkdir -p "$PILOT"
test -s "$PILOT/draw-time" || date -u '+%Y-%m-%dT%H:%M:%S+00:00' > "$PILOT/draw-time"
PILOT_TIME=$(cat "$PILOT/draw-time")
PILOT_DATE=${PILOT_TIME%%T*}
capdata() {
  module=$1
  shift
  uv run --with pandas==3.1.2 --with pdfplumber==0.11.10 python -m "evals.capability.$module" "$@"
}
uv run playwright install chromium
capdata sample --seed pilot --as-of "$PILOT_TIME" --runtime "$RUNTIME" \
  --private "$PILOT/capture" --out "$PILOT/tasks"
uv run python -m evals.capability.overlap "$PILOT/tasks/tasks.jsonl"
uv run python -m evals.capability.runner --pilot --runtime "$RUNTIME" \
  --tasks "$PILOT/tasks/tasks.jsonl" --batch "$PILOT/pass1"
capdata grade --tasks "$PILOT/tasks/tasks.jsonl" --runs "$PILOT/pass1/runs.jsonl" \
  --runtime "$RUNTIME" --private "$PILOT/capture" --as-of "$PILOT_DATE" \
  --out "$PILOT/grades.jsonl" --queue "$PILOT/blind.jsonl"
```

Grading and model adjudication each bind saved progress to their prompt templates. After a prompt change, use a new output path for the affected command.

When the owner is away, pass the shuffled queue to the pinned no-tool Claude Opus 5.5 adjudicator. It sees the gold, capture locator and rubric with the arm and prior votes hidden. The report identifies this as a model decision and names the vendor it shares with one grader. When a person is available, use `grade adjudicate --grades ... --queue ... --decisions ... --out ...`. The person decides from `blind.jsonl` alone. `grades.jsonl` is the blind key, opened only to run the merge; the command refuses a queue whose evidence differs from what the graders saw. The human decisions JSONL has one object per blind case with `review_id`, `outcome`, `reason` and, for unreadable pages, `cause_correct`. An empty queue takes an empty decision file.

```sh
uv run python -m evals.capability.grade adjudicate-model --grades "$PILOT/grades.jsonl" \
  --queue "$PILOT/blind.jsonl" --runtime "$RUNTIME" --out "$PILOT/final.jsonl"
uv run python -m evals.capability.pilot "$PILOT/final.jsonl" \
  --no-tool-usage "$RUNTIME/no-tool-usage.jsonl"
```

During the pilot, verify the pinned shell inventory and that its account-tool deny rules refuse a call. The pilot includes both live and cached Codex search on all twelve tasks. The selected mode is cached only when it answers at least two additional tasks correctly. Record measured usage, the projected cost and time, and any predeclared cut. The owner authorized report-after. Pace scored work over multiple nights using the pilot usage measurement and available weekly quota. `--task-limit N` ends an invocation after N complete task blocks. Continue the same pass with `--resume` on the next night. Consult Fable on unresolved design decisions. Pilot answers stay private.

## Freeze and measure

Before freeze, run the no-agent source trial in its own capture directory. Record every outcome, including candidates rejected during qualification.

```sh
TRIAL_TIME_UTC=$(date -u '+%Y-%m-%dT%H:%M:%S+00:00')
capdata trial --as-of "$TRIAL_TIME_UTC" --private "$BENCH/source-trial"
```

1. Choose the future Bitcoin height in the protocol before the block is mined. Pin the reviewed kit and commit it on private main. Select the full commit from the reviewed private main at freeze and enter its tree (`git rev-parse <commit>^{tree}`) as the Hearth source tree in PROTOCOL.md. Tracked files may not name commit IDs. Install it into a new runtime. Record the private push time, clients, image digests, settings hash and kit digest. Record that the timestamp is private.

   ```sh
   HEARTH_COMMIT=$(git rev-parse origin/main)
   RUNTIME="$BENCH/frozen-runtime"
   uv run python -m evals.capability.pin "$RUNTIME" "$HEARTH_COMMIT"
   git archive --format=tar HEAD evals/capability | shasum -a 256
   ```

2. Set `BLOCK_HASH` and `BLOCK_TIME` from that block. Record both alongside the height and the source of the block record. Start the scored draw in a different folder. Hash and commit the task manifest before any scored answer. For the final size cut also pass `--block-a-80` to the sampler.

   ```sh
   SCORE="$BENCH/scored"
   SEED=$(printf '%.16s' "$BLOCK_HASH")
   capdata sample --seed "$SEED" --as-of "$BLOCK_TIME" --runtime "$RUNTIME" \
     --private "$SCORE/capture" --out "$SCORE/tasks"
   uv run python -m evals.capability.overlap "$SCORE/tasks/tasks.jsonl"
   shasum -a 256 "$SCORE/tasks/tasks.jsonl"
   ```

3. Set `MODE` to the selected pilot mode and `CUT` to `none`, `codex-50` or `a-80`. Choose a nightly task allowance from pilot usage and remaining Claude subscription quota. Use three pass numbers on separate days. Run the independent before check within 24 hours of the scored run and the after check within 24 hours of its end. The following shows the first pass. Use the same runtime and frozen tasks for the repeats, with separate batch folders.

   ```sh
   T="$SCORE/tasks/tasks.jsonl"
   D=${BLOCK_TIME%%T*}
   capdata refresh check --tasks "$T" --runtime "$RUNTIME" --private "$SCORE/capture" \
     --as-of "$D" --phase before --out "$SCORE/before.jsonl"
   uv run python -m evals.capability.runner --runtime "$RUNTIME" --tasks "$T" \
     --batch "$SCORE/pass1" --pass 1 --mode "$MODE" --cut "$CUT" --task-limit "$NIGHTLY_TASKS"
   ```

4. After passes 2 and 3, combine their records. Run the second check and reconcile with the actual UTC bounds. A failed independent check can be resolved from a new logged-out observation with `refresh resolve`. Keep the original snapshot and the human’s evidence digest.

   ```sh
   cat "$SCORE/pass1/runs.jsonl" "$SCORE/pass2/runs.jsonl" "$SCORE/pass3/runs.jsonl" > "$SCORE/runs.jsonl"
   capdata refresh check --tasks "$T" --runtime "$RUNTIME" --private "$SCORE/capture" \
     --as-of "$D" --phase after --out "$SCORE/after.jsonl"
   capdata refresh reconcile --tasks "$T" --before "$SCORE/before.jsonl" --after "$SCORE/after.jsonl" \
     --run-start "$RUN_START_UTC" --run-end "$RUN_END_UTC" --out "$SCORE/verified.jsonl" \
     --changes "$SCORE/changes.jsonl"
   capdata grade --tasks "$SCORE/verified.jsonl" --runs "$SCORE/runs.jsonl" --runtime "$RUNTIME" \
     --private "$SCORE/capture" --as-of "$D" --out "$SCORE/grades.jsonl" --queue "$SCORE/blind.jsonl"
   uv run python -m evals.capability.grade adjudicate-model --grades "$SCORE/grades.jsonl" \
     --queue "$SCORE/blind.jsonl" --runtime "$RUNTIME" --out "$SCORE/final.jsonl"
   uv run python -m evals.capability.analyze --tasks "$SCORE/verified.jsonl" \
     --runs "$SCORE/final.jsonl" --grades "$SCORE/final.jsonl" --pin "$RUNTIME/pin.json" --cut "$CUT" \
     --invalid-runs "$SCORE/pass1/invalid-runs.jsonl" --invalid-runs "$SCORE/pass2/invalid-runs.jsonl" \
     --invalid-runs "$SCORE/pass3/invalid-runs.jsonl" --invalid-runs "$RUNTIME/invalid-runs.jsonl" \
     --out "$SCORE/results"
   ```

5. Publish the frozen tasks and verified gold, draw ledger, change log, final grades and public call metadata, rows, both SVGs, predictions and README sentences. The final grades contain the public run fields and hashes for reproduced code answers. They suffice for an independent recount. Each grade records the SHA-256 of the task file it was graded against, and analysis refuses any other `--tasks` file, so publish `verified.jsonl` unchanged. The generated `readme-section.md` supplies the Benchmarks chart, key counts and short method line. Replace only the `## Benchmarks` section. Keep Motivation and Use cases. Publish the pin, sanitized invalid-attempt journals and adjudication sensitivity with the grades. For publication copy the two measured SVGs to `assets/`; the included example SVGs use invented counts. Keep raw private runs, private checkpoints, blind key, captures and transcripts outside Git. A later refresh uses `--phase later` and reports the count still valid.

## What the clients expose

For Claude the runner verifies the init tool, skill, built-in plugin, server and model lists. Restricted mode confines Read to the run folder. Putting the clean config under that folder lets Read open a PDF saved by WebFetch. For Codex the runner uses the first inference request in its private local rollout trace. This provides the actual model, reasoning effort, advertised tools, deferred namespaces and skills. For the deferred hearth server it also checks the stdio MCP inventory on the same build and configuration. The baseline check looks for Hearth in initialization, tool and server names. Web-page text and answers never enter that check. Missing Hearth tools or a disconnected Hearth server earn that arm a tagged NO ANSWER. Other inventory changes invalidate the attempt.

The observed default Codex model was `gpt-6.2-sol`. The startup banner described the effort as `none` and the actual inference request carried `low`. The harness pins the effective request value. With shell and apps disabled, Codex retains its JavaScript orchestration tool. The probe found no JavaScript HTTP client. Codex also advertises local utility tools in its no-web mode. For an author, checker or grader, an accepted Codex response must have the expected inventory, no MCP server, web search disabled and zero tool calls. Claude’s no-tool roles have an empty tool list.

The CLI streams record observable hosts, result characters, timing, status and per-model usage. Binary payload sizes and undisclosed hosted model usage can be unknown. Context and cost tables report their measured denominators. Never use a missing token count as a zero. Claude reports dollar-equivalent usage on the subscription. Codex reports token counts.
