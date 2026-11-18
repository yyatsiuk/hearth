# Independent article extraction benchmark

On Scrapinghub's 181 archived articles, Hearth recovered most reference text and included more non-reference text than either article-focused reader. Hearth scored **82.9% F1**, Readability.js **94.7%**, and Trafilatura **95.8%**. On 25 pages, Hearth recovered at least 95% of the reference four-word sequences while fewer than half of the sequences it returned were in the reference.

| Extractor | F1 | Precision | Recall | Exact article match |
| --- | ---: | ---: | ---: | ---: |
| Hearth `50087cd` | 82.9% | 71.6% | 98.5% | 1.7% |
| Mozilla Readability.js 0.6.0 | 94.7% | 91.4% | 98.2% | 16.6% |
| Trafilatura 2.0.0 | 95.8% | 93.8% | 97.8% | 29.3% |
| html-text 0.7.0, whole-page text baseline | 66.5% | 50.0% | 99.4% | 0.0% |

The benchmark publisher supplied the saved HTML, reference article bodies, rival predictions and scoring code. We generated Hearth's predictions from all 181 HTML files with Chrome for Testing 156.0.8078.4. The browser had JavaScript and networking disabled. Each page had its own context with a 1280×900 viewport. The archive supplied inline styles only. Hearth's production snapshot and extraction functions generated Markdown. We kept link labels and removed their destinations for comparison with plain article text. All 181 outputs were nonempty. The publisher's original scorer re-scored every system, including Hearth. No live site, login, search, or acquisition latency is measured here. [Pinned dataset and published outputs](https://github.com/scrapinghub/article-extraction-benchmark/tree/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010)

The scorer matches ordered four-word sequences and averages precision and recall across documents, then computes their harmonic mean for F1. Precision measures how much of the returned text belongs to the reference. Recall measures how much of the reference survives. Exact match requires the whole token sequence to agree. This makes extra sentences count even when nobody chose them as boilerplate markers in Hearth's own regression suite. The independent corpus evaluates article bodies only. Engineering docs, forum comments, code blocks and PDF layout have separate requirements. [Scorer](https://github.com/scrapinghub/article-extraction-benchmark/blob/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010/evaluate.py)

## Reproduce

From the Hearth repository, with its development dependencies installed, use a local clone of the benchmark at the pinned revision. The final command runs the original evaluator in that clone. `--chrome` can select an existing Chrome executable. By default the exporter uses Playwright's installed Chromium. Keep the predictions outside Hearth's repository because they contain third-party article text.

```sh
dataset="$HOME/.hearth/evals/reader-comparison/scrapinghub-articles-4a3bc97"
git clone https://github.com/scrapinghub/article-extraction-benchmark.git "$dataset"
git -C "$dataset" checkout 4a3bc979f76c0df73cb95fe272e2fc1b96f9f010
uv run python evals/tools/article_benchmark.py "$dataset" \
  --version "$(git rev-parse --short HEAD)" --out "$dataset/output/hearth.json"
(cd "$dataset" && python3 evaluate.py --n-bootstrap 100)
```

The measured engine was the version at Hearth commit `50087cd`. The exporter was added in the benchmark pull request without changing that engine. Two complete offline runs produced byte-identical predictions on all 181 articles. The November 17 export, including the version label `50087cd`, had SHA-256 `4c1744b96a87c35b61ba0379bf46d480912043e3974d012fdc9952b366a259f9`.

## Follow-up on SVG icon labels

The archived RT article included the names of 47 icons defined in an inline SVG. Ignoring definition-only SVGs shortened the extraction from 804 to 647 whitespace-delimited words. Four-word precision on that article rose from 29.00% to 34.82%. Recall held at 98.54%. Across all 181 articles, F1 moved from 82.900% to 82.921%. The other 180 article bodies and all 129 Markdown outputs from the same Hearth offline captures were byte-identical to the baseline. The export command above reproduces this comparison when run at each revision.
