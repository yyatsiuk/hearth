# Browser recovery on 290 public pages

The owner compared three reads per selected page on 109 development hosts and 113
held-out hosts at commit `00c6dec1f42a48b044c4af1d98fd599adceead33`. The frozen scorer
passed on both halves. The owner's content audit credits 23 gains to the recovery
browser across 11 hosts. All 23 pages carry the same protection label,
`cloudflare_challenge`. One held-out read returned a page index as successful content. The shipped browser recovery setting on this branch is off.

## Method and decision rule

The owner selected from 390 public cases, retained all three groups and capped each
host at five pages. Each arm used the same build, fresh reads, separate fresh homes,
disposable recovery profiles and no paid fallback. Both baselines used the ordinary
reader. Only the candidate enabled browser recovery. Baseline A also explicitly
selected the public browser. The owner interleaved the arms with seed 20261117, three
host queues, at most two active calls, three seconds between completed calls on a
host and a 130-second outer limit. A rate limit closed that host's queue.

The rule frozen before measurement was “at least ten development gains, paired p < .05,
no returned walls and no unexplained control loss, followed by untouched held-out-host
confirmation.” The owner opened the holdout after recording the development decision.
The subsequent reader fixes have only been tested on stored results and local fixtures.

A scored wall success requires an OK result, at least 150 whitespace-delimited words,
a passing shell screen and at least 60% of the three-word runs of a frozen quote.
Each comparison uses the two-sided exact sign test on gains and losses. Cases from
one host are correlated. The comparisons share a candidate and must be read separately.

## Paired results

| Split and baseline | Valid walls | Recovered, baseline → candidate | Gained / lost | Exact p | Controls kept (pairs) | Correct refusals (pairs) | New shells / false pages |
|---|---:|---:|---:|---:|---|---|---:|
| Development A | 47 | 16 → 30 | 14 / 0 | .000122070 | 53 → 54 (54) | 26 → 24 (38) | 0 / 2 |
| Development B | 47 | 17 → 30 | 13 / 0 | .000244141 | 54 → 54 (54) | 25 → 24 (38) | 0 / 2 |
| Holdout A | 37 | 4 → 14 | 11 / 1 | .00634766 | 67 → 67 (69) | 25 → 23 (40) | 0 / 2 |
| Holdout B | 37 | 4 → 14 | 11 / 1 | .00634766 | 67 → 67 (69) | 25 → 23 (40) | 0 / 2 |

Replaying `evals.walls.score` on the original files reproduced every headline count and
p-value to the published precision. No control lost a passing score. Recovery appeared
on zero control or refusal rows. Each new false page was an ordinary archived copy of
a gone URL. The union was refusal-042, -118 and -121 on development and refusal-034,
-038 and -096 on holdout. The ordinary reader returned the seven-token robot prompt
on wall-461 in all three arms. It was an existing shell.

Development selected 144 pages. A and B each returned 139 rows and the candidate
returned 140. Wall-261, -311, -323 and -341 have no row in any arm. Wall-117 recorded
a rate limit on the candidate and no baseline read. The 146 held-out pages have all
438 rows. Across both halves there were 856 result rows. No returned row was invalid
for daemon-busy, so treating those calls as failures leaves the scores unchanged.

## What the returned bodies establish

Development produced 14 distinct scored gains against either baseline. Twelve were
recovery-tier reads of substantive material on claudepluginhub.com (2), iamroot.org
(1), libhunt.com (4), python-forum.io (1), shortscience.org (1) and wikidocs.net (3).
Both baselines failed the score on those 12. Chegg returned an ordinary answer preview
after both baseline reads failed. OpenReview returned an archived copy that B also
found. Howtosop returned recovery-tier text, but both ordinary reads passed there.

All 11 held-out gains were audited recovery-tier results on skillsmp.com (5),
packtpub.com (3), chapterpal.com (1), coddykit.com (1) and studyres.com (1).
Both baselines reported failure on ten. On wall-480 both returned text without the
required quote. The evidence concerns these pages and checks. A matched passage alone
does not establish that an entire page was captured.

Both baselines returned a 36,232-word archived PDF on wall-105 in 20.679 and 20.221 s.
The candidate returned the integers 1 through 65, one per paragraph. Its daemon logged
65 words, OK, browser_recovery, 23.184 s at 05:32:31.833 UTC. Each numeral counted
toward the ordinary 50-unit thin-content threshold. Neither the thin-content test nor
the status test required any letters. The stored logs contain no intermediate page or
cause for the index. The new rule keeps the original blocked result available to the
copy routes. Only a new read could establish whether a copy would then be found.

The revised tier requires OK, no thin-content warning, and at least 50 alphabetic text
units after removing HTTP URLs and replacing nonletters with spaces. Han, Kana and
Hangul retain the reader's existing character counting. The same check covers results
from earlier caches and the decision to keep a recovery profile.

All three no-quote readings meet this text floor. npm returned the TypeScript package,
including extensive version history. Impressive Magazine returned an article about a
Kubernetes pod stuck terminating. TheTeams returned Dropbox navigation and repeated
sponsored recruiting listings. The text floor allows a reader to see that listing.
It supplies no evidence that the requested news passages were recovered. All three
remain scored failures.

## Cost and attribution

These are wall cases where all three arms reported a failure, including errors. For
each page the baseline reference is the mean of A and B. The p90 is the nearest rank.

| Split | Pages | Baseline median / p90 | Candidate median / p90 |
|---|---:|---:|---:|
| Development | 14 | 3.360 / 18.239 s | 5.548 / 39.300 s |
| Holdout | 18 | 3.120 / 19.156 s | 5.327 / 35.316 s |

The development record's median added 2.9 s is reproducible against the faster
baseline on each page (2.874 s). Against the per-page mean used for the table, the
median paired addition was 1.897 s. The held-out median paired addition against the
mean was 2.347 s.

The original logs provide one scrape duration per request. For example, wall-488 cost
39.300 s end to end, of which 38.920 s was inside the daemon. Its independent ordinary
baselines took 17.464 and 17.277 s. The remaining difference cannot be assigned to
queueing, browser startup, navigation, settling, cleanup or copy lookup from these
records. There is no configured pre-inspection delay in the production call.

On wall-517 the candidate took 57.922 s end to end and 57.564 s inside the daemon. Its
two baselines returned a challenge in 17.676 and 17.356 s. At 04:48:22.984 UTC the
candidate logged a router warning with no details, then an egress error. A required
route can fail at selection, while a relay connects or forwards, or when its policy
changes. A direct route also uses the recovery browser's guarded relay. The records
cannot determine which operation failed, whether the original page had blocked the
candidate, or how it spent the time. The new diagnostics include the failed stage,
route, elapsed time and, where available, original block and relay cause class. A
route failure still ends the read.

The revised reader skips a second browser for explicit human-verification prompts
and Akamai reference refusals. Bare 403s already skipped it. With no explicit request
timeout, the retry also stops when it still observes a stable interstitial at HTTP 403
after 31 active seconds across the read. The longest of the 23 wins took 28.674 s end
to end. The longest accepted marked reading took 30.532 s. Neither threshold comparison
requires an estimate of when an individual page settled. Future checks can take longer.

On a persistent local 403 fixture, the pre-change 32.042 s comprised 16.079 s inside
the ordinary ladder, 0.001 s between ladder and retry, 0.480 s of setup, 0.283 s from
inspection start through attachment/admission, 15.065 s settling, 0.036 s from settle
return to inspection return, and 0.094 s from inspection return through teardown and
return. The revised fixture run took 31.202 s. A human prompt fell from two fixture
requests to one (4.614 → 1.294 s), as did a reference refusal (2.988 → 1.049 s).
A bare 403 took one request each time. These are single local measurements. The new
live p90 is unknown.

## Offline reproduction

With `D` set to the owner's `recovery-larger-2026-11-20` directory, run the frozen
scorer from this worktree. These commands only read stored rows and manifests.

```sh
for split in dev holdout; do
    for baseline in hearth baseline_b; do
        timeout 60 .venv/bin/python -m evals.walls.score \
            "$D/runs/$split-01/results.candidate.jsonl" --cases "$D/cases.public.jsonl" \
            --compare "$D/runs/$split-01/results.$baseline.jsonl" --split "$split"
    done
done
```

Computed SHA-256 digests of the public inputs follow. The rows include the full returned bodies.

| Input | SHA-256 |
|---|---|
| cases.public.jsonl | `072d427fbd94a60099b6c72521fac085ed83f339539385e962f51bb8f37b6b72` |
| decision.txt | `d7fe444f594edf68404ef3305afab3caf4eb65495e0e56299ab79e306ff82618` |
| runs/dev-01/manifest.json | `a819d8c592145c6fe81635c75628edeb88b6521b45a4b183cc0537b8b1cd55ba` |
| runs/dev-01/results.baseline_b.jsonl | `158e94852d610d0cb74ac063916549c660b3afacddb87aae1cb6c51cbc95b93b` |
| runs/dev-01/results.candidate.jsonl | `15458be8776a4b1a66b975df62b09e4ffbaba3497cb9a4269dd25cd5c2e4f125` |
| runs/dev-01/results.hearth.jsonl | `0c9be034b09c5720eabc60004b5cd27a9613406e8523007aad9a5289d6d99137` |
| runs/holdout-01/manifest.json | `4ae97b5b4fcddf1f94a8c421905c705379ff12be134d41e9cc1a3db57138b148` |
| runs/holdout-01/results.baseline_b.jsonl | `2de80f2b1815cd2f6865d452f878ea8fe98582c4194e5c59c4cac21b587fd61a` |
| runs/holdout-01/results.candidate.jsonl | `8c85d578137fc648f682b4d3ec0523f1a3f747b7dad0e57b519a1e918ca4e1bb` |
| runs/holdout-01/results.hearth.jsonl | `80c9a88a2c840cf498e2356b2aa8b874cd8f0140e314076bdcac18122e649077` |

## Acceptance replay

All six result files were scanned for the recovery tier or a warning starting with
`browser_recovery`. Only candidate rows matched. A retained failure has no returned
body to reclassify. The last column applies the new gate to the stored result.

| Split | Wall ID | Host | Words | Frozen score | New gate |
|---|---|---|---:|---|---|
| dev | wall-023 | claudepluginhub.com | 1110 | recovered | accept |
| dev | wall-024 | claudepluginhub.com | 1717 | recovered | accept |
| dev | wall-123 | howtosop.com | 983 | recovered | accept |
| dev | wall-126 | iamroot.org | 1953 | recovered | accept |
| dev | wall-127 | impressivemagazine.com | 1947 | no quote found | accept |
| dev | wall-155 | libhunt.com | 1161 | recovered | accept |
| dev | wall-156 | libhunt.com | 1072 | recovered | accept |
| dev | wall-157 | libhunt.com | 999 | recovered | accept |
| dev | wall-158 | libhunt.com | 1614 | recovered | accept |
| dev | wall-167 | npmjs.com | 19773 | no quote found | accept |
| dev | wall-175 | oadoi.org | 0 | reported failure | retain |
| dev | wall-180 | oadoi.org | 0 | reported failure | retain |
| dev | wall-196 | openreview.net | 0 | reported failure | retain |
| dev | wall-223 | python-forum.io | 394 | recovered | accept |
| dev | wall-478 | shortscience.org | 179 | recovered | accept |
| dev | wall-488 | sm-stackoverflow.azurefd.net | 0 | reported failure | retain |
| dev | wall-504 | svrforum.com | 0 | reported failure | retain |
| dev | wall-519 | wikidocs.net | 0 | reported failure | retain |
| dev | wall-520 | wikidocs.net | 355 | recovered | accept |
| dev | wall-523 | wikidocs.net | 696 | recovered | accept |
| dev | wall-525 | wikidocs.net | 2483 | recovered | accept |
| holdout | wall-019 | chapterpal.com | 1136 | recovered | accept |
| holdout | wall-026 | coddykit.com | 1968 | recovered | accept |
| holdout | wall-105 | eprint.iacr.org | 65 | too short | retain |
| holdout | wall-164 | mylinux.work | 0 | reported failure | retain |
| holdout | wall-205 | packtpub.com | 856 | recovered | accept |
| holdout | wall-206 | packtpub.com | 2903 | recovered | accept |
| holdout | wall-207 | packtpub.com | 834 | recovered | accept |
| holdout | wall-379 | researchgate.net | 0 | reported failure | retain |
| holdout | wall-416 | researchgate.net | 0 | reported failure | retain |
| holdout | wall-422 | researchgate.net | 0 | reported failure | retain |
| holdout | wall-424 | researchgate.net | 0 | reported failure | retain |
| holdout | wall-433 | researchgate.net | 0 | reported failure | retain |
| holdout | wall-480 | skillsmp.com | 226 | recovered | accept |
| holdout | wall-481 | skillsmp.com | 343 | recovered | accept |
| holdout | wall-482 | skillsmp.com | 618 | recovered | accept |
| holdout | wall-484 | skillsmp.com | 499 | recovered | accept |
| holdout | wall-485 | skillsmp.com | 256 | recovered | accept |
| holdout | wall-499 | studylib.net | 0 | reported failure | retain |
| holdout | wall-502 | studyres.com | 995 | recovered | accept |
| holdout | wall-512 | theteams.kr | 317 | no quote found | accept |
| holdout | wall-514 | voxfor.com | 0 | reported failure | retain |
| holdout | wall-515 | voxfor.com | 0 | reported failure | retain |
