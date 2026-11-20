# Browser recovery: 48-host development comparison

Measured 2026-11-17 (local date), using the normal CLI and daemon at commit
`ae5d8380f4605236b8db5abbd1793f353ecc18db`. This is a development-panel comparison,
not a result on the whole corpus or a held-out benchmark. **Five of the 13 wall pages
blocked in both baselines returned quote-matched text through recovery.** This is an
observed benefit on that subset, not proof of completeness or a robust statistical gain.
Recovery stayed **off by default** after this comparison: the declared promotion criterion
required ten gains; the frozen scorer found six against each baseline. No holdout was
consumed after that miss. The [November 20 comparison](browser-recovery-2026-11-20.md)
later met the rule, and recovery became the default.

## Before and after

| Measure | Baseline A | Baseline B | Recovery enabled |
|---|---:|---:|---:|
| Quote-matched walls, A's 20 valid pairs | 6 | — | 12 |
| Quote-matched walls, B's 21 valid pairs | — | 6 | 12 |
| Gains / losses against each baseline | — | — | 6 / 0 |
| Controls passing the scorer, 20 pages | 20 | 19 | 20 |
| Required control passages, 60 markers | 59 | 57 | 60 |
| Correct expected refusals, 6 pages | 3 | 3 | 3 |
| New scorer shell / false-page flags | — | — | 0 / 0 |

The predeclared paired scorer gives p=0.03125 against each baseline. Quote matching is a
screening measure: one matched quote can pass a wall case. All five recovery wins rest
on one reference quote each; the shortest returned summary is 190 words. ACM passes with
only one of two passages and 567 words versus baseline A's 811, and contains a catalog/
abstract rather than the PDF body. A baseline repeat
exposed site variation, so the two comparisons remain separate. Of 22 selected wall
cases, the candidate has 21 valid reads: 12 matched, 7 reported failures, and 2 returned
content without the frozen required quote. The remaining candidate call was invalid.

Two **post-hoc sensitivity checks**, separate from the frozen score, weaken the signal:
excluding the sixth gain that varies between baselines leaves five gains and no losses
(the same sign-test formula gives p=0.0625; this outcome-selected subset is not an
independent hypothesis test). Counting the candidate's daemon-busy call as a failed
read instead of an invalid pair gives six gains and one loss (p=0.125). Neither change
is used to rewrite the scorer or promotion rule; the result is not statistically robust
to these reasonable operational/attribution choices.

## What the content audit established

Five pages returned relevant article or discussion text via the recovery tier after
**both** ordinary reads failed: a Rust command guide (claudepluginhub.com), a Python
forum thread (python-forum.io), Korean Linux kernel notes (iamroot.org), a Python
bytes/Unicode explanation (wikidocs.net), and a RankNet paper summary
(shortscience.org). Code and discussion passages were inspected, not just HTTP status.

The sixth scored gain differs between comparisons. Howtosop succeeded in baseline B
and the candidate's ordinary archived-copy route; Chegg succeeded in baseline A and the candidate's
ordinary browser. Neither is evidence of an additional recovery-tier win. Chegg's
returned content is a question and answer preview with a sign-up link, not a full
paywalled answer.

Two additional recovery results contain actual technical text but **remain failures
under the declared scorer**: npm's TypeScript page has changed version/time wording,
and an Impressive Magazine Kubernetes article no longer contains the exact reference
quote. The npm result includes extensive version/dependent lists. Wikidocs includes
advertising-link noise. These results do not establish clean or complete extraction.

All 60 control markers survived in the candidate. Recovery did not run on any control
or refusal: this checks ordinary-read behavior when the flag is enabled, not the quality
of recovery output. The three correct refusals were all `not_found`. Several pages changed word
counts between runs; those differences alone are not extraction regressions. Three
expected refusals returned content in every arm: a visible Scribd slide transcript,
a Shopify integration article and a Baseten article. These are existing label/content
mismatches, not new recovery wins; no gold label was changed after viewing results.
No newly returned bot-challenge page was found in the gains or controls inspected.
That limited inspection cannot establish that recovery never returns a challenge shell.
The [audit notes and body hashes](browser-recovery-2026-11-17-audit.json) record the
content judgments without committing captured pages or tokenized links.

## Protocol and missing observations

The frozen panel contains 48 pages on 48 distinct public development hosts:
22 walls, 20 controls, 6 refusals. Selection seed: 20261117. The source corpus has
881 cases, of which 390 were marked public; this panel is not a random sample of the
whole web. Libhunt was excluded before dispatch because an existing clearance pass
would confound the comparison. No retained pass matched the final panel.

Three arms used the identical frozen executable, fresh requests and paid fallback
disabled. Both baselines specified `--no-browser-recovery`; the candidate specified
`--browser-recovery`. Open-copy/archive settings were identical. Recovery profiles
were disposable. Persistence, curl transport and driver/attachment changes were not
part of this experiment. Machine policy remained active; no signed-in browser was used.

Seeded arm order, one page per host, at most two active CLI calls, one per host, and
900 seconds between completed calls on a host limited interference. The product used
its ordinary default timeout with the recovery extension; a 130-second process cap
contained its 120-second ceiling. An observed 429 or Retry-After ended that host's queue.

143 calls completed: baseline A 47, baseline B 48, candidate 48. The first candidate
call (wall-010) returned daemon-busy, retained as invalid with no retry; **both baselines
read that page**, so the exclusion can hide a loss, not an additional gain. The scorer
counts baseline timeouts as failures but this no-answer candidate as invalid; the
sensitivity check above exposes that asymmetry. Reddit
(wall-261) returned Retry-After: 0 in the candidate; baseline A was therefore not run.
Baseline B had already timed out. These exclusions explain the paired denominators.

Median wall-call latency was 18.014 s / 17.877 s / 19.913 s for A / B / candidate;
p90 was 22.218 s / 23.536 s / 36.116 s. Control medians were 5.455 s / 4.843 s /
5.990 s. Candidate median includes the 1.768-second daemon-busy result; excluding it
gives 24.400 s. Candidate p90 is 53–63% above the two baselines. Maximum wall-call time
is 60.814 s versus 30.442 s and 30.756 s in the baselines.

Tier/warning records show recovery was attempted on 11 calls: seven returned recovery
content and four carry `browser_recovery_failed`. Those 11 end-to-end calls have median
29.232 s and maximum 60.814 s. These include the preceding ordinary read; the harness
does not isolate recovery-only duration. These are descriptive live timings, not a
controlled speed benchmark. Plain refusals and the rate-limited Reddit call did not retry.

## Reproduction and provenance

The protocol was written before dispatch. The reusable harness is `evals/walls/`;
see its README for run/score commands. Local run artifacts are in
`out/shipping/broader-dev/`: protocol, source manifest, selected panel, durable attempt
journal, per-arm results, bodies, scorer output, `quality-audit.json` and `manual-audit.json`. Captured
third-party bodies and access-bearing URLs are intentionally not committed.

- Source corpus SHA-256: `62f74eee91ee61ed77399698e2bad77b429ab90bfc57fe5ed4eef3f3574d8390`
- Panel SHA-256: `324f705db41dc51d5e52c541a9a81433c9308d659d589be2700d546f04587fb2`
- Frozen wheel SHA-256: `84eb646ea1bb649f7a92797763011103d8d961779bd275c937c21a4d8583dcb0`
- Run manifest SHA-256: `13954c5bbeb00715f39a93d3d8cff7083224a7775a48d3174778e10ad4650156`

The acceptance rule remains at least ten development gains, paired p<.05, no returned
walls and no unexplained control loss, followed by untouched held-out-host confirmation.
The run missed the gain count, and its statistical signal does not survive the
sensitivity checks above. The five inspected wins support optional availability;
default-on promotion is not established.
