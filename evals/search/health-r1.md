# Search health and the ASCII engine mix

Measured 2026-12-01 with the packaged SearXNG image. Keep Naver in the general mix. Removing it saved a quarter of a second at the median on 44 ASCII known-item queries, but lowered relevance on the public ranking replay.

| Measure | Four engines | Without Naver |
|---|---:|---:|
| ASCII known items inside the case cutoff | 44/44 | 44/44 |
| ASCII known items at rank one | 41/44 | 42/44 |
| All known items inside the case cutoff | 48/48 | 47/48 |
| Site restrictions respected | 4/4 | 4/4 |
| ASCII search seconds, median / p90 / p95 / maximum | 0.958 / 1.191 / 1.237 / 1.385 | 0.703 / 0.787 / 0.801 / 1.000 |
| Public URL nDCG@10 | 0.725369 | 0.679408 |
| Public distinct-text nDCG@10 | 0.722020 | 0.684679 |

**Known items and timing.** A dedicated Compose project served the pinned backend on loopback port 18981. All 48 questions came from `cases.yaml`. Each engine received its own production query, language and site handling. The collector allowed two outstanding requests and reserved each start before sending. The smallest gap between starts to the same engine was 5.250 seconds. DuckDuckGo Web received 45 requests, Yandex 48, Yahoo 47 and Naver 48. DuckDuckGo and Yahoo retired on their first unexplained empty answer, after the ASCII cases. The collector and isolated backend reported no CAPTCHA or 429. An engine already retired supplied no listings in either arm. The container and network were removed.

Both mixes ran the search client against the same stored answers with their individual measured response delays. Each mix used its normal straggler rule and ranking path with a warm engine inventory and cold result cache. Latencies are wall times for that timed replay. The collection supplies one observation per engine and case. It cannot measure network variability across repeat live searches. For reference, the measured ASCII per-engine HTTP medians were 0.695 seconds for DuckDuckGo Web, 0.566 for Yandex, 0.407 for Yahoo and 0.940 for Naver. All 48 cases returned at least one page in each arm. Four engines filled ten result slots on 47 cases, three engines on 45. Only the three-engine mix missed the Japanese operating-system target.

**Public ranking.** Both arms replayed all 299 public candidate pools, using the same judgments and content identities. All queries used ASCII letters. The standard comparison admitted 224 fully judged orders. Removing Naver changed all 299 top tens. The paired 95% bootstrap interval for the three-engine minus four-engine difference was [−0.055003, −0.036513] by URL and [−0.046485, −0.028303] by distinct text.

The shipped model tolerates one absent training engine. Swisscows already occupies that slot, so dropping Naver also switches the three-engine mix to formula ranking. In a separate control, the four-engine mix still requested Naver but its recorded outcome was replaced by a failure on every query. This retained model eligibility. URL nDCG@10 fell to 0.714658 (paired difference −0.010712, 95% interval [−0.016830, −0.004896]). Distinct-text nDCG@10 fell to 0.717113 (−0.004907, [−0.010932, +0.000829]). The latter interval includes zero. These public judgments do not measure private searches or the effect of retraining a three-engine model.

To reproduce the two routing arms, set `HEARTH_HOME` to a home containing the public replay fixture under `ranking/` and write outputs to a temporary directory.

```sh
.venv/bin/python -m evals.ranking.replay run --split public --engines 'duckduckgo web,yandex,yahoo,naver' --output "$out/four.json"
.venv/bin/python -m evals.ranking.replay run --split public --engines 'duckduckgo web,yandex,yahoo' --output "$out/three.json"
.venv/bin/python -m evals.ranking.replay compare --before "$out/four.json" --after "$out/three.json" --changed "$out/changed.jsonl"
```

## Search replies

Each cell gives the literal first line followed by the daemon status. CLI and MCP agree for all three revisions.

| Synthetic input | Before the change | First version | Revised rule |
|---|---|---|---|
| (a) All four healthy, 2 of 3 pages | `Search: battery`<br>`ok` | `WARNING: search is degraded; 2 of 3 requested pages returned.`<br>`degraded` | `Search: battery`<br>`ok` |
| (b) One contributor, three empty, 10 of 10 | `Search: battery`<br>`ok` | `WARNING: search is degraded; only one engine contributed on-topic pages.`<br>`degraded` | `Search: battery`<br>`ok` |
| (c) One contributor, Yandex timed out, two empty, 10 of 10 | `Search: battery`<br>`ok` | `WARNING: search is degraded; only one engine contributed on-topic pages.`<br>`degraded` | `WARNING: search is degraded; only one engine contributed on-topic pages; yandex timed out.`<br>`degraded` |
| (d) Three contributors, Naver cut at 1.35 s, 7 of 10 | `Search: battery`<br>`ok` | `WARNING: search is degraded; 7 of 10 requested pages returned.`<br>`degraded` | `WARNING: search is degraded; 7 of 10 requested pages returned; Hearth stopped waiting for naver after 1.35 s.`<br>`degraded` |
| (e) Chinese, Yandex contributed, Yahoo off topic, DuckDuckGo empty, Naver cut at 1.35 s, 10 of 10 | `WARNING: search is degraded; 1 of 4 engines was unresponsive and 1 was off-topic for this query.`<br>`degraded` | `WARNING: search is degraded; only one engine contributed on-topic pages.`<br>`degraded` | `WARNING: search is degraded; only one engine contributed on-topic pages; Hearth stopped waiting for naver after 1.35 s.`<br>`degraded` |

Case (e) injects the specified cutoff. In an ordinary four-engine request, Hearth needs three nonempty raw replies to stop waiting. Only Yandex and Yahoo supplied raw listings in this fixture.

The full CSV records both callers' first lines and engine-health lines and the daemon status. It contains the five cases above plus 5,730 searches per revision: 955 engine-state combinations, each with limits of two and three for Latin, Cyrillic and Hangul queries. Topical engines share two pages in that matrix. An off-topic verdict needs a contrasting on-topic list. Each local cutoff in the matrix has three other engines with raw listings. All inputs are synthetic.

Run from the revision under test. Set `BASE_REV` and `FIRST_REV` to the original base and first-version refs if the branches have moved.

```sh
out=$(mktemp -d)
mkdir -p "$out/main" "$out/first" "$out/main-home" "$out/first-home" "$out/now-home"
first_rev=${FIRST_REV:-$(git log -1 --format=%H --grep='^docs: specify the early search cutoffs$')}
git archive "${BASE_REV:-origin/main}" src | tar -xf - -C "$out/main"
git archive "$first_rev" src | tar -xf - -C "$out/first"
table=evals/tools/search_health_table.py
env HEARTH_HOME="$out/main-home" PYTHONPATH="$out/main/src" .venv/bin/python "$table" main > "$out/search-health.csv"
env HEARTH_HOME="$out/first-home" PYTHONPATH="$out/first/src" .venv/bin/python "$table" first --no-header >> "$out/search-health.csv"
env HEARTH_HOME="$out/now-home" PYTHONPATH="$PWD/src" .venv/bin/python "$table" now --no-header >> "$out/search-health.csv"
```
