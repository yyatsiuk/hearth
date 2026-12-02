# Independent article extraction benchmark

On the 2026-11-19 build run with Google Chrome 158, Hearth scored **90.18% F1, 82.75% precision and 99.07% recall** on 181 archived articles. The [benchmark summary](../../docs/BENCHMARKS.md) reports this run.

In the earlier 2026-11-19 comparison with Playwright’s headless Chromium 151, removing text after named article bodies, suppressing repeated image lines and reading separate main regions raised precision from 80.06% to 82.36%, recall from 98.46% to 99.07% and F1 from 88.31% to 89.95%. Eighty pages gained precision. No page lost precision or recall. MacRumors' article and reader thread matched the earlier output byte for byte. GiveWell's two pages lost only their "Previous Post" and "Next Post" links. Both discussions were byte-identical.

| Extractor | F1 | Precision | Recall | Exact article match |
| --- | ---: | ---: | ---: | ---: |
| Hearth, 2026-11-19 later build, Google Chrome 158 | **90.18%** | **82.75%** | **99.07%** | 1.66% |
| Hearth, 2026-11-19 article tail, repeated image lines, separate main regions, Playwright headless Chromium 151 | 89.95% | 82.36% | 99.07% | 1.66% |
| Hearth, gallery captions and suggested posts (build of 2026-11-17) | 88.31% | 80.06% | 98.46% | 1.66% |
| Hearth, page title protection (build of 2026-11-17) | 87.79% | 79.20% | 98.46% | 1.66% |
| Hearth, publisher controls (build of 2026-11-17) | 87.78% | 79.19% | 98.46% | 1.66% |
| Hearth, story-list and SVG fixes (build of 2026-11-17) | 87.03% | 77.98% | 98.46% | 1.66% |
| Hearth, original baseline (build of 2026-11-17) | 82.90% | 71.59% | 98.46% | 1.66% |
| Mozilla Readability.js 0.6.0 | 94.67% | 91.39% | 98.20% | 16.57% |
| Trafilatura 2.0.0 | 95.75% | 93.83% | 97.75% | 29.28% |
| html-text 0.7.0, whole-page text baseline | 66.49% | 49.95% | 99.42% | 0.00% |

The story-list change alone (dropping lists of other stories and unmarked site menus around an article; a build of 2026-11-17) reached 86.99% F1 and 77.91% precision. The story-list and SVG run differed from that version on one article, where ignoring definition-only SVG icon sprites removed icon labels. This public corpus was also used to develop the story-list rule.

Hearth's separate offline regression suite gave the same scores on all 129 cases before and after both fixes. Eleven Markdown outputs changed. The same 104 of 108 expected-readable pages passed every check. Both revisions had the same two failures against the older accepted record, a timeout on Blind and missing passages on TechCrunch.

The benchmark publisher supplied the saved HTML, reference article bodies, rival predictions and scoring code. The 2026-11-17 runs generated Hearth's predictions from all 181 HTML files with Chrome for Testing 156.0.8078.4. The browser had JavaScript and networking disabled. Each page had its own context with a 1280×900 viewport. The archive supplied inline styles only. Hearth's production snapshot and extraction functions generated Markdown. We kept link labels and removed their destinations for comparison with plain article text. All 181 outputs were nonempty. The publisher's original scorer re-scored every system, including Hearth. No live site, login, search, or acquisition latency is measured here. [Pinned dataset and published outputs](https://github.com/scrapinghub/article-extraction-benchmark/tree/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010)

The scorer matches ordered four-word sequences and averages precision and recall across documents, then computes their harmonic mean for F1. Precision measures how much of the returned text belongs to the reference. Recall measures how much of the reference survives. Exact match requires the whole token sequence to agree. This makes extra sentences count even when nobody chose them as boilerplate markers in Hearth's own regression suite. The independent corpus evaluates article bodies only. Engineering docs, forum comments, code blocks and PDF layout have separate requirements. [Scorer](https://github.com/scrapinghub/article-extraction-benchmark/blob/4a3bc979f76c0df73cb95fe272e2fc1b96f9f010/evaluate.py)

## Where the extra text was, and what the 2026-11-19 changes removed

The 2026-11-19 comparison split the 181 pages once by SHA-256 of the item ID: the first 121 in that order are the development pages, the last 60 are held out. Only development pages were read and debugged. The held-out pages were scored once, for the table below. The comparison is with the earlier build of 2026-11-19 on `main`, whose 181 predictions are byte-identical to the gallery-captions build of 2026-11-17.

| Pages | Precision before → after | Recall before → after | F1 before → after |
| --- | ---: | ---: | ---: |
| Development, 121 | 80.08% → 83.05% | 98.13% → 99.04% | 88.19% → 90.35% |
| Held out, 60 | 80.02% → 80.97% | 99.13% → 99.13% | 88.55% → 89.13% |
| All 181 | 80.06% → 82.36% | 98.46% → 99.07% | 88.31% → 89.95% |

The held-out pages gained a third of what the development pages gained. The changes are cumulative in this table:

| Change | Development precision | Held-out precision | Pages changed, development / held out |
| --- | ---: | ---: | ---: |
| Before | 80.08% | 80.02% | |
| Remove what follows the named article body | 82.30% | 80.61% | 43 / 16 |
| Leave out image lines that repeat nearby text | 82.79% | 80.97% | 22 / 9 |
| Read both of two separate main regions | 83.05% | 80.97% | 1 / 0 |

The body rule applies on 71 of the 121 development pages and 30 of the 60 held-out pages. It removed 2,789 words from the development pages and 438 from the held-out pages: the held-out pages carry less text after their bodies. The separate-regions fix concerns one development page, digg.com, which had returned a story feed and none of the article (0% precision and recall, now 32% and 100%). No held-out page has two main regions.

### What the extra text was

For each development page, the words Hearth returned outside the matched four-word sequences were traced to the element they came from and grouped by kind. The grouping uses each element's tag, class, ID, role and `itemprop`, and its position before, inside or after the matched text. Then 191 groups on 74 pages were corrected by hand after reading every group of eight or more words on the first 43 pages and ten or more on the rest. Shorter groups keep their automatic label. Shares are of all 18,273 extra words and 19,234 unmatched four-word sequences. "Precision if removed" re-scores each development page without that kind's words.

| Kind | Pages | Extra words | Unmatched sequences | Precision if removed | Removed (2026-11-19) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Wrong region read (digg.com returned its feed, not the story) | 1 | 14.8% | 14.0% | 80.08% | 0 words, story now read |
| Related and recommended stories, next and previous links | 56 | 13.6% | 12.9% | 82.26% | 997 of 2,479 |
| Reader comments and comment forms, kept | 27 | 12.5% | 11.8% | 81.26% | 0 of 2,285 |
| Image captions and credits, kept | 64 | 9.7% | 10.0% | 81.68% | 44 of 1,770 |
| Image descriptions (`[Image: alt]`) | 69 | 8.5% | 8.7% | 81.52% | 485 of 1,555 |
| Unlabelled (short fragments, sidebar widgets, polls) | 87 | 7.6% | 8.0% | 81.60% | 310 of 1,393 |
| Dates, bylines, credit lines, kept | 86 | 4.8% | 4.6% | 81.15% | 78 of 869 |
| Newsletter, subscription, app and tip prompts | 35 | 4.7% | 4.5% | 80.86% | 259 of 856 |
| Author boxes (with some bylines labelled by class) | 62 | 4.7% | 4.4% | 80.76% | 268 of 850 |
| Headline, kept | 91 | 4.5% | 4.3% | 81.22% | 19 of 825 |
| Site footer | 17 | 3.5% | 3.2% | 80.73% | 504 of 634 |
| Seams of one to three words inside the article | 45 | 1.3% | 2.8% | 80.39% | 0 of 242 |
| Publisher "about" text and staff lists | 3 | 2.1% | 2.0% | 80.50% | 0 of 388 |
| Tags, topics and categories | 51 | 1.8% | 1.8% | 80.52% | 114 of 329 |
| Share, follow and print controls | 32 | 1.8% | 1.7% | 80.38% | 70 of 322 |
| Standfirst or summary, kept | 15 | 1.4% | 1.3% | 80.41% | 0 of 247 |
| Article text the reference omits (quoted statements) | 6 | 1.0% | 1.1% | 80.24% | 0 of 187 |
| Menus, breadcrumbs, language lists | 19 | 1.0% | 1.0% | 80.24% | 1 of 184 |
| Cookie, copyright and legal notices | 4 | 0.5% | 0.5% | 80.14% | 9 of 91 |
| Ads and sponsored links | 5 | 0.4% | 0.4% | 80.14% | 15 of 68 |

Removing every kind perfectly would reach 98.28% precision on the development pages. Keeping reader comments, the ceiling is 96.58%. Keeping everything Hearth keeps on purpose — comments, headline, captions, image descriptions, dates and bylines, standfirsts and other article text — the ceiling is 88.25%. Of the 19.9 missing points, then, about 8.2 are boilerplate, about 10 are text Hearth returns on purpose (1.7 of them comments), and 1.7 remain even with all extra text removed, mostly the digg.com page whose story was missing. This round gained 2.2 points from the text after named bodies, 0.5 from repeated image lines (counted as kept in the ceiling above) and 0.3 from the digg.com fix. The rest of the boilerplate is spread thinly: related-link lists inside the named body (kept on purpose by the story-list rule), story cards above the headline, promotions inside the text, author bios on pages that name no body, and press-release "about" paragraphs. About 300 extra words on 17 development pages sit in elements that a site's stylesheet hides (`d-none`, print-only headers, closed popovers). The archive serves no external stylesheets, so a live read would not return them.

### The three changes

- **After the named body.** A page that declares itself an article and names the container of its text (`itemprop="articleBody"`, `post-content`, `article-body`) has said where the article ends. On the development pages no reference text lay after that container. Hearth now removes what follows it: related stories, author boxes, tags, share rows, sign-up prompts and site footers. It keeps comments, notes and references, code, frames, the page's title and a paywall prompt. The named containers must hold two thirds of the page's running text. Snopes names an empty ad slot `post-body` between its paragraphs, and that slot says nothing about where the story ends.
- **Repeated image lines.** Without `images=true` an image becomes one `[Image: alt]` line. When the same words are within 150 words of the image, or an earlier image said them, the line is left out: a caption that repeats the alt, a lead photo whose alt is the headline, a car photo repeated five times. A linked image keeps its line, because the link leads to the picture.
- **Two separate main regions.** digg.com set `role=main` on its story and on the feed below it. The feed held 72% of the text and was read alone. When two main regions sit side by side, neither is taken as the main content, and both are read.

Hearth's offline suite of 129 cases kept every passage and structure check. The two cases that fail on `main`, a timeout on Blind and missing passages on TechCrunch, became one: the TechCrunch capture holds the Kubernetes story and the next infinite-scroll story, each in its own main region, and both are now read. Fourteen Markdown outputs changed; the list is below. GiveWell's pages lost their "Previous Post" and "Next Post" links, and their discussions and MacRumors' whole page were byte-identical.

| Case | Words before → after | What left |
| --- | ---: | --- |
| `article-cloudflare-pingora` | 2,314 → 2,275 | Tag row, social links and the subscription form after the post; an image line repeating the title |
| `article-devto-eventloop` | 1,204 → 1,147 | An advertisement after the post |
| `article-joel-test` | 3,666 → 3,606 | "About the author" bio after the article |
| `article-medium-airbnb` | 3,495 → 3,457 | Medium's banner, publication header, footer tags and site links (two separate main regions) |
| `article-uber-schemaless` | 3,048 → 3,005 | Four image lines repeating the author's name and figure captions |
| `i18n-ru-habr-gc` | 2,686 → 2,523 | Habr's salary promotion after the post; image lines repeating their captions |
| `math-ar5iv-attention` | 6,229 → 6,221 | Two repeats of the image line "Refer to caption" |
| `news-apnews-webb` | 2,618 → 2,020 | Nine image lines whose descriptions repeat the photo captions below them |
| `news-ars-buffer-overflow` | 8,420 → 8,410 | Listing-image credit and previous/next story links |
| `news-bbc-alphago` | 976 → 974 | One image line repeating its caption |
| `news-guardian-alphago` | 624 → 588 | "Explore more on these topics", the empty "Most viewed" list, an image line repeating its caption |
| `news-npr-alphago` | 642 → 602 | NPR's notice about payments for coverage, topic tags |
| `news-techcrunch-k8s` | 1,988 → 3,120 | Now reads the Kubernetes story; lost topics, the affiliate notice, an author bio and an ad image line |

Tried and not kept: leaving out an image line whose words appear anywhere on the page caught 0.1 points more on the development pages, but it also dropped linked images with their links (Wikipedia's figure links to their File: pages in `math-wiki-fourier`, flag links to countries in `long-wiki-ww2`). The first version of the body rule removed Substack's "Continue reading this post for free" paywall prompt after the post (`article-bytebytego-caching`), which tells a reader the text stops short; paywall blocks are now kept. Treating a single `<article>` element as the body was measured and not built: on the development pages with one `<article>`, 1,429 of the 1,857 extra words after it were reader comments.

## Gallery captions, suggested posts and comments

The comparison uses the page-title-protection build of 2026-11-17 as the baseline and the gallery-captions and suggested-posts build of 2026-11-17 for the new reader. We used the four named pages to develop and check these changes.

| Page | Precision, before → after | Recall, before → after | F1, before → after |
| --- | ---: | ---: | ---: |
| Chron | 46.57% → 66.49% | 100.00% → 100.00% | 63.55% → 79.88% |
| Mensagens | 18.53% → 84.47% | 100.00% → 100.00% | 31.26% → 91.58% |
| GiveWell | 5.05% → 5.05% | 100.00% → 100.00% | 9.62% → 9.62% |
| MacRumors | 15.87% → 15.87% | 98.89% → 98.89% | 27.36% → 27.36% |
| All 181 | 79.20% → 80.06% | 98.46% → 98.46% | 87.79% → 88.31% |

- Chron’s story about the U.S. providing Vietnam with a coast guard ship repeated the opening of its photo caption five times and the photographer credit four times. The new Markdown has one of each and retains the copyright notice. The page shrank from 550 to 386 words.
- Mensagens appended six complete posts after “Você pode gostar...”. Removing the suggestions brought the page from 739 to 167 words. The original post retained every reference passage measured by the scorer.
- GiveWell’s open thread (1,347 words) and MacRumors’ article and reader thread (1,645 words) matched their previous Markdown byte for byte, including link destinations. The publisher’s references cover the article bodies, which accounts for the low precision when discussions are included.

Six additional archived stories gained precision through the same gallery rule, including a second Chron article about new-car sales (63.24% to 76.40%). Across all 181 pages, the count below 50% precision with at least 95% recall fell from four to two. The two remaining pages are GiveWell and MacRumors.

In Hearth's separate 129-case offline suite, every Markdown output and score matched the baseline. Both revisions passed all checks on 104 of 108 expected-readable cases. The accepted-record comparison reported the same two earlier failures on Blind and TechCrunch.

## The ten low-precision articles after filtering publisher controls (2026-11-17)

Filtering publisher controls raised Hearth’s F1 from **87.03% to 87.78%** across Scrapinghub’s 181 archived articles. Precision rose from 77.98% to **79.19%**, with recall holding at 98.46%. Precision improved on 9 articles. No article lost measured precision or recall. The count with precision below 50% and recall of at least 95% fell from **10 to 4**.

These are the ten articles selected on the previous reader (the story-list and SVG build of 2026-11-17) using precision below 50% and recall of at least 95%. The same ten are scored before and after. Six had site-wide controls around the story. Two included substantive discussions, one repeated gallery captions, and one appended other posts in full.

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

The measurements used builds from 2026-11-17 and 2026-11-19 that are not included in this tree. The commands below reproduce the method on your chosen revision. Run them from a Hearth checkout with its development dependencies installed. For the recorded browser version, pass its executable path to the exporter with `--chrome`. The default uses Playwright's installed Chromium. The final command runs the publisher's scorer. Keep the predictions outside Hearth's repository because they contain third-party article text.

```sh
dataset="$HOME/.hearth/evals/reader-comparison/scrapinghub-articles-4a3bc97"
mkdir -p "$(dirname "$dataset")"
git clone https://github.com/scrapinghub/article-extraction-benchmark.git "$dataset"
git -C "$dataset" checkout 4a3bc979f76c0df73cb95fe272e2fc1b96f9f010
uv run python evals/tools/article_benchmark.py "$dataset" \
  --version "$(git rev-parse --short=7 HEAD)" --out "$dataset/output/hearth-$(git rev-parse --short=7 HEAD).json"
(cd "$dataset" && python3 evaluate.py --n-bootstrap 100)
```

The development and held-out pages of the 2026-11-19 article-tail round are the first 121 and the last 60 item IDs when sorted by the SHA-256 of the ID:

```sh
python3 -c 'import hashlib, json, sys; ids = sorted(json.load(open(sys.argv[1])), key=lambda i: hashlib.sha256(i.encode()).hexdigest()); print(json.dumps({"dev": ids[:121], "held": ids[121:]}))' "$dataset/ground-truth.json"
```

The original Hearth baseline used the first build of 2026-11-17. Two complete offline runs produced byte-identical predictions on all 181 articles. That baseline export had SHA-256 `4c1744b96a87c35b61ba0379bf46d480912043e3974d012fdc9952b366a259f9`.

The export for the story-list and SVG build of 2026-11-17 contained 181 nonempty predictions and had SHA-256 `64762662114a95300cb38115dcad94edcff2810d84714a4cb6f8b2afa5a3cb3f`.

The export for the publisher-controls build of 2026-11-17 contained 181 nonempty predictions and had SHA-256 `40539b95e7e54c41874ae5c7f85577efe6e5ca11cddfc5cfba7794fe140cbf24`.

The paired exports for the page-title-protection build and the gallery-captions and suggested-posts build of 2026-11-17 each contained 181 nonempty predictions. Their SHA-256 digests were `93e213f1356dc55d3d502d0d84304cb0cecb83dece54c7c5f3dd61796739734c` and `6c58abc0521c3fffc1e75454622d4f9cb3b267c8132a22f67c694701f34efaec`, respectively.

Chrome for Testing 156 was no longer installed for the 2026-11-19 article-tail round, so both of its exports used Playwright's headless shell, Chromium 151.0.7922.34. The earlier 2026-11-19 baseline export on that browser matched the gallery-captions build of 2026-11-17 on all 181 articles. The article-tail build of 2026-11-19 contained 181 nonempty predictions and had SHA-256 `f5d7b89744a8843e9d8c79e4ae1011cda86e24e36044db4602bd1a3ea3ec2dd9`. The publisher's scorer gave 0.899 ± 0.007 F1, 0.824 ± 0.011 precision and 0.991 ± 0.001 recall with 100 bootstrap samples.

Re-run on a later build of 2026-11-19 with the commands above, passing Google Chrome 158.0.8127.36 with `--chrome` (Playwright's headless shell was not installed for that checkout): 181 nonempty predictions, export SHA-256 `2bc4efd5a65b08063baa6e252697b74ae89b69a44a0d1cd54f4e6ec047752f49`. The publisher's scorer gave 90.18% F1, 82.75% precision, 99.07% recall and 1.66% exact article match (0.902 ± 0.007, 0.828 ± 0.011, 0.991 ± 0.002 with 100 bootstrap samples). Readability.js 0.6.0 and Trafilatura 2.0.0 scored as in the table above.

## SVG change in isolation

The archived RT article included the names of 47 icons defined in an inline SVG. On the SVG-fix build of 2026-11-17, recognizing definition-only SVG icon sprites (including sprites containing markup comments) shortened that extraction from 804 to 647 whitespace-delimited words. Four-word precision on that article rose from 29.00% to 34.82%. Recall held at 98.54%. The other 180 article bodies and all 129 Markdown outputs from the same Hearth offline captures were byte-identical to the original baseline.
