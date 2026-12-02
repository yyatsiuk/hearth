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

**Search replies.** The [before-and-after table](health-r1.zip) includes the literal CLI and MCP first lines, health lines and statuses for 5,730 synthetic searches. Its README describes the fixtures and which combinations can occur. Two independent daemons also served full English controls for “battery guide” and “forest map”. Their CLI and MCP texts matched after replacing the random delimiter nonce. The mixed cutoff and off-topic fixture returned ten results with status `ok` on the new rule.
