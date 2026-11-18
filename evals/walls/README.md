# Wall experiments

Run from a checkout with Hearth's development environment installed (Python 3.12+).
Cases remain in an external JSONL file; this directory contains no research case data.
The `--hearth` baseline forces fresh reads and disables paid and browser recovery using
per-request flags. This keeps the daemon's configuration identity unchanged. For older
baseline binaries without `--no-browser-recovery`, supply an explicit `--reader` command
with only that version's supported flags.
Each case has `id`, `url`, `host`, `group` (`wall`, `control`, `refusal`), and `source`
(`public` or `private`). Walls carry `quotes` and `protection`; controls carry baseline
`needles`. Keep cases and result directories outside Git, including public page bodies.

```bash
uv run python -m evals.walls.run \
  --cases /path/to/private/cases.jsonl --out-dir /path/to/private/runs/dev-01 \
  --hearth /path/to/baseline/bin/hearth \
  --reader 'candidate=/path/to/candidate/bin/hearth scrape {url} --fresh --no-fallback --browser-recovery --json' \
  --split dev --max-per-host 5 --hosts 3 --gap 3 --timeout 90 --seed 1

uv run python -m evals.walls.score /path/to/private/runs/dev-01/results.candidate.jsonl \
  --cases /path/to/private/cases.jsonl \
  --compare /path/to/private/runs/dev-01/results.hearth.jsonl --split dev
```

`--hearth` always supplies `--fresh --no-fallback --no-browser-recovery --json`. Use known reader
versions for baseline and candidate and a new output directory when either version
changes. An old stored baseline is useful history, but cannot establish a recovery:
walls change with time, traffic, network, and site state. Run a fresh baseline alongside
each candidate. Cached results (`cached=true` or `tier=cache`) are excluded by both the
runner and scorer. Actual tier and diagnostic warnings remain in the result row.

By default only `dev` hosts run. The original split is SHA1(`40:` + host), modulo two;
`--split holdout` is an explicit confirmation on different hosts after tuning. `--split
all` deliberately combines the halves. Selection is seeded and capped at five pages
per host; lowering `--max-per-host` makes a smaller pilot. `--groups wall,control,refusal`,
`--public-only`, and `--challenges-only` narrow the subset. The last option narrows walls
to Cloudflare challenges, DataDome, and PerimeterX, retaining controls/refusals. Repeat
`--exclude-host example.org` to exclude a host and all its subdomains.

The source's stored host labels strip exactly one leading `www.`. Admission accepts
that documented difference from the URL host, but rejects other aliases. Stored labels
still determine splits, sampling and host queues; policy checks use the actual URL.

Every reader is assigned the same sampled pages. Within each host queue, readers run
in seeded order with at least `--gap` seconds after a finished read. An HTTP 429,
a retained Retry-After value, or a `rate_limited` / `http_429` block ends that host's
queue. Remaining reads on the host stay unattempted, including after resume.
`--hosts` limits concurrent host queues. `--attempt-concurrency` separately limits
active reader calls across queues and defaults to 2. A queue waiting through its gap
or host policy pacing leaves reader capacity available for other hosts.
Interleaving reduces ordering/time-of-day noise. Previous requests can still affect later
reads. The current Hearth PolicyGate excludes denied hosts and hosts with `retry_on_block=false` before
execution, then checks admission and policy pacing again before every reader call.
The runner never changes the home directory or machine policy. External readers must
also enforce restrictions on their own redirects, subresources, and egress routes.

Reader commands are split with `shlex`, then exactly one standalone `{url}` argv item
is replaced. No shell is involved; pipes, redirects, and shell variable expansion are
not supported. Commands must emit one JSON object with a string `status`. A successful
answer must explicitly include a string `markdown`. An empty string is scored as empty content.
Bare prose, including MCP errors printed by a process that exits successfully, is
recorded as `no_answer`. Wrappers for other interfaces must check their native result
status and return JSON. The runner retains the numeric `http_status` and any reported
Retry-After value in the private result row.
A valid JSON failure may omit content and exit nonzero (Hearth does this).
Crashes, malformed answers, and missing output become `no_answer`; there are no retries.
Timeouts are explicit. Output is capped at 8 MiB and stderr at a 16 KiB tail. Oversized
stdout invalidates the answer rather than silently truncating scored content.

Timeout, cancellation, and normal completion kill the reader's owned process group,
including helper children. Leader exit is observed independently of inherited pipes,
so a helper keeping stdout open does not discard an already completed answer.
Readers must keep helpers in that group. An already running
external daemon is outside that ownership and retains its own request deadline.

The manifest, attempt journals, and result files are mode `0600`. They record selected
IDs, provenance, reader commands, settings, start time, latency, and completion times.
Version 2 manifests include per-case SHA256 fingerprints of identity and scoring fields
(`id`, `url`, `host`, `group`, `source`, `protection`, `quotes`, and `needles`). Each attempt
and result carries its case fingerprint. Source cases are not copied. Resume and scoring
validate these fingerprints; harmless source row or object-key reordering is accepted.
Do not put credentials in commands or URLs: use the reader's existing
credential configuration. No environment is dumped. Treat reader stderr as private.
Before dispatch, the runner writes and fsyncs an intent to `attempts.<reader>.jsonl`.
Repeating the identical command resumes and skips completed rows, including `no_answer`
and timeouts. An intent without a result becomes `no_answer` with `interrupted_attempt`
and is never dispatched again; its duration is unknown. A resumed host still waits a
full gap before its first genuinely unattempted read. Changed configuration, sample,
or source content requires a new output directory. One runner owns each output directory
at a time. An invalid/partial JSONL line fails closed instead of silently retrying an
uncertain attempt. Version 1 runs cannot resume because they lack durable intents.
Version 2 runs created before the separate attempt limit can resume under its default
cap of 2. Completed rows retain their original measurements.

Scoring preserves the research harness's challenge markers and quote matching: walls
need 150 words, no detected shell, and 60% of a quote's three-word runs. Controls need
70% of the runs in at least two baseline needles. Refusals are correct only when the
reader reports failure; `ok` with empty text is a false page, and a timeout is not a
correct refusal. Both `status=timeout` and Hearth's `status=error` with `kind=timeout`
(or original `block.kind=timeout`) count as timeouts, including imported legacy rows.
Missing/no-answer/cached/policy-excluded rows are not run and are
excluded from paired outcomes. Reports show measured subset denominators, gained/lost
pairs, the exact two-sided sign-test p-value, new shells/false pages, and median/p90
latency by group (including crashed and timed-out attempts). P90 uses nearest rank.

The scorer validates the sibling manifest for both result and comparison files, then
uses selected IDs, or the result/compare ID union for unmanifested legacy imports.
Fingerprinted results require their manifest. To score a version 1 baseline, add
`--allow-unverified-legacy` after confirming the source is unchanged; the scorer warns
that old runs cannot be fingerprint-verified retrospectively. This flag never bypasses
version 2 mismatches. Scoring does not rewrite old manifests/results, and no sampled
run is presented as covering the full dataset.
Quote matching is weak ground truth: it can miss correct pages and does not establish
completeness. Cases from one host are correlated, so page-pair p-values are descriptive,
not evidence of independent site-level wins. Inspect gained/lost pages and controls
before drawing a recovery conclusion.
