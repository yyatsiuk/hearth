# Recovery browser drivers and delayed inspection

Keep stock Playwright and the current inspection timing. On the two development hosts
with complete three-arm comparisons, stock immediate inspection and Patchright each
recovered **0/2** pages; stock inspection delayed five seconds recovered **1/2**.
Across all delayed calls, including the login-wall result, it recovered **1/3**.
That single delayed read returned
the expected article, but has not been repeated. It does not establish a reliable
benefit or justify another production setting. No driver dependency, selector or
delay was added to the product.

## What was compared

The declared protocol first required the existing 20 recovery-guard browser tests to
pass unchanged. Both stock Playwright 1.65.2 and isolated Patchright 1.64.4 passed.
These checks cover page scripts, worker/WebSocket admission, redirects, rate limits,
cancellation, stale captures and pacing. The versions differ: this is not a comparison
against the same upstream Playwright release.

Only the late recovery inspection driver and its exception class were substituted.
The independent raw CDP network guard was attached before navigation in **every** arm.
The five-second arm delayed Playwright inspection, not all CDP attachment. These were
calls to the recovery reader, not whole CLI calls through the ordinary reader and
fallback ladder. Production keeps the normal CLI/MCP integration described in
[browser recovery](../BROWSER_RECOVERY.md).

This differs from the earlier ordinary-browser Patchright experiment, which failed
when WebSocket routing broke a page script before its Worker constructor. The current
recovery guard avoids that integration path and passed its local parity checks; that
does not establish better public-site access.

The public panel selected three still-blocked development hosts from the completed
[48-host comparison](browser-recovery-2026-11-17.md). Arm order was seeded with
20261117. Reads used fresh profiles, one active call, a 40-second attempt budget,
a 60-second outer bound and at least 900 seconds between completed calls on one host.
Any 429 or Retry-After would stop the host queue. There were no paid requests, open
copies, personal profiles, retained cookies or held-out cases.

## Observed results

Seven of nine planned calls ran from 02:21 to 02:53 UTC on November 18 (November 17
locally). GitLab's first read reached a login wall; its remaining arms were stopped
by a runtime public-only scope decision, separate from the protocol's predeclared
rate-limit stop. Its completed wall case remains a reported failure, not a member of
the benchmark's refusal group. Two hosts have a complete three-arm comparison.
Challenge names in the table are the reader's classifications; raw challenge response
bodies are not part of the tracked audit.

| Page | Stock immediate | Stock delayed five seconds | Patchright immediate |
|---|---|---|---|
| SVRforum SQLite/WAL article, wall-504 | Cloudflare challenge, HTTP 200, 3.523 s | Expected article, HTTP 200, 15.580 s | Cloudflare challenge, HTTP 200, 4.030 s |
| Stack Overflow CDN page, wall-488 | Cloudflare challenge, HTTP 403, 21.967 s | Cloudflare challenge, HTTP 403, 25.869 s | Cloudflare challenge, HTTP 403, 22.445 s |
| GitLab case, wall-117 | Not run | Login wall, HTTP 200, 11.368 s | Not run |

Challenge and login results returned no Markdown. HTTP 200 alone was not counted as
success. Timing describes individual recovery calls; it is not a speed benchmark or
comparable to total CLI latency in the larger study. One read per arm and different
dispatch times cannot separate a setting's effect from changing site conditions.
The successful delayed read was the first call to SVRforum in this run. Stock immediate
ran last on both complete hosts, after two earlier calls; it was also last in all three
planned orders. The delayed gain is therefore confounded with first contact in this
run. The successful read reported main-document statuses `[302, 200, 302, 200]`,
whereas both immediate SVRforum reads reported `[302, 200]`. Those are observations,
not evidence of why one setting succeeded.

## Scoring correction and content quality

The pilot recorded an exact-substring `quote_hits` counter, which was zero for every
call. That differs from the unchanged benchmark scorer in `evals/walls/score.py`.
Applying that scorer to the saved documents classifies the delayed SVRforum read as
`recovered`; both other arms remain reported failures. The original counters were
retained and the gold quote was not edited. [The scoring audit](recovery-drivers-2026-11-17-audit.json)
records both results. This corrects the preliminary statement that the read failed
the frozen benchmark criterion.

The scorer lowercases and retains only ASCII letters and digits before matching
three-word runs. This Korean reference becomes seven tokens and five three-token
runs, all five present in the returned Markdown. That is weak evidence for full
Korean-text fidelity. The exact substring is absent; matching the retained ASCII runs
does not require the Korean wording, punctuation or formatting to match. The precise
textual differences responsible for the exact-match failure were not fully identified.
The returned Markdown contains none of the scorer's shell markers. Manual inspection
also identified the expected SQLite/WAL/TLA+
article and technical paragraphs, but substantial advertising links remained.
Hearth reported 2,121 words; the Markdown has 961 whitespace-delimited tokens. Neither
count establishes completeness, and neither is used as a quality improvement claim.

The conclusion is narrow: one delayed inspection obtained useful article content;
Patchright showed no observed gain in this two-host panel. Local guard parity passed,
but repeated live gains are absent. The conditional custom-driver work and default
promotion remain unjustified by these results.

## Reproducibility

The tracked audit contains the seven sanitized result rows, returned-Markdown hashes,
reader and scorer hashes, panel/protocol hashes and planned arm order. Six returned
Markdown hashes identify empty strings; those rows retain the reader's classification,
not evidence from the raw challenge/login response. Third-party page copies
remain outside git. Local artifacts are `out/shipping/driver-PROTOCOL.md`,
`out/shipping/driver_live.py`, `out/shipping/patchright-recovery-local.log` and
`out/shipping/driver-live/` (manifest, durable intents, results, saved documents,
scoring audit and the login-related stop record). The run was paused during an idle
gap and resumed from completed records without duplicate requests; the per-host gap
was preserved.
