# Search engines by query script, 2026-12-01

The reported Chinese retrieval problem remains unresolved. No tested Chinese mix beat the packaged mix on both relevance and known-item retrieval. The tested replacement tied the defaults on both held-out Chinese questions.

For ordinary non-Latin queries, the packaged default asks DuckDuckGo Web, Yahoo, Yandex and Naver concurrently. On 2026-12-01, DuckDuckGo Web returned no listings in 12 probes. Yahoo returned 667 listings. Only 11 were on topic, all for Japanese queries. Yandex returned 729 on-topic listings out of 1,070, but only 1/90 in Thai. Naver returned 220/552 on topic, including 95/109 in Korean. In the pinned image `searxng/searxng:2026.11.14-a7128d5d1`, Baidu and Sogou WeChat each had 48 parsing errors across the Chinese, Japanese and Korean panel. Sogou crashed seven times handling redirects. Quark crashed six times and then returned a CAPTCHA. 360Search reported no engine errors but returned nothing on 36/48 questions, including 18/24 Chinese questions. Its other six Chinese answers contained 19 on-topic listings out of 26.

[Per-engine measurements](scripts-r1.csv) give all 178 observed engine and language pairs, with query counts, rows returned, share on topic, rank for each known item, median and nearest-rank p95 seconds, and counts by failure reason. A blank share means the engine returned zero rows. A missing engine-language pair means it was never measured. Known ranks in the CSV use the full engine list. Mix comparisons and held-out ranks below use the first ten.

## What ran

- Wrote [84 tuning questions](scripts-tuning.yaml) and [120 held-out questions](scripts-held-out.yaml) before collecting the corresponding results. Half of each language panel asks for a known host and half asks about a topic. Simplified and Traditional Chinese have separate panels. Every recorded query came from an authored case or the existing public control.
- Used image `searxng/searxng:2026.11.14-a7128d5d1` on loopback port 18972 with its own Compose project. Tested 45 distinct engines. All 19 packaged engines are accounted for. Brave News shared the origin that had just returned 429 to Brave, so it received no request. Wikipedia could not register without a contact URL. The image marks Startpage and Mojeek inactive with proof-of-work challenges.
- Candidate engines ran first. Healthy CJK specialists received 12 questions in each Chinese variant, Japanese and Korean. Yandex, Yahoo and Naver each received six questions in each Chinese variant, twelve each in Japanese and Korean, and six in each of the other scripts. The three then received six held-out questions and two English controls each. DuckDuckGo Web stopped after twelve empty responses. It was explicitly unavailable when replaying the four-engine defaults after retirement.
- There were 1,636 engine dispatch reservations, including the telemetry pilot. The shortest same-engine interval was 5.100 seconds. Yandex, Yahoo, Naver and Bing News reached 80 each. No further upstream requests were made to those engines. The requested 120 held-out baselines alone would have needed 120 dispatches to each healthy default. Six of the 120 held-out questions and two of the 48 live known-item controls were run. The full held-out panel remains available for a separately budgeted run.
- On the isolated instance the collector exposed each engine's results and duration before cross-engine fusion. An initial pilot loaded the stock compiled module and omitted that telemetry. Its dispatches still counted. Explicit HTTP failures were recovered from the engine log, and missing answers from healthy engines were remeasured within budget. DuckDuckGo Web returned HTTP 202 with no first-page link twelve times and exposed no duration in JSON. Its CSV times run from dispatch to the dated engine error, 0.132–0.226 seconds. Pixiv ran through the stock single-engine recorder and reports loopback round-trip time. Other timings use the engine timing when available. Tail values from a single attempt describe only that attempt.
- The case rule looks for a declared subject string in the title, snippet or decoded URL, ignoring case and accents. A known hit additionally needs the expected host and a non-root page unless the case asks for the home page. Across 78 title-only checks, the reviewer agreed with the rule on 50, judged six rule positives unrelated, and could not decide 22 from the title. The sample was stratified by language, engine group and rule outcome. It cannot estimate population error rates. Sogou Videos echoed the whole query in the returned URL even for unrelated titles, which explains its apparent perfect score. In a separate spot check, 360Search returned a relevant tofu title with a synonym missing from the case.
- Mixes used Hearth's fusion and ranking on the same captured engine lists. Timings did not determine those offline rankings. Held-out runs used independent daemons from the two checkouts through a loopback recorder pointing at the isolated SearXNG. Each first engine response was captured once. Subsequent identical requests replayed its payload and observed delay. This controls upstream drift, and it does not measure how long a second independent live search would take.

## Routing decisions

“Known” counts the expected hosts found in the first ten. The default column is the packaged general mix with DuckDuckGo Web subject to the retirement above.

The Chinese tuning questions separate two effects. On the six topical questions the defaults returned 59/60 on-topic listings. On the six known-item questions they returned 44/60 on topic. The expected hosts ranked 8, 3 and miss in Simplified Chinese and 5, 1 and 6 in Traditional Chinese. The held-out Antikythera article still missed. The November eight-item finding therefore does not establish reliable broad Chinese retrieval on this connection.

| Language | Default on topic, known | Candidate on topic, known | Decision |
|---|---:|---|---|
| Simplified Chinese | 55/60, 2/3 | Baidu Images 56/60, 1/3 | Keep defaults. Images lost a target. Yandex + Naver + 360Search scored 45/60. |
| Traditional Chinese | 48/60, 3/3 | Yandex + Bing News 48/60, 0/3 | Keep defaults. Naver found all three targets. Yandex + Naver + 360Search scored 40/60. |
| Japanese | 85/120, 5/6 | Yandex + Bing News 87/120, 1/6 | Keep defaults. Two additional topic matches cost four known items. |
| Korean | 99/120, 5/6 | Naver + Naver News 105/120, 5/6 | Keep defaults. Sum of reciprocal ranks fell from 4.50 to 3.67. Adding Yandex found 6/6 with 101/120 on topic, but the rank sum fell to 3.15. No held-out Korean comparison was run. |
| Russian | 54/60, 3/3 | Yandex 57/60, 3/3 | Keep defaults. All known items were already found. |
| Arabic | 41/60, 2/3 | Yandex 47/60, 2/3 | Keep defaults. Yandex gained one listing across two held-out questions (18/20 to 19/20). Every known-item rank stayed the same. |
| Hebrew | 49/60, 1/3 | Yandex 50/60, 1/3 | Keep defaults. One additional match and no held-out confirmation. |
| Thai | 1/60, 0/3 | Bing News 5/20, 0/3 | Keep defaults. News returned only 20 listings across six questions and no on-topic held-out listings. General Thai search remains poor. |
| Hindi | 40/60, 0/3 | Yandex 38/60, 1/3 | Keep defaults. The page newly found ranked tenth and relevance fell. |
| Greek | 49/60, 1/3 | Yandex + Mwmbl 52/60, 2/3 | Keep defaults pending held-out evidence. Yandex alone scored 53/60 and found 1/3. |

In the Arabic trial, four tuning questions improved, one tied and one lost a relevant listing. The known targets kept ranks 1, 1 and miss, and both configurations missed the held-out UNESCO Petra page. Six extra tuning listings and one extra held-out listing were too little evidence to adopt a separate route.

## Held-out searches through Hearth

| Language and question | Packaged defaults, on topic / first ten | Experimental build (Yandex first for Arabic) | Expected host rank, default → experiment |
|---|---:|---:|---|
| Simplified Chinese, Antikythera mechanism | 3/10 | 3/10 | miss → miss |
| Traditional Chinese, bicycle freewheel pawls | 7/10 | 7/10 | topical |
| Arabic, UNESCO Petra listing | 8/10 | 9/10 | miss → miss |
| Arabic, double rainbow | 10/10 | 10/10 | topical |
| Thai, UNESCO Petra listing | 0/10 | 0/10 | miss → miss |
| Thai, double rainbow | 2/10 | 2/10 | topical |
| **Total** | **30/60** | **31/60** | **0/3 → 0/3** |

The separate Yandex + Naver + 360Search trial tied the two Chinese baselines, 3/10 and 7/10. The Bing News trial on the Thai questions returned 0/1 and 0/0. Chinese, Arabic and Thai all retain the packaged defaults.

## Per-engine results

The following tables report on-topic results / all results. A dash means no observation. For all known-item ranks, sample sizes, shares, timings and failure counts by engine and language, use [the detailed CSV](scripts-r1.csv).

| Engine | Simplified Chinese | Traditional Chinese | Japanese | Korean |
|---|---:|---:|---:|---:|
| 360search | 10/11 | 9/15 | 4/14 | 1/16 |
| 360search videos | 66/76 | 32/44 | 10/40 | 0/6 |
| acfun | 6/21 | 0/0 | 0/0 | 0/0 |
| arxiv | 0/0 | — | — | — |
| baidu | 0/0 | 0/0 | 0/0 | 0/0 |
| baidu images | 113/120 | 70/120 | 13/106 | 3/75 |
| baidu kaifa | 74/120 | 35/120 | 3/120 | 0/120 |
| bilibili | 157/240 | 110/240 | 34/240 | 0/240 |
| bing | 20/111 | 0/111 | 2/120 | 0/120 |
| bing news | 49/55 | 55/61 | 58/68 | 36/38 |
| brave | 0/0 | — | — | — |
| brave.news | — | — | — | — |
| chinaso news | 24/24 | 0/0 | 0/0 | 0/0 |
| duckduckgo news | 0/0 | — | — | — |
| duckduckgo web | 0/0 | 0/0 | 0/0 | 0/0 |
| github | 0/34 | 0/6 | 1/1 | 0/0 |
| google | 0/0 | — | — | — |
| google news | 0/0 | — | — | — |
| hackernews | 0/0 | 0/0 | 0/0 | 0/0 |
| iqiyi | 188/304 | 113/299 | 0/262 | 1/199 |
| jisho | 3/126 | 6/75 | 7/41 | 0/0 |
| naver | 20/72 | 17/63 | 79/194 | 95/109 |
| naver images | 0/0 | 46/50 | 11/365 | 447/600 |
| naver news | 0/0 | 4/4 | 1/1 | 92/102 |
| naver videos | 0/0 | 0/0 | 0/0 | 0/0 |
| niconico | 0/0 | — | — | — |
| nyaa | 0/0 | 0/0 | 0/0 | 0/0 |
| pixiv | 0/0 | 0/0 | 0/0 | 0/0 |
| quark | 0/0 | 0/0 | 10/10 | 0/0 |
| quark images | 111/120 | 78/120 | 56/120 | 1/120 |
| semantic scholar | 10/10 | 1/10 | 2/10 | 1/1 |
| seznam | 0/0 | 0/0 | 0/0 | — |
| sina | 59/97 | 7/116 | 5/111 | 0/44 |
| sogou | 0/0 | 0/0 | 0/0 | 0/0 |
| sogou images | 0/0 | 0/0 | 0/0 | 0/0 |
| sogou videos | 179/179 | 105/105 | 46/46 | 237/237 |
| sogou wechat | 0/0 | 0/0 | 0/0 | 0/0 |
| stackoverflow | 0/2 | 0/12 | 0/0 | 0/0 |
| tokyotoshokan | 0/0 | — | — | — |
| yahoo | 0/50 | 0/50 | 11/109 | 0/117 |
| yandex | 76/90 | 65/90 | 106/180 | 134/180 |

| Engine | Russian | Arabic | Hebrew | Thai | Hindi | Greek |
|---|---:|---:|---:|---:|---:|---:|
| bing | — | — | — | — | — | 0/60 |
| bing news | 12/14 | 7/19 | 0/1 | 5/20 | 13/15 | — |
| duckduckgo web | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 | 0/0 |
| habrahabr | 0/0 | — | — | — | — | — |
| mwmbl | 1/2 | 2/53 | 2/4 | 0/2 | 1/22 | 13/16 |
| naver | 1/29 | 1/22 | 0/7 | 0/0 | 0/17 | 7/39 |
| qwant | 0/0 | — | — | — | — | — |
| yahoo | 0/52 | 0/60 | 0/58 | 0/60 | 0/51 | 0/60 |
| yandex | 76/80 | 67/90 | 73/90 | 1/90 | 50/90 | 81/90 |
| yandex images | 131/180 | — | — | — | — | — |
| yandex music | 0/0 | — | — | — | — | — |

## Failures

Counts refer to measured and attributable engine responses. An empty response with no upstream error appears as 0/0 in the tables. Only DuckDuckGo Web had its silent failure independently classified from its own logs.

| Engine | Observed failure and count |
|---|---|
| 360search videos | unexpected crash × 27 |
| arxiv | HTTP 403 × 1 |
| baidu | parsing error × 48 |
| bing news | parsing error × 20 |
| brave | HTTP 429 × 1 |
| chinaso news | server API error × 13 |
| duckduckgo news | HTTP 403 × 1 |
| duckduckgo web | HTTP 202, missing first-page link (engine log) × 12 |
| google | HTTP 403 × 1 |
| google news | access denied × 1 |
| niconico | HTTP 404 × 1 |
| quark | CAPTCHA × 1, unexpected crash × 6 |
| qwant | access denied × 1 |
| semantic scholar | parsing error × 41 |
| seznam | Suspended: timeout × 1, timeout × 2 |
| sina | unexpected crash × 1 |
| sogou | unexpected crash × 7 |
| sogou videos | server API error × 2 |
| sogou wechat | parsing error × 48 |
| tokyotoshokan | HTTP 403 × 1 |
| yandex music | parsing error × 6 |
| brave.news | Withheld after Brave’s first 429 on their shared origin. |

Sogou's parser crashed on a redirected response in its challenge check. The cause recorded was a missing `next_request` attribute, so its failure is counted as a crash. It was retired before additional searches. Quark's reported CAPTCHA and Seznam's suspension ended their panels. Silent empty listings from working transports supplied no pages. Sogou Videos' URL echo also makes its lexical score unsuitable as evidence of relevance.

## Reproducing and verifying

The single-engine recorder works with stock SearXNG. Give it a shared journal and an isolated endpoint with the named engines installed. Choose a budgeted case subset for each phase and run the defaults last. Each reserved engine/query counts even if interrupted. Keep the same budget across diagnostic probes, controls and CLI runs.

```sh
.venv/bin/python evals/tools/search_eval.py --url "$ISOLATED_URL" --cases "$PANEL" --engines "$ENGINES" --observe "$JOURNAL"
.venv/bin/python evals/tools/multilingual_search.py --cases evals/search/scripts-tuning.yaml --engine-report "$JOURNAL"
env HEARTH_HOME="$SCRATCH_HOME" HEARTH_SEARCH__SEARXNG_URL="$ISOLATED_URL" .venv/bin/python evals/tools/multilingual_search.py --cases "$HELD_OUT_SUBSET" --hearth "$PWD/.venv/bin/hearth" --first 10
env HEARTH_HOME="$SCRATCH_HOME" HEARTH_SEARCH__SEARXNG_URL="$ISOLATED_URL" PATH="$PWD/.venv/bin:$PATH" .venv/bin/python evals/tools/search_eval.py --backend hearth --cases "$ENGLISH_SUBSET"
env HEARTH_HOME="$HOME/.hearth/evals/ranking-public" .venv/bin/python -m evals.ranking.replay run --split public --output "$REPLAY_OUTPUT"
```

- Two real English controls used the same captured upstream replies with separate daemons. Both checkouts found the Kubernetes disruption budget at rank 3 and PostgreSQL transaction isolation at rank 1. All ten ordered results and engine health matched in each case.
- For all 48 public known-item cases, a transport fixture compared the actual outgoing request parameters from both the direct eval and the Hearth search client on the two checkouts. All 48 matched byte for byte. Only the two English cases have a live relevance score comparison.
- The independent public ranking replay reported 0 changed top tens out of 299. URL nDCG@10 was 0.777075 on both revisions. Distinct-text nDCG@10 was 0.765048 on both.
- The installer command after installing this version is `hearth setup --quick`. Setup refreshes the packaged settings and changes the Compose settings digest, which recreates the SearXNG service and waits for health. An isolated local engine confirmed a search was active, then recreation disconnected it before any response. Retrying after the new container became healthy returned HTTP 200 and the fixture result. Let active searches finish before updating or retry the interrupted searches afterward.

## Why the five Chinese engines failed (2026-12-01)

Keep the pinned image and leave `search.cjk_engines` empty. Only one of eight diagnostic searches produced listings. Sogou returned nine for the Simplified query and a CAPTCHA redirect for the Traditional query. Quark received two real result pages and lost both inside the parser. The earlier panel also saw Quark issue a CAPTCHA. In the earlier held-out comparison, both Chinese mixes scored 3/10 and 7/10 on topic. Both missed the Antikythera target.

Both questions came from [the tuning panel](scripts-tuning.yaml). **A** was `zh-Hans-2`, 故宫博物院 数字文物库 (Palace Museum digital collection). **B** was `zh-Hant-1`, 國立故宮博物院 翠玉白菜 (National Palace Museum Jadeite Cabbage). Lengths below count decoded characters. Times are individual loopback search durations, including the deliberate pause during 360Search's warm-up.

| Engine | What the upstream returned, and what SearXNG listed | Where the pinned engine handled it | Last upstream edit to this file |
|---|---|---|---|
| Baidu | A: 302 `text/html; charset=utf-8`, 528 characters, one link to `bioc-static.cdn.bcebos.com/pages/ds_svcp.html`, and the text `captcha` in the body. Zero rows, 0.691 s. Stopped before B. | The CAPTCHA check at line 128 recognizes a different redirect destination. Line 135 feeds the HTML anchor to `json.loads`, which fails at character zero. | [baidu.py, Sep 2](https://github.com/searxng/searxng/blob/b4f616fed70b0598a1817fb828c0cce29d0451be/searx/engines/baidu.py#L126-L140) |
| Sogou | A: 200 `text/html; charset=utf-8`, 441,652 characters, ten `h3` headings, nine listings in 4.982 s. B: 302 of the same content type, 643 characters, `Location: https://www.sogou.com/captcha/…`. Zero rows in 0.511 s, then stopped. | Line 56 reads `resp.next_request` on the 302. The installed response class lacks that attribute. Line 57 also expects an older `/antispider` path. A redirect classification fix could report the refusal accurately. | [sogou.py, Sep 17](https://github.com/searxng/searxng/blob/274b63b677abe1dad8c7f8284a90a365b9f16658/searx/engines/sogou.py#L53-L61) |
| Sogou WeChat | A and B: 200 `text/plain`, exactly zero characters and no Location. Zero rows in 1.494 and 0.459 s. The upstream supplied nothing to parse. Its reason is unknown. | Line 39 calls `resp.html()`. lxml raises `ParserError: Document is empty` before the first result selector. An empty-body guard could improve the error message. | [sogou_wechat.py, Sep 17](https://github.com/searxng/searxng/blob/274b63b677abe1dad8c7f8284a90a365b9f16658/searx/engines/sogou_wechat.py#L38-L45) |
| Quark | A and B: 200 `text/html;charset=utf-8`, 263,705 and 407,810 characters. Both were result pages with 12 embedded JSON blocks marked `data-used-by="hydrate"`. Each included four `ss_pic` records and a `baike` record with an object-valued `title`. Zero rows in 2.089 and 2.292 s. | Line 129 routes `baike` through `parse_ss_doc`. Lines 330–333 pass its title to `html_to_text`, which calls `.replace` on the dict at `utils.py:195`. The exception drops the entire result list. | [quark.py, Sep 2](https://github.com/searxng/searxng/blob/b4f616fed70b0598a1817fb828c0cce29d0451be/searx/engines/quark.py#L324-L339) |
| 360Search | A: the engine's stock warm-up received 302 `text/html`, 151 characters, back to `/s`. The actual search then received 302 `text/html; charset=UTF-8`, an empty body, and a Location pointing to `qcaptcha.so.com/noresult.html`. Zero rows, zero SearXNG errors, 8.579 s including pacing. Stopped before B. | Lines 87–88 immediately return an empty list for the zero-length body, before inspecting the redirect. This accounts for the silent empty in this run. The cause of the earlier 18/24 Chinese empties was not captured. | [360search.py, Sep 17](https://github.com/searxng/searxng/blob/274b63b677abe1dad8c7f8284a90a365b9f16658/searx/engines/360search.py#L85-L94) |

**Upstream comparison.** The published image `2026.12.1-21ec6283b` corresponds to the head inspected, 39 commits after `2026.11.14-a7128d5d1`. The five engine modules downloaded at that head matched the pinned container files by SHA-256. The shared processor change replaced a guarded dictionary lookup with `.get()`. The response class, HTTP transport, `curl_cffi`, lxml, and the five engine definitions have no relevant change in the interval. None of the five observed failures has a fix commit or a first fixed dated image. The interval does contain DuckDuckGo changes, which address a different engine. [Upstream diff](https://github.com/searxng/searxng/compare/a7128d5d1...21ec6283b) · [Published image](https://hub.docker.com/v2/repositories/searxng/searxng/tags/2026.12.1-21ec6283b)

**Quark repair estimate.** Handle the object-title variant in its card parser and skip an unreadable card while retaining valid siblings. Estimated scope is one engine module, roughly 5–15 production lines and a synthetic mixed-card test. The captures establish the outer title type. Which nested field is suitable for a displayed title, how many valid URLs survive and whether they improve held-out rank still need verification. No engine patch or larger panel ran.

**How the responses were observed.** A private Compose project (`hearth-cn-r1-jkx`) exposed the pinned image on `127.0.0.1:18976` with just these five engines registered. Each query went through `GET /search` with `q`, one explicit `engines` value, `language=all` and `format=json`. An observer at `curl_cffi.requests.AsyncSession.request` collected the response before the stock parser, kept the path and field types, and correlated it with the engine traceback and the returned row count. A one-use reservation gated every outbound HTTP call, including the 360Search warm-up. It made nine upstream requests, at most two per engine. The shortest same-engine start interval was 7.740 s. All three CAPTCHA redirects ended that engine's run without following the redirect. No 429 occurred. The setup allowed extra time to inspect the 360Search warm-up and disabled the unrelated tracker-list download after it prevented the first startup. Teardown removed the container and network. Port 8081 received no requests from this study.

**Measurement decision.** Without a fixed candidate, the runs on the full 24-question tuning panel and 12 held-out questions, the fusion trials and both general search checks were skipped. No default engine received a query. The new measurements are diagnostic timings only. Relevance, known-item ranks and median/p95 search times for a repaired route remain unmeasured.

<details>
<summary>First 400 decoded characters received for each query</summary>

The observer took `response.text[:400]` before masking request IDs, addresses, keys, timestamps and signatures. Identical prefixes are shown once. The empty string is the complete body for the indicated responses.

**Baidu A**

```text
<a href="https://bioc-static.cdn.bcebos.com/pages/ds_svcp.html?logid=[redacted]&amp;ak=[redacted]&amp;backurl=https%3A%2F%2Fwww.baidu.com%2Fs%3Fwd%3D%25E6%2595%2585%25E5%25AE%25AB%25E5%258D%259A%25E7%2589%25A9%25E9%2599%25A2%2B%25E6%2595%25B0%25E5%25AD%2597%25E6%2596%2587%25E7%2589%25A9%25E5%25BA%2593%26rn%3D10%26pn%3D0%26tn%3Djson&amp;ts=[redacted]&amp;sign=[redacted]
```

**Sogou A**

```text
<!DOCTYPE html><html data-vtype="default"> <!--nodeserverinfo:[address]--><!--searchhubserverinfo:[address]:11349--><!--uuid:[redacted]><!--xmlLen:94122--> <head><meta http-equiv="X-UA-Compatible" content="IE=Edge"><meta http-equiv="x-dns-prefetch-control" content="on"><meta charset="utf-8"><meta name="referrer" content="always"><meta name="viewport" content="widt
```

**Sogou B**

```text
Redirecting to <a href="https://www.sogou.com/captcha/?m=1&amp;antip=web_hd&amp;from=%2Fsogou%3Fquery%3D%25E5%259C%258B%25E7%25AB%258B%25E6%2595%2585%25E5%25AE%25AE%25E5%258D%259A%25E7%2589%25A9%25E9%2599%25A2%2B%25E7%25BF%25A0%25E7%258E%2589%25E7%2599%25BD%25E8%258F%259C%26page%3D1&amp;suuid=[redacted]">https://www.sogou.com/captcha/?m=1&amp;antip=web_hd&amp;from=%2Fsogo
```

**Quark A and B**

```text
<div ad_dot_url="" ad_display_dot="" ad_seid="" ad_aid="" class="cpc-card cpc_img c-container ad-wolong-container ad-dot-container " cpc_img="0" id="" name="cpc_img" click_area="idea_id"><style id="ad[kx]">div.cpc_img{position:relative;padding:0}div.cpc_img .pic-img{display:block;width:100%;font-size:0;line-height:0;border-radius:0}div.cpc_img .cpc-img-ad{height:18px;width:36px;opacity:.39;backgro
```

**Sogou WeChat A and B, and 360Search A after warm-up** — `""` (zero characters).

</details>
