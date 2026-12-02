# Identified HTTP for public HTML

The question was how many public HTML pages Hearth could recover by asking for HTML as `hearth/<version>` before opening Chrome. On 14 historically blocked pages, the identified HTTP reader produced **zero verified recoveries**. The HTML reader ships off by default under its own config setting.

## Live sample

The November 18, 2026 development sample had 34 URLs on 34 hosts, with 14 historically blocked pages and 20 readable controls. Selection preceded the first request. Wall cases needed a saved refusal and a reference passage. Selection excluded Reddit, typed files, subscription or account-dependent pages, and duplicate hosts. Controls were prescreened public technical pages with saved reference passages. No holdout was used.

| What the identified GET returned | Historically blocked (14) | Controls (20) |
|---|---:|---:|
| Explicit HTTP 403 | 9 | 0 |
| HTTP 200 containing a verification page | 2 | 0 |
| Ordinary HTML sent to the rendering path | 3 | 19 |
| Redirect outside the selected host, excluded by the capture harness | 0 | 1 |
| Validated documents produced directly from those HTML responses | 0 | 0 |

A historical refusal alone cannot establish a recovery. Of the three historical wall URLs that now served ordinary HTML, a fresh standard Chrome read matched the reference on one, returned a 403 on one, and timed out on one. The identified reader deferred on all three. The static extractor supplied no document on the one URL blocked in the contemporary Chrome read. The full reader with identified HTTP enabled (the candidate) was not tested on that URL. The other eleven currently refusing URLs received no second request. The sample cannot establish a current browser-only success rate for the full group.

The direct measurements used the production HTTP client, an eight-second budget, the configured machine network policy, an HTML Accept header and no credentials. Raw headers were reduced to those needed for extraction and refusal scoring. The capture harness restricted redirects to the selected host. Production admits each redirect under the machine policy. A direct wall recovery needed the correct page, at least 150 words and a matching reference quote. A control passed when its output contained two of its three reference passages. Status 200 alone earned no credit.

The frozen source corpus SHA-256 is `62f74eee91ee61ed77399698e2bad77b429ab90bfc57fe5ed4eef3f3574d8390`. The selected manifest SHA-256 is `be52654f72c8e7eade0be8ef899ac6a207d9801d1cde8a4731b809ef40673006`. Source pages, saved quotes and signed-in data are excluded from this repository.

## Through the normal product

The product comparison used a fresh CLI scrape through the daemon on the 18 controls
where the contemporary stock browser had returned the reference text. One prior
timeout and the cross-host redirect were excluded from both arms. Chrome used a
public session. Paid reads, recovery, copies, and saved passes were disabled. Each
scrape had a 30-second budget, with at most two distinct hosts in flight.

| Result on the same 18 controls | Ordinary Chrome | Identified HTML with Chrome rendering |
|---|---:|---:|
| Returned the reference passages | 18 | 16 |
| Timed out | 0 | 2 |
| Direct HTML reads without Chrome | 0 | 0 |
| Chrome rendered the identified HTTP response | 0 | 8 |
| Chrome used ordinary navigation successfully | 18 | 8 |

The baseline used ordinary Chrome. The candidate used identified HTTP with Chrome rendering. All 16 successful candidate responses matched the baseline byte for byte.
The two timeouts occurred concurrently. A separate diagnostic used the same frozen
build and full CLI on the same two controls, one at a time, reversing the order of
HTTP on/off for the second page. All four reads passed with identical Markdown.
The cause of the original timeouts remains unknown and both are counted above.

On the only eligible historically blocked URL with a contemporary successful
browser read, both returned
the same 423 words, including its reference quote, through ordinary Chrome.

The live candidate's frozen source SHA-256 was
`7dd28be0c7d46460daebee899aad2af4aa09f203ca17924039f66b3235b17810`.
A later reader change added handling for truncated and mislabeled HTTP bodies.
Replaying the original responses with that change gave the same 11
refusals, 3 deferrals and zero direct recoveries. Live timings use the frozen build.

Median time was 4.45 seconds for the initial ordinary-browser engine call and
6.45 seconds inside the final candidate daemon across the 18 controls. The full
candidate CLI took 8.99 seconds median. An intermediate CLI build that re-fetched
every complex page took 6.61 seconds median and read 18/18. The arms ran
sequentially, and the engine and CLI timing boundaries differ. This experiment
did not establish a speed improvement.

## Extraction quality and independent checks

The table compares the 2026-11-18 builds with identified HTTP disabled and enabled.

| Frozen quality check | Before | After |
|---|---:|---:|
| Scrapinghub precision, 181 articles | 80.06% | 80.06% |
| Scrapinghub recall | 98.46% | 98.46% |
| Scrapinghub F1 | 88.31% | 88.31% |
| Hearth regression suite, fully passing expected-readable cases | 104/108 | 104/108 |

All 181 archived articles used the renderer and produced identical predictions.
The archive has no historical network response headers, so it measures extraction
quality only. Across Hearth's own 129 saved cases, all Markdown outputs and scored
fields matched the main-branch baseline. The accepted-record check still reports
the existing Blind timeout and missing TechCrunch passages. The Gutenberg capture
was already rate-limited.

The [CERN World Wide Web project page](https://info.cern.ch/hypertext/WWW/TheProject.html)
was a separate live functional check. Both the CLI and stdio MCP read its heading,
opening, and final definition without Chrome. The CLI preserved all 25 links. Two
other manual pages still required rendering. On a local styled page, origin logs
confirmed one HTML GET, Chrome ran the external JavaScript, CSS hid an unpublished
passage and the original CSP blocked an inline script. A cookie-setting response
received an ordinary browser navigation. No manual or synthetic test counts as
a recovered blocked page.

## Reproduction

The original live results are not included in the repository.
Replicate the archived quality test with the clean checkout and pinned browser
listed in the [independent article benchmark](../../evals/reader-comparison/independent-articles.md).
Run the exporter twice, adding `--public-html` for the second run, then run the
publisher's scorer on the two output files. To capture an ordinary public HTML case
in the Hearth eval harness, use `hearth eval capture --public-html --only CASE_ID`.
