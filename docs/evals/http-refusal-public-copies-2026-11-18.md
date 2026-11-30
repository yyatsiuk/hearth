# Public copies after an HTTP refusal

On November 18, 2026, restoring public-copy lookup after an identified HTTP refusal raised passage matches from **13/108 to 19/108** on previously blocked pages. Seven URLs gained matches and one lost a match. Of six previously verified archive reads, **three came back on the first attempt**. A separate fresh CLI check later recovered the other three. [Per-page results for all eight configurations](http-refusal-public-copies-2026-11-18.csv)

## Before and after on matched pages

| What passes | Paired URLs | Before | After | Gained | Lost | Net |
|---|---:|---:|---:|---:|---:|---:|
| Blocked pages with reference text | 108 | 13 | 19 | 7 | 1 | +6 |
| Readable controls with reference text | 122 | 115 | 114 | 0 | 1 | -1 |
| Expected refusals reported | 75 | 65 | 63 | 4 | 6 | -2 |

On held-out hosts the result rose from 0/56 to 4/56. On development hosts it rose from 13/52 to 15/52. Across all 42 hosts, the net gain on previously blocked pages was 5.6 percentage points. A 4,000-resample host-cluster bootstrap gave a 95% interval of +1.0 to +10.0 points for this panel. The extra lookup also cost time. Across 309 calls per HTTP configuration, the median rose from 3.97 to 4.99 seconds and the 90th percentile rose from 22.13 to 28.14 seconds.

## What the changed pages contained

Six of seven blocked-page gains returned a dated archive after the original site refused identified HTTP. They yielded the *Tail Latency* article, the *FlashAttention* abstract, the *Dynamo* paper with surrounding publication material, a partial *BM25 and Beyond* paper, the *MapReduce* abstract, and ACM's metadata and references for Lamport's *Time, Clocks, and the Ordering of Events*. The seventh gain was a live browser read of RFC 8446 after the pre-fix attempt timed out. The one lost match was ACM's bibliographic page for *The Google File System*. It returned a 403 on the candidate read.

The sole readable-control loss was Reqflow's article about how Discord stores messages. The candidate reported a network error. On the expected-refusal set, five of the six lost points were dated archives of the correct requested URL. Four contained substantive content and one contained the publication record. The sixth was a timeout on an Uber Engineering URL. The four newly reported refusals were URLs for which the pre-fix run had returned genuine archives. These flips reflect how the benchmark scores a refusal. Both configurations also returned Amazon's 22-word continue-shopping prompt as a successful read on one control. Neither earned passage credit there.

## The six previously lost archive reads

All six URLs returned a refusal in fresh pre-fix reads with identified HTTP and public copies enabled. The fixed build recovered three on its first attempt. Each successful Markdown body matched the previously verified archived body byte for byte. The two OpenReview URLs for LoRA are different representations of the same paper.

| Requested page | Before | After on the usual deadline | Archived content verified |
|---|---|---|---|
| Bursasiu, *Tail Latency* | Refused | Recovered | July 12, 2026 · 751-word article |
| OpenReview, *FlashAttention* | Refused | Recovered | June 6, 2026 · 285-word abstract page |
| OpenReview, *LoRA* abstract | Refused | Refused | — |
| OpenReview, *LoRA* PDF | Refused | Refused | — |
| Blender, macOS extension repository issue | Refused | Refused | — |
| ResearchGate, *Dynamo* | Refused | Recovered | December 3, 2024 · 14,134-word paper |

### Separate CLI check of the three misses

After all eight configurations finished, the standard CLI made one fresh call per missed URL with a 75-second caller deadline. It recovered the LoRA abstract in **7.83 seconds** (292 words), the LoRA PDF in **5.91 seconds** (7,452 words), and the Blender issue in **13.90 seconds** (1,385 words). Each response recorded the original refusal and the archive date, and each body was byte-identical to its earlier verified copy. All three calls finished within 30 seconds, so this later run cannot attribute those successes to the higher ceiling. These calls are excluded from the first-attempt results.

A separate cached CLI read of *Tail Latency* also returned the fresh MCP result's 751 words and archive date.

## The same pages for every reader

| Reader | Blocked pages recovered | Readable controls retained | Expected refusals reported | Median | 90th percentile |
|---|---:|---:|---:|---:|---:|
| Old Hearth | 20/103 | 105/116 | 67/70 | 6.95 s | 19.05 s |
| Hearth with copies off | 19/103 | 109/116 | 68/70 | 6.69 s | 19.30 s |
| Hearth with copies on (default) | 23/103 | 109/116 | 63/70 | 8.35 s | 29.98 s |
| Hearth HTTP before fix | 13/103 | 109/116 | 61/70 | 4.03 s | 21.90 s |
| Hearth HTTP after fix | 19/103 | 108/116 | 58/70 | 5.12 s | 28.46 s |
| PageSift 1.5.6 | 19/103 | 101/116 | 8/70 | 0.76 s | 2.21 s |
| Wigolo 0.3.1 | 14/103 | 92/116 | 21/70 | 1.35 s | 6.02 s |
| Firecrawl Local 0.1.0 | 24/103 | 109/116 | 7/70 | 0.32 s | 1.10 s |

All eight readers had a graded result for the same 289 pages. The default Hearth browser path recovered 23 of the 103 previously blocked pages in that set, and Firecrawl Local recovered 24. The repaired optional HTTP path recovered 19. Taking just the default and repaired Hearth readers, the default recovered 23 and the HTTP path recovered 19 on 105 commonly graded blocked pages. These results support keeping identified HTTP opt-in.

## Coverage of the full eligible panel

| Reader | Dispatched / 309 | Dispatched without a grade | Blocked pages | Controls | Expected refusals |
|---|---:|---:|---:|---:|---:|
| Old Hearth | 309 | 5 | 20/106 | 112/123 | 72/75 |
| Hearth with copies off | 309 | 3 | 19/108 | 115/122 | 74/76 |
| Hearth with copies on (default) | 309 | 8 | 23/105 | 114/121 | 68/75 |
| Hearth HTTP before fix | 309 | 4 | 13/108 | 115/122 | 65/75 |
| Hearth HTTP after fix | 309 | 0 | 19/108 | 116/124 | 64/77 |
| PageSift 1.5.6 | 309 | 0 | 20/108 | 109/124 | 9/77 |
| Wigolo 0.3.1 | 309 | 0 | 14/108 | 100/124 | 24/77 |
| Firecrawl Local 0.1.0 | 309 | 0 | 24/108 | 117/124 | 8/77 |

## What was measured

The November 18, 2026 run froze 390 public cases on 222 hosts. Of those, 309 URLs on 214 hosts were eligible for a live read. There were 108 previously blocked pages, 124 normally readable controls and 77 URLs expected to return a refusal. Exclusions were set before dispatch and covered 69 Reddit URLs, six credential-bearing URLs, five login pages and one unauthorized mirror. Readers shared an origin scheduler with one active case per target hostname, a two-second gap and holds on rate limits. Hosted Firecrawl, credentials and signed-in browsers were disabled. The three rival configurations used ordinary HTTP and restricted cross-host redirects. These measurements describe the local configurations.

The primary comparison used one fresh read per version of each paired URL through the normal MCP scrape tool and an isolated daemon for each build. Both builds used the same identified HTTP option and the same public-copy settings. The before and after builds were consecutive builds of 2026-11-18, and old Hearth was an earlier build of the same month. A user-requested pause interrupted three dispatched calls in the other Hearth configurations. They were recorded as unanswered and were never repeated. Remaining calls used the same manifest, settings, versions and host limits. Before the pause the five Hearth slots were divided four to the reference configurations and one to the candidate. After resuming they shared the five slots. Latencies include the MCP call and omit time waiting for a benchmark slot. The other current Hearth columns used the pre-fix build with the HTTP option off. Identified HTTP remains opt-in. The benchmark ran the typed-file controls without experimental transports in every configuration.

A historical block passed when the response contained at least 150 words, matched a frozen reference passage and passed the benchmark's wall-text check. A control needed two of its three saved passages. On the refusal set, the scorer credits a reported failure and marks an HTTP-success document as a miss even if it is a genuine archive. A transport error can therefore receive refusal credit. The tables keep the three groups separate. Comparisons use the same scored URLs on both sides. The coverage table also shows cases measured for only some readers.

The selected manifest SHA-256 was `332ae06277f8465481c2fe304745bc61077bd8ed63d97afba17c1b7e4f264db4`. The original public corpus SHA-256 was `62f74eee91ee61ed77399698e2bad77b429ab90bfc57fe5ed4eef3f3574d8390`. The per-case CSV lists the reader, status, verdict, route and elapsed time for every configuration, including exclusions. Captured article bodies and credential-bearing URLs stay outside the repository.

## Regression checks

The repository lint, formatting, type and unit gates passed after integrating the latest main branch. The separate real-Chrome suite passed 125 tests and skipped its opt-in visible-window unlock test. Several timing assertions failed during the concurrent live run and passed on this full rerun after the live calls finished. The focused tests cover both a fresh and cached refusal, reject a redirect to the refusing host, and check that asynchronous browser requests preserve that exclusion. The independent extraction benchmark produced byte-identical Markdown on all 181 archived articles. Precision was 80.06%, recall 98.46% and F1 88.31% before and after.

The internal 129-case replay still reports two historical failures against its accepted record, a Blind timeout and missing TechCrunch passages. Both occurred before the fix. One long Cambridge PDF stopped at page 245 on the first pre-fix run and reached its page-300 cap in the after run. Rerunning the parent for that PDF produced byte-identical output to the candidate. The other 128 outputs matched on the initial replays.
