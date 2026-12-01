# Web reader benchmark

On the 106 expected-readable pages with an archived attempt by all four readers, Hearth passed every check on 102, Firecrawl on 72, wigolo on 59 and PageSift on 48. The pages and checks are Hearth's own development suite, and the other readers' versions, settings and cache state were not pinned (see the conditions below). Firecrawl returned text on all 106 and had the highest required-passage recall at 98.6%. Hearth returned text on 104 and had 97.2% recall. Firecrawl missed a full pass on 17 pages solely because it retained text the case marked for removal. No reader had the best result on every page type.

**Independent result.** On Scrapinghub’s 181 archived articles, Hearth scored 89.9% F1 (82.4% precision, 99.1% recall), below Readability.js at 94.7% and Trafilatura at 95.8%, with the highest recall of the three. Whole-article precision counts the comments, captions and headlines Hearth keeps on purpose as extra text, along with site boilerplate it still misses. [Independent benchmark, measurements and reproduction](independent-articles.md)

[Full results by page type, per-reader coverage and recorded duration](2026-11-17.md) · [Download the per-case scores](2026-11-17.csv)

## Reproduce the comparison

The tables in [2026-11-17.md](2026-11-17.md) were generated on 2026-11-17 by `compare_readers.py report` against the case definitions of that day. That command no longer rebuilds them: case definitions have changed since, and one `spa` page was withdrawn from the suite on 2026-11-19. Its scores stay in the CSV as `spa-withdrawn-2026-11-19`, so every count is as measured.

The headline counts can be recounted from the CSV alone, without a network connection or the case definitions:

```sh
uv run python evals/tools/recount_comparison.py evals/reader-comparison/2026-11-17.csv
```

```text
reader | shared expected reads | returned | full passes | recall | median ms
Hearth | 106 | 104 | 102 | 97.2% | 3031.5
wigolo | 106 | 95 | 59 | 74.4% | 1072.0
PageSift | 106 | 87 | 48 | 74.9% | 242.5
Firecrawl | 106 | 106 | 72 | 98.6% | 947.0
```

To rescore the original reader outputs, use the following command on the benchmark machine. Elsewhere, point each argument at a reader export. Any two or more readers can be compared. Use `--cases-dir` before the subcommand to select another directory of Hearth case YAMLs.

```sh
base="$HOME/.hearth/evals/reader-comparison/2026-11-15-16"
uv run python evals/tools/compare_readers.py score \
  --reader "Hearth=$base/Hearth" --reader "wigolo=$base/wigolo" \
  --reader "PageSift=$base/PageSift" --reader "Firecrawl=$base/Firecrawl" \
  --out scores.csv
uv run python evals/tools/compare_readers.py report scores.csv
```

For a new comparison, capture each reader's full Markdown as `<case-id>.md` and request metadata as `<case-id>.json`. Metadata needs an explicit `status` in Hearth's vocabulary. Supply `url` to validate identity, `ms` for duration, and `block_kind` when the API distinguishes a refusal. Record timeouts as attempts with an error and empty Markdown. An explicit failed request with an error can omit the body. A missing success body or mismatched URL stops scoring. If both files are absent, the report counts the case under missing and shows the effect on the all-case pass bounds. The CSV contains scores, case fingerprints and capture hashes. Raw pages stay in the local eval archive. Only Firecrawl recorded the URL inside its per-request JSON for this four-way run. The other exports were joined by case ID and their saved run fingerprints matched. The CSV marks which URLs were recorded. `report` checks every score's case fingerprint against the case files it is given, so run it against the case files the scores were made with.

## What the scores tell us

The suite has 129 public cases. Of the 108 expected-readable pages, 106 have four-way coverage. The two missing Firecrawl captures are PDFs. Of the 21 other cases, 11 have four-way coverage. Firecrawl has no archived records for the ten error cases. Four explicit Firecrawl provider refusals have metadata and no Markdown and count as observed attempts. These four readers have 504 observed case/reader pairs. Missing Firecrawl records have unknown outcomes and an unknown reason for absence.

- **Full pass** requires the expected status, every reference passage, every applicable Markdown structure check, zero listed boilerplate markers and no execution error. Each page gets one vote. This measures the known checks. Unmarked omissions or unwanted passages can still escape detection.
- **All passages and OK status** requires every reference passage on one page, independent of formatting and unwanted text. Those counts were Hearth 103, Firecrawl 97, wigolo 68 and PageSift 58.
- **Passage recall** is the per-page fraction of required passages found, averaged over all 106 pages. A failed or empty read on an expected-readable page gets zero.
- **Structure retained** averages the proportion of required heading, code, table and link checks met across the 81 applicable pages. **Unwanted text** averages the proportion of listed boilerplate markers found across 78 applicable pages. Zero is best for unwanted text. An empty response also contains zero boilerplate, so read this metric alongside recall.
- **Nonempty** means the output contains at least one word. **Exact status** on the 11 remaining cases checks the recorded label and any required subtype. The rival collectors mapped different API vocabularies to Hearth's labels. Firecrawl's archive only has `ok` and `error`. All 11 shared expectation labels are `blocked` or `login_wall`, so exact refusal classification is unmeasurable for Firecrawl. The table displays its literal archive label matches (zero). A status mismatch alone cannot distinguish a useful newly accessible page from a challenge page.
- **Timing** uses all 106 shared readable cases, including recorded failures. Hearth reports its engine duration, the two self-hosted API clients measured round trips, and Firecrawl's timings are those stored with the hosted requests. Cache state, network, client overhead and tool settings were uncontrolled. These numbers describe the runs. They cannot establish a current latency ranking.

Against Firecrawl, Hearth alone passed 32 pages, both passed 70, Firecrawl alone passed two, and both missed two. Across all 108 expected reads, Firecrawl's two missing captures bound it at 72 to 74 possible full passes. The pages and checks come from Hearth's own development suite. Project tuning, selected endpoints and the corpus mix limit generalization. In particular this suite gives no representative estimate of success on arbitrary protected pages.

A context check of the 17 Firecrawl noise-only misses found a matching marker in navigation, page controls, sign-up prompts, branding, a notice, or promotional content on each page. For example, the Python release notes included previous/next chapter links, and the Go guide included a cookie notice. Twenty-five of Firecrawl’s 34 misses retained all reference passages. Its recorded request options are unknown. A score does not establish which setting produced the output.

Structure-only misses occurred on 9 wigolo pages, 7 PageSift pages, 5 Firecrawl pages and 1 Hearth page. Six of PageSift's seven misses involved a required link. Hearth missed the heading threshold on the Flask repository. The scorer recognizes ATX headings, fenced code, pipe tables and inline links. Equivalent markup in another dialect can therefore lose a check. The CSV lists failed check indices in case order (nonzero heading, code and table thresholds followed by the listed links).

## Capture provenance and current Hearth

| Reader | Captures used | Recorded configuration |
| --- | --- | --- |
| Hearth | November 16, 2026 UTC, live run `20261116T215652.397271Z-compare-hearth` | Fresh reads, paid fallback disabled, zero reused blocked captures. Predates the new recovery features. |
| wigolo | November 16, final local API exports | Local `/v1/fetch`. The collector requested a 400,000-token cap for full output. Final saved artifacts include selected re-reads. Cache freshness and per-attempt version were unrecorded. |
| PageSift | November 16, local API exports | Local `/v2/scrape`, Markdown requested, 90-second client timeout. Optional OCR and deployment configuration were unrecorded. |
| Firecrawl | November 15 UTC, hosted results | 117 source URLs match the current case URLs. Request metadata records status, duration and capture time. The exact service build, cache state and request options for this archive are unknown. |

The local rival collectors saved an empty body for mapped non-success statuses. The benchmark scores the exported bodies. A reader could have supplied diagnostic HTML/Markdown that the collector discarded. Both collectors mapped HTTP 404/410 to `not_found`, 401/403/406/429 to `blocked`, and other HTTP errors to `error`. wigolo’s explicit challenge code mapped to `blocked`. PageSift’s access-barrier code mapped to `blocked`, and a login detail mapped to `login_wall`. The original and final wigolo score records differ in request duration on 22 cases. The Japanese operating-systems article changed a second time. The artifact archive does not establish the selection rule for every repeat. The retained cases were:

`article-atd-dynamo`, `code-github-awesome`, `error-binary-zip`, `i18n-ja-wiki-os`, `i18n-de-wiki-os`, `long-go-spec`, `long-python-whatsnew312`, `long-wiki-ww2`, `long-effective-go`, `math-wiki-fourier`, `math-katex-supported`, `paper-pmc-article`, `pdf-raft`, `pdf-dynamo`, `pdf-gfs`, `pdf-usenix-raft`, `pdf-nist-aes`, `pdf-cam-techreport`, `table-wiki-http-status`, `table-wiki-rdbms-comparison`, `text-rfc9110`, and `text-csv-country-codes`.

Tool versions were not pinned across all four acquisitions. A later hosted deployment or different rival configuration can yield different results.

`pdf-raft` is the one case whose definition changed between the Firecrawl score record and the current corpus. The stored requested URL still matches, so all four bodies were rescored against the same current gold. One Firecrawl file also retains its older case name, `protected-npm-express`. Its requested URL, body and metadata match the archive under the current name `code-npm-express` byte for byte. The suite counts the URL once. Dropping the changed Raft case gives full passes of 101/105 for Hearth, 71/105 for Firecrawl, 59/105 for wigolo and 48/105 for PageSift. Reproduce with `report scores.csv --exclude pdf-raft`.

On November 17 local time, the build of 2026-11-17 replayed all 129 stored inputs. Status, recall, structure and noise matched its November 16 live scores for every case. Markdown was byte-identical for 115 of 129. Compared with the older accepted release record, the existing Blind timeout and missing TechCrunch passages still fail. Gutenberg's saved request was rate-limited. This replay checks extraction and leaves live access changes untested.

## Larger comparison panels

| Question | Pre-existing panel and primary measurement | Available evidence |
| --- | --- | --- |
| Can the reader obtain the requested content when ordinary reading struggles? | 390 public cases on 222 hosts, drawn from an 881-case collection. There are 184 blocked pages, 124 readable controls and 82 expected refusals. Measure verified content recovery, control passages and false success separately. | The 48-host development study compared Hearth with itself. Five of 13 pages blocked in both baselines yielded relevant text with recovery. No four-product run on the 390 public cases. [Protocol and measured results](../../docs/evals/browser-recovery-2026-11-17.md) |
| What fails on difficult PDFs? | 104 public problem PDFs. Check page coverage and reference text separately for parser failures, over-limit files and scanned pages. | Hearth recovered text on 42/42 earlier parser failures or timeouts, including 37 complete documents. Rival coverage on this specific set is unmeasured. [PDF measurements](../../docs/DESIGN.md#5-the-fetch-ladder) |
| Which search brings useful engineering pages to the top? | 299 public coding and research queries. Collect each engine's top ten, pool the distinct URLs and grade them once with reader identities hidden. Compare nDCG@10 per query. | A working Hearth ranking benchmark exists. The four products have no directly comparable search result here. [Queries and ranking method](../ranking/README.md) |

For a fresh comparison, freeze reader versions, configuration, datasets and scoring first. For access, use the existing host split of 218 public development cases and 172 public holdout cases. Keep the holdout sealed through development. Interleave readers in seeded order over the same URLs and time windows. Repeat each eligible case on three rounds, subject to host rate-limit stops. Record missing attempts, failures, client wall-clock time, cache mode and paid credits. Keep local/public, signed-in, and paid runs separate. Include old and new Hearth builds together for a before/after claim.

Use full pass as the primary extraction outcome and report paired wins/losses with a host-clustered interval on the fresh panel. Record failed attempts in latency and show median and p90. For recovered pages, verify document identity and body passages, with a blinded human check where a single quote may match a preview. Use the same page grader for every search provider and report how many top-ten pages could be judged. The [access runner](../walls/README.md) already handles seeded order, host pacing, cooldowns, and resumable attempts.

Frozen input SHA-256 digests for that larger comparison:

| Input | SHA-256 |
| --- | --- |
| Original 881-case collection before the public-only filter | `62f74eee91ee61ed77399698e2bad77b429ab90bfc57fe5ed4eef3f3574d8390` |
| Public difficult PDFs | `188fea2eea57176a5b6b17cf7b4932558fe873ddde0f17f1d32b9e0d3ec1558c` |
| Committed public search queries | `5531e87473853292bd86c5e612be1c40664860676959b70d189a9c2890a00015` |

## Features relevant to engineers

| Feature | Hearth on main | Rival evidence |
| --- | --- | --- |
| Read public documentation, discussions and code | CLI and MCP ship today. On 18 matched documentation pages, Hearth passed 18, wigolo 13, PageSift 12 and Firecrawl 11. | All four produced Markdown in the archived comparison. |
| Try another route on a blocked page | Optional automatic browser recovery, retained recovery cookies and a budgeted Firecrawl fallback are shipped. Repeat-visit gains from retained cookies remain unmeasured. | wigolo documents HTTP and browser reading. PageSift documents adaptive capture. Hosted Firecrawl offers separate browser sessions. There is no four-way protected-page result yet. |
| Read an application using an existing login | A granted Chrome origin can be read automatically after a detected login through normal CLI/MCP. Verified against a local Django admin and a JavaScript fixture. External SaaS coverage and passive saving of pages a user visits remain open. | wigolo documents authenticated reads using a stored session. Firecrawl offers managed persistent browser profiles. These are different session environments. |
| Read PDFs and scanned documents | Native PDF text and bounded long-document reads ship. Scanned-page OCR and remote range reading remain open. | PageSift and Firecrawl document OCR. PageSift's archived endpoint passed zero of seven matched PDFs. Its OCR configuration is unknown. |
| Public copies of unavailable pages | Internet Archive copies and OpenAlex DOI lookup ship. Dated archive copies yielded 22 results in one 162-page run, 20 containing a reference quote. The DOI route had zero live wins in that panel. | No matched rival measurements for these copy routes. |
| Platform-specific sources | GitHub, Hacker News, Stack Exchange and other site APIs ship. A failed or exhausted API can fall back to ordinary page reading. The proposed WordPress, Discourse, MediaWiki, Substack and OpenReview routes, plus project-repository fallback for a blocked docs site, remain open. | The general reader suite includes platform URLs. It does not isolate adapter success. |
| Speed, alternate browser drivers and remaining gaps | The optional [public HTML reader](../../docs/evals/public-html-http.md) accepts simple static pages directly and can render an already received response in Chrome. Generic embedded-page-data recovery remains open. Optional browser-like HTTP shipped for typed files, with zero gains in its one valid pilot pair. The alternative driver experiment closed without adoption. Learning the best fetch route per host, snippet-only recovery and the macOS hidden-Chrome Dock behavior remain open. Reddit API setup remains deferred. | wigolo and PageSift document HTTP-first or adaptive reading. Archived speed and feature documentation cannot establish a speedup for Hearth. |

[Hearth access features](../../docs/DESIGN.md#access-features-and-their-evidence) · [wigolo tools](https://wigolo.app/docs/tools/) · [PageSift project](https://github.com/YOLOW92/pagesift) · [Firecrawl document parsing](https://docs.firecrawl.dev/features/document-parsing) · [Firecrawl browser](https://docs.firecrawl.dev/features/browser)
