# Independent article extraction benchmark

Filtering publisher controls raised Hearth’s F1 from **87.03% to 87.78%** across Scrapinghub’s 181 archived articles. Precision rose from 77.98% to **79.19%**, with recall holding at 98.46%. Precision improved on 9 articles. No article lost measured precision or recall. The count with precision below 50% and recall of at least 95% fell from **10 to 4**.

| Extractor | F1 | Precision | Recall | Exact article match |
| --- | ---: | ---: | ---: | ---: |
| Hearth, publisher controls (`380b9b5`) | **87.78%** | **79.19%** | **98.46%** | 1.66% |
| Hearth, story-list and SVG fixes (`a6b1274`) | 87.03% | 77.98% | 98.46% | 1.66% |
| Hearth, original baseline (`50087cd`) | 82.90% | 71.59% | 98.46% | 1.66% |
| Mozilla Readability.js 0.6.0 | 94.67% | 91.39% | 98.20% | 16.57% |
| Trafilatura 2.0.0 | 95.75% | 93.83% | 97.75% | 29.28% |
| html-text 0.7.0, whole-page text baseline | 66.49% | 49.95% | 99.42% | 0.00% |

The story-list change alone (`f1440d2`) reached 86.99% F1 and 77.91% precision. The story-list and SVG run differed from that version on one article, where the SVG fix removed icon labels. This public corpus was also used to develop the story-list rule. [Story-list fix](https://github.com/yyatsiuk/hearth/pull/24) · [SVG fix](https://github.com/yyatsiuk/hearth/pull/23)

Hearth's separate offline regression suite gave the same scores on all 129 cases before and after both fixes. Eleven Markdown outputs changed. The same 104 of 108 expected-readable pages passed every check. Both revisions had the same two failures against the older accepted record, a timeout on Blind and missing passages on TechCrunch.

The benchmark publisher supplied the saved HTML, reference article bodies, rival predictions and scoring code. We generated Hearth's predictions from all 181 HTML files with Chrome for Testing 156.0.8078.4. The browser had JavaScript and networking disabled. Each page had its own context with a 1280×900 viewport. The archive supplied inline styles only. Hearth's production snapshot and extraction functions generated Markdown. We kept link labels and removed their destinations for comparison with plain article text. All 181 outputs were nonempty. The publisher's original scorer re-scored every system, including Hearth. No live site, login, search, or acquisition latency is measured here. [Pinned dataset and published outputs](https://github.com/scrapinghub/article-extraction-benchmark/tree/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010)

The scorer matches ordered four-word sequences and averages precision and recall across documents, then computes their harmonic mean for F1. Precision measures how much of the returned text belongs to the reference. Recall measures how much of the reference survives. Exact match requires the whole token sequence to agree. This makes extra sentences count even when nobody chose them as boilerplate markers in Hearth's own regression suite. The independent corpus evaluates article bodies only. Engineering docs, forum comments, code blocks and PDF layout have separate requirements. [Scorer](https://github.com/scrapinghub/article-extraction-benchmark/blob/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010/evaluate.py)

## The ten low-precision articles

These are the ten articles selected on the previous reader (`a6b1274`) using precision below 50% and recall of at least 95%. The same ten are scored before and after. Six had site-wide controls around the story. Two included substantive discussions, one repeated gallery captions, and one appended other posts in full.

| Reader on the fixed ten | Precision | Recall | F1 |
| --- | ---: | ---: | ---: |
| Hearth before | 26.91% | 99.78% | 42.39% |
| Hearth after | 46.59% | 99.78% | 63.52% |
| Mozilla Readability.js | 82.09% | 99.78% | 90.08% |
| Trafilatura | 80.18% | 98.08% | 88.23% |

Readability scores candidate containers using their paragraphs and discounts link-heavy containers. The benchmark returns the selected article’s text. The Trafilatura runner explicitly disables comment extraction. The rival scores below use the publisher’s saved outputs. [Readability implementation](https://github.com/mozilla/readability/blob/0.6.0/Readability.js) · [Benchmark Readability runner](https://github.com/scrapinghub/article-extraction-benchmark/blob/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010/extractors/readability_js/cli.js) · [Benchmark Trafilatura runner](https://github.com/scrapinghub/article-extraction-benchmark/blob/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010/extractors/run_trafilatura.py)

| Article | Hearth before, precision | Hearth after | Readability | Trafilatura | What the outputs contained |
| --- | ---: | ---: | ---: | ---: | --- |
| Sputnik | 43.51% | 82.82% | 95.83% | 100.00% | Account and moderation dialogs followed the story. Both rivals dropped them. |
| Kabar Islamia | 40.75% | 57.41% | 97.10% | 99.19% | The sidebar contained syndicated posts and blog widgets. Both rivals kept close to the post body. |
| MacRumors | 15.87% | 15.87% | 95.02% | 20.31% | Readability omitted the reader thread. Trafilatura kept top-rated comments and recovered 81.85% of the article. |
| India Post | 17.42% | 56.04% | 97.46% | 97.11% | A breaking-news ticker appeared above and below the story, alongside promotional widgets. Both rivals omitted those lists. |
| Al Jazeera | 38.53% | 69.95% | 84.27% | 98.61% | Both rivals dropped the site menus. Readability retained an in-story related-links block and a photo caption. |
| GiveWell | 5.05% | 5.05% | 81.40% | 88.61% | The reference is the short introduction to an open thread. Both rivals omitted the conversation that Hearth preserves. |
| Mensagens de Reflexão | 18.53% | 18.53% | 18.71% | 19.94% | Other suggested posts contain full-length quotations. All three readers kept most of them. |
| Chron | 46.57% | 46.57% | 70.11% | 96.99% | Hearth repeated the gallery caption and controls. Readability retained some gallery material. Trafilatura returned nearly just the story. |
| The Jerusalem Post | 27.62% | 53.66% | 100.00% | 100.00% | Customer-service and newsletter text followed a short dispatch. Both rivals matched the reference exactly. |
| Jaraguá do Sul | 15.23% | 60.00% | 81.00% | 81.00% | Municipal navigation, category links and a date archive surrounded the story. Both rivals omitted those directories. |

The new pass matches the publisher’s Open Graph title to a visible headline and finds the surrounding story text. In other parts of the page it looks for evidence of publisher controls, such as a list of links to dated archives or a group of account dialogs. It keeps comments, sources, and examples inside the story. Replaying the 129 Hearth regression cases produced byte-identical Markdown to the previous reader on every case. The same 104 of 108 expected-readable cases passed all checks. The ten articles were used during development, so the improvement measures this known corpus.

## Reproduce

Run the commands below from a Hearth checkout at `380b9b5` with its development dependencies installed. For the recorded browser version, pass its executable path to the exporter with `--chrome`. The default uses Playwright's installed Chromium. The final command runs the publisher's scorer. Keep the predictions outside Hearth's repository because they contain third-party article text.

```sh
dataset="$HOME/.hearth/evals/reader-comparison/scrapinghub-articles-4a3bc97"
mkdir -p "$(dirname "$dataset")"
git clone https://github.com/scrapinghub/article-extraction-benchmark.git "$dataset"
git -C "$dataset" checkout 4a3bc979f76c0df73cb95fe272e2fc1b96f9f010
uv run python evals/tools/article_benchmark.py "$dataset" \
  --version "$(git rev-parse --short=7 HEAD)" --out "$dataset/output/hearth-380b9b5.json"
(cd "$dataset" && python3 evaluate.py --n-bootstrap 100)
```

The original Hearth baseline used engine commit `50087cd`. Two complete offline runs produced byte-identical predictions on all 181 articles. The baseline export with version label `50087cd` had SHA-256 `4c1744b96a87c35b61ba0379bf46d480912043e3974d012fdc9952b366a259f9`.

The export for merged Hearth commit `a6b1274` contained 181 nonempty predictions and had SHA-256 `64762662114a95300cb38115dcad94edcff2810d84714a4cb6f8b2afa5a3cb3f`.

The export for `380b9b5` contained 181 nonempty predictions and had SHA-256 `40539b95e7e54c41874ae5c7f85577efe6e5ca11cddfc5cfba7794fe140cbf24`.

## SVG change in isolation

The archived RT article included the names of 47 icons defined in an inline SVG. At `71b4469`, ignoring definition-only SVGs shortened that extraction from 804 to 647 whitespace-delimited words. Four-word precision on that article rose from 29.00% to 34.82%. Recall held at 98.54%. The other 180 article bodies and all 129 Markdown outputs from the same Hearth offline captures were byte-identical to the original baseline. [SVG fix](https://github.com/yyatsiuk/hearth/pull/23)
