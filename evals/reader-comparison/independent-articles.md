# Independent article extraction benchmark

On Scrapinghub's 181 archived articles, Hearth's F1 rose from **82.90% to 87.03%** after it removed related-story lists, site menus and SVG icon labels. Precision improved on 58 articles. None lost measured precision or recall. The number of articles with high recall (at least 95%) and low precision (below 50%) fell from **25 to 10**.

| Extractor | F1 | Precision | Recall | Exact article match |
| --- | ---: | ---: | ---: | ---: |
| Hearth, both fixes (`a6b1274`) | **87.03%** | **77.98%** | **98.46%** | 1.66% |
| Hearth, original baseline (`50087cd`) | 82.90% | 71.59% | 98.46% | 1.66% |
| Mozilla Readability.js 0.6.0 | 94.67% | 91.39% | 98.20% | 16.57% |
| Trafilatura 2.0.0 | 95.75% | 93.83% | 97.75% | 29.28% |
| html-text 0.7.0, whole-page text baseline | 66.49% | 49.95% | 99.42% | 0.00% |

The story-list change alone (`f1440d2`) reached 86.99% F1 and 77.91% precision. The combined run differed from that version on one article, where the SVG fix removed icon labels. This public corpus was also used to develop the story-list rule. [Story-list fix](https://github.com/yyatsiuk/hearth/pull/24) · [SVG fix](https://github.com/yyatsiuk/hearth/pull/23)

Hearth's separate offline regression suite gave the same scores on all 129 cases before and after both fixes. Eleven Markdown outputs changed. The same 104 of 108 expected-readable pages passed every check. Both revisions had the same two failures against the older accepted record, a timeout on Blind and missing passages on TechCrunch.

The benchmark publisher supplied the saved HTML, reference article bodies, rival predictions and scoring code. We generated Hearth's predictions from all 181 HTML files with Chrome for Testing 156.0.8078.4. The browser had JavaScript and networking disabled. Each page had its own context with a 1280×900 viewport. The archive supplied inline styles only. Hearth's production snapshot and extraction functions generated Markdown. We kept link labels and removed their destinations for comparison with plain article text. All 181 outputs were nonempty. The publisher's original scorer re-scored every system, including Hearth. No live site, login, search, or acquisition latency is measured here. [Pinned dataset and published outputs](https://github.com/scrapinghub/article-extraction-benchmark/tree/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010)

The scorer matches ordered four-word sequences and averages precision and recall across documents, then computes their harmonic mean for F1. Precision measures how much of the returned text belongs to the reference. Recall measures how much of the reference survives. Exact match requires the whole token sequence to agree. This makes extra sentences count even when nobody chose them as boilerplate markers in Hearth's own regression suite. The independent corpus evaluates article bodies only. Engineering docs, forum comments, code blocks and PDF layout have separate requirements. [Scorer](https://github.com/scrapinghub/article-extraction-benchmark/blob/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010/evaluate.py)

## Reproduce

Run the commands below from a Hearth checkout at `a6b1274` with its development dependencies installed. For the recorded browser version, pass its executable path to the exporter with `--chrome`. The default uses Playwright's installed Chromium. The final command runs the publisher's scorer. Keep the predictions outside Hearth's repository because they contain third-party article text.

```sh
dataset="$HOME/.hearth/evals/reader-comparison/scrapinghub-articles-4a3bc97"
mkdir -p "$(dirname "$dataset")"
git clone https://github.com/scrapinghub/article-extraction-benchmark.git "$dataset"
git -C "$dataset" checkout 4a3bc979f76c0df73cb95fe272e2fc1b96f9f010
uv run python evals/tools/article_benchmark.py "$dataset" \
  --version "$(git rev-parse --short=7 HEAD)" --out "$dataset/output/hearth-a6b1274.json"
(cd "$dataset" && python3 evaluate.py --n-bootstrap 100)
```

The original Hearth baseline used engine commit `50087cd`. Two complete offline runs produced byte-identical predictions on all 181 articles. The baseline export with version label `50087cd` had SHA-256 `4c1744b96a87c35b61ba0379bf46d480912043e3974d012fdc9952b366a259f9`.

The export for merged Hearth commit `a6b1274` contained 181 nonempty predictions and had SHA-256 `64762662114a95300cb38115dcad94edcff2810d84714a4cb6f8b2afa5a3cb3f`.

## SVG change in isolation

The archived RT article included the names of 47 icons defined in an inline SVG. At `71b4469`, ignoring definition-only SVGs shortened that extraction from 804 to 647 whitespace-delimited words. Four-word precision on that article rose from 29.00% to 34.82%. Recall held at 98.54%. The other 180 article bodies and all 129 Markdown outputs from the same Hearth offline captures were byte-identical to the original baseline. [SVG fix](https://github.com/yyatsiuk/hearth/pull/23)
