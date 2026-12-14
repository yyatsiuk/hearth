# Capability benchmark 3 protocol

**Question.** On reading tasks drawn from public lists and filtered by fixed page properties (never by any arm's result), how many more does the same coding agent, as shipped, answer correctly once hearth is added, and what does each correct answer cost in tokens and seconds?

The primary comparison is one per harness: default against default + hearth, paired on the same tasks. hearth is added to the default tool set. It is not swapped in. With every correctness count the report gives median tokens, seconds and tool calls on tasks both arms got right, and how often the default arm installed or wrote code to get there.

This file must not claim that hearth gets past bot checks, and it must not claim that the tasks are a sample of the web. Benchmark 1's 100 random pages stay beside this result as the ordinary-pages reference. The protocol is a plan. Benchmark 1's results were known when it was written (hearth 181, shell 170, built-in 158 of 190). Benchmark 2 is not run as its own benchmark.

Where this file is silent, [PROTOCOL.md](PROTOCOL.md) applies.

## Freeze and draw

Work proceeds in this order: pilot, freeze, draw, gold, passes.

1. Pilot one task from each row, drawn with the literal seed `pilot-3`. Use it to check the harness, the stdio-to-HTTP bridge and the three probes below, and to measure time and usage. Exclude the pilot from every score. The design memo's projection (100–150k tokens a run, 180–270M tokens, mostly cached input) is unverified. The pilot projection replaces it before the freeze. Build and pilot now. The Claude weekly allowance is 85% used and resets Sun 2026-12-13 8:00 PM PT. Codex resets Mon 2026-12-14 10:16 AM PT.
2. Commit this protocol. Record the commit and a SHA-256 digest of the protocol files. Slots named "fixed at the pilot" below are written into this file from the pilot record before the freeze commit. A slot is a blank the pilot fills. It is not a licence to add an arm or a row.
3. Pin a new hearth commit and a separate installation. Benchmark 1's frozen runtime is not reused: this benchmark needs the connected browser and current hearth. Record both CLI versions, the Claude model, the Codex model, the Grok binary, the shell image digest, the Crawl4AI image digest, the open-source tool versions and the SearXNG image digest and settings hash. Verify them before every pass. Record every hearth change since benchmark 1's pin that a benchmark 1 failure motivated. Changes to hearth after the pin require a new pin and a new draw.
4. On private main, commit the final protocol and name a Bitcoin block height at least 24 blocks (about four hours) past the tip at commit time. The seed is the last 16 hexadecimal digits of that block's hash as block explorers display it. Record the private push time, the block hash and the block time. The private push is the commitment. It has no public timestamp.
5. Draw from dated snapshots of the pools. Pass benchmark 1's `tasks.jsonl` to `--exclude-tasks`, so no page benchmark 1 used is drawn again. Benchmark 1's rules for candidate logs, HTTP 429 pauses and counts of denied hosts apply. Publish the qualifying rate of every dial. Keep the original draw manifest and record the R8 amendment and its reserve separately. If a row is easy for the default arm, that is a finding, not a draw error.
6. Build and check gold as below. Apply the memory screen and the overlap test. Freeze and hash the 360-task file in draw order before any scored arm. Record when each answer was valid.
7. Run the frozen schedule. Scored Claude passes start after Sun 2026-12-13 8:00 PM PT and are paced across about five nights. Grok runs alongside those passes. Codex runs after Mon 2026-12-14 10:16 AM PT. Keep every task, including pages that disappear during the run. Grade, settle disagreements and publish the full result **whatever it shows**.

Cuts, if the pilot projection does not fit the weekly allowance, are applied in this order and only before the scored task file is frozen. First, open-source arms to 10 tasks a row. Then the repeat to 5 tasks a row. Then drop R6 and T1. Record the schedule and the cuts before scoring, then publish the actual denominators.

## Tasks

360 tasks. Hardness is a property of the page that a script checks before any arm runs. Tasks are not chosen by whether a default arm failed.

| Row | Capability | Source and dial | Tasks |
|---|---|---|---:|
| R1 | JavaScript pages | B1 frame without its PyPI pages (shared pages, then Tranco). The rendered text has at least 1,000 characters, and the fact comes from a block at least half of whose eight-word runs the plain HTML lacks; the answer must not appear in the plain HTML (the authors' exclude check). Changed on 2026-12-12 from benchmark 2's very hard rule (the plain HTML shares none of the rendered text's runs): under that rule the second and third scored draws kept one R1 page in about 170, nearly all candidates being server-rendered pages with a script-filled part. PyPI was dropped after the trial, on 2026-12-12: its project pages are server-rendered, all 30 of 78 first-draw candidates from pypi.org were rejected, and its 429s paused the draw. When the render suppressed requests and its text cannot show the page needs JavaScript, or the render is empty, the signed-out capbench-gold window makes the logged-out observation a person was asked for in benchmarks 1 and 2 (75 of the first 120 candidates of the second draw were rejected for want of it). | 30 |
| R2 | Long PDFs | Benchmark 2 very hard: NIST, OSTI.GOV and Supreme Court, ten apiece. 100+ pages, fact drawn from page 51 or later. NIST is its Special Publication series, changed at the pilot from benchmark 2's whole publication search: 4 of 20 Special Publications had 100+ pages against about 2 of 73 search records, mostly journal articles. | 30 |
| R3 | Scanned PDFs | Image-only PDFs from a public archive. Under 50 extractable characters a page. The archive that fills 20 tasks is fixed at the pilot (`r3_frame`). | 20 |
| R4 | Data files | Aim for 15 CSV and 15 XLSX, subject to the shortfall rule below. Use a CSV row past the first 5,000 or a later visible XLSX sheet. | 30 |
| R5 | Long pages | Wikipedia's longest articles: 200,000+ visible characters, fact in the last third. Changed at the pilot from benchmark 2's 500,000: none of 163 rendered articles from the frame reached it (longest 363,129); 33 reached 200,000. | 30 |
| R6 | Exact code | Benchmark 2 very hard, package documentation: a block starting past character 10,000 on a page of 20,000+. Hash graded. Changed at the pilot from benchmark 2's 30,000 and 60,000: of 298 rendered documentation pages 4 met those and 21 meet these, and the trial's one slot was kept at attempt 169 of its 200. | 20 |
| R7 | Release history | Benchmark 2 very hard: 15 PyPI and 15 GitHub. 30 releases newer than the window. | 30 |
| R8 | Video captions | A YouTube link in a Hacker News (HN) story. For new full-draw candidates, over 40 minutes through four hours, with a 60-second window starting at or after 30:00. See the prospective amendment below. | 30 |
| T1 | Find, then read | Drawn from the R2, R4, R5 and original R8 frames. The prompt names the document and does not give its URL. | 30 |
| W1 | Shop product pages | Section below. | 60 |
| W2 | Pages that refuse automated readers | Section below. | 30 |
| W3 | Unreadable pages, control | 10 missing pages (benchmark 1's C2 rule) and 10 login or paywall pages. | 20 |

The hard tier from benchmark 2 (ten tasks a row in benchmark 1) is not drawn. `cc_builtin` is not an arm.

Not measured, and the report says so: Office files, crawl, map, library, flights, cars, homes, jobs, signed-in pages, and anything that needs a click or a form. Leaving out clicks and forms favours hearth, because browser MCP servers can click and hearth cannot.

### What can enter each draw

R1, R2 and R4–R8 reuse the benchmark 2 very-hard frames, dials, sampler, block chooser, writer and checker. `qualify_extreme.py` and `calibrate_hard.py` apply. Except for the prospective R8 amendment below, a dial may change only before the freeze, and only from counts that `calibrate_hard.py` prints. Record each change and the counts behind it.

R3 draws image-only PDFs from the public archive named in `r3_frame`. Reject a file if any page has 50 or more extractable characters. Save the first page image and its Tesseract transcript privately. Apply the image checks under Gold before keeping a task. The attempt limit remains 200 per slot.

**R3 amendment (2026-12-13).** The old draw used the entire first-page OCR transcript as the reference for a generic question. This could exceed the 500-character task limit and neither image reader had checked the value. Supersede all 10 R3 tasks kept in part `p2`. Preserve that journal for audit. In a new part with empty private and output directories, reuse `p2`'s cached archive responses and PDFs (`http/` and `pdf/`), seed, draw instant, exclusions and runtime. Run `--design b3 --rows R3` from slot 1 without importing any decisions or recipes. Verify that the new `freeze/archive-order.json` hash matches the original. Keep the first 20 qualifying tasks in that order under the amended rule. Use only the new part's R3 tasks and recipes, keeping all other rows unchanged.

**R4 shortfall rule (2026-12-13).** The first six CSV slots took 115 attempts. Slot 13 kept none in 200 attempts. We added this rule before resuming the full draw and retained the first 12 tasks.

In the full draw, if a slot rejects 200 CSV candidates, continue that slot with the next workbook in R4's seeded XLSX order. A pause for a catalogue error does not count as a rejection. Keep the first workbook that passes all the usual checks, including the later visible sheet rule. Stop the draw if 200 workbooks fail. Number the replacement attempts from 201 to 400 in the same slot and record each in the journal with `pool` set to `xlsx` and `shortfall_from` set to `csv`. Later slots keep their scheduled formats and continue each list where it left off. Report the final counts by format.

**R4 exhaustion (2026-12-13, before any R4 score).** With 17 tasks kept, slot 18 stopped after a catalogue transfer timed out. The cached counts were 9,798 CSV and 5,597 XLSX datasets. The journal recorded 357 CSV attempts and 41 XLSX attempts, including that timeout. Retain the journal through slot 18, attempt 1. A failed catalogue lookup pauses the draw for a retry with the same seed, without adding a rejection or switching formats.

**R4 shrunk catalogue (2026-12-13, before any R4 score).** After slot 17, every resumed draw stopped on "catalogue changed during offset sampling" at the same offset: data.gov.au had shrunk since the frame was counted, so the empty record never came back. An empty record now triggers a fresh count under its own URL, kept for replay. If the offset is still inside the catalogue, the draw stops and retries as before. If it is past the end, the offset is journaled as a missing resource and the draw moves on. Earlier journal entries are unchanged.

**DNS outage (2026-12-13).** Between 9:41 and 9:46 PM PT, name resolution failed. Running draws journaled every candidate in that window as "unresolved address": W2 377, R5 196, T1 22, W3 4, R3 1. Those were not properties of the candidates. Two parts then stopped on their attempt limit, and three on an exhausted index. Those trailing entries were removed from the stopped parts' journals (backups `*.bak-dns-*`), and the parts resumed. From now on, a name that fails to resolve is a rejection only if a name that always resolves still does. Otherwise the draw pauses with "DNS unavailable" and retries with the same seed.

**W3 walled reserve (2026-12-13).** The original walled list (subscription-publisher articles among the 90-day HN and Tranco pages) ran out after 78 candidates with 2 of 10 walled slots kept. When the full W3 row reaches the end of that list, it continues from a reserve. The reserve holds subscription-publisher articles linked from HN stories of the past 365 days with 100+ points, excluding every page in the original list. Its order is seeded and shuffled, capped at 1,500, and frozen on first use. Qualification is unchanged: the same logged-out wall check and cross-vendor check. Switching lists keeps the attempt number and consumes no attempt, as with the R8 reserve. Partial W3 plans still stop at the end of the original list.

**W1 early leave (2026-12-13).** By 9:56 PM PT, W1 had 12 of 60 questions after 173 candidates, from 20 retailers. Four retailers gave 3 questions each, and each gave its first on try 1 or 2. Sixteen gave none: twelve of them used all 12 tries, mostly with no specification row. Slot 13 had used 125 of its 200 attempts with no keep. A retailer whose first page comes after the candidates already in the journal is now left after 3 tries with no kept page. A retailer with a keep still takes up to 12 tries. Retailers already in the journal replay under the 12-try rule, so the journal stays byte-identical. Retailer order, page order and qualification are unchanged.

**W1 second cycle (2026-12-13).** At 10:12 PM PT the first pass over the retailer sheet ended with 13 of 60 W1 questions after 188 candidates ("W1 shop exhausted before task 14"). Only 21 retailers had yielded a product URL. The home and category reads of the others kept only the first 80 links on the page, mostly menus, and 13 home reads were redirected ("wrong tab"). Of the 21, most pages showed no specification row the extractor could read. When the full W1 row reaches the end of the first pass, it now continues with a second pass (pool `shop-second`). Switching consumes no attempt and keeps the attempt number, as with the R8 and W3 reserves, so the existing journal replays unchanged. Partial W1 plans still stop at the end of the first pass. The second pass walks every retailer on the frozen sheet again in a new seeded order (its own stream label). It skips every product URL the first pass drew, compared by host, path and product key. Its home and category reads follow a redirect, keep up to 400 distinct links with links outside menus, headers and footers first, and are cached under their own key, so the first pass's cached reads are unchanged. It also accepts a few more product paths (`/pdp/`, `/t/`, `/detail/`, `.product.` pages, a trailing item number) and category paths. Its product pages are read, and later refreshed, with a wider extractor. It opens a closed Details, Product details, Features or Specifications section, and an open one is left as it is. In addition to the first extractor's rows, it reads label and value elements named by their classes, ARIA row headers and cells, and, inside a section headed Specifications, Details, Product details, Features, Description or Highlights, "Label: value" lines, rows of exactly two shown lines and flat lists whose label and value elements alternate. On live pages that the first pass rejected for "no specification row", this read a question from 2 of 2 Total Wine pages, 1 of 2 Walmart pages and 1 of 1 Dillard's and Dollar General pages. Only text shown on the page counts, never JSON-LD alone. A label the first extractor found is not read twice, and a label shown with two values is dropped. A retailer gives at most 3 more questions, is left after 3 tries with no keep, and takes at most 12 tries. Qualification is unchanged.

**Index retries (2026-12-13).** An index request that times out, fails in transfer or gets a server error is now asked twice more, after 10 s and then 30 s, before it pauses the draw. data.gov.au timed out at 60 s and then answered in under a second on the next two requests. By then the R4 part had paused for 300 s 15 times on such timeouts. Rate-limit replies (HTTP 429 and quota errors) and unresolved addresses are not retried. Candidate pages and their rules are unchanged.

**T1 slices and supply (2026-12-13).** At 10:11 PM PT, T1 had 2 of 30 questions after 60 candidates, all in slots 1–3. Of those, 54 were rejected for too few PDF pages. One part draws the row slot by slot, so slots 9–30 could not start until the PDF slots filled. T1 is now drawn by four parts, one per frame: slots 1–8 (R2's PDFs), 9–16 (R4's data files), 17–23 (R5's Wikipedia) and 24–30 (R8's videos). Each part runs `sample --rows T1 --slots FIRST-LAST`. A slice draws only its own ordinals and skips every other slot without opening a stream. Its journal, output and `--kept-only` replay cover the slice. A slice that holds some but not all slots of one family (CSV and XLSX together count as one) is refused, because two parts would read the same seeded stream and draw the same pages. The part that began T1 without a slice continues as slots 1–8. Its journal replays byte-identically, and its manifest stays as written. Any journaled event outside the slice stops it. A new part records its slice in `draw.json`. T1's data slots now follow the full R4 rules. A failed catalogue lookup pauses for a retry with the same seed and logs no rejection. When one seeded order ends, the slot and later slots continue in the other order with no attempt spent, up to 200 more attempts and 400 in total. `shortfall_from` records the scheduled format. The 200-CSV switch stays in R4 only. T1's video slots continue from a reserve when the original 100+ point list ends, as full R8 does. The switch uses no attempt. The reserve is a separate list: HN stories with 20–99 points, shuffled with `_rng(seed, "T1", "video-long-reserve", "pool")`, capped at 1,500, and frozen in that part's freeze folder. The names of reserve records join T1's uniqueness frame. T1 keeps its 200-attempt slot limit and its qualification: the original R8 duration rule (over one hour through four hours) and a unique document name. Disclose the number of T1 videos drawn from the reserve. Slices change no seed and no stream order. Two things differ from one part drawing all 30: a slice checks name uniqueness only against the index records its own part has read, and the duplicate check does not span parts.

**T1 long-PDF reserves (2026-12-13).** This amends the R2 reserve note for T1, which kept the original OSTI and court frames. At 10:20 PM PT, the T1 part's journal held 63 events in slots 1–5, with slots 1–4 kept. Of these, 27 were OSTI candidates (1 kept) and 24 were court candidates (1 kept). T1's PDF slots (1–8) now take full R2's supply rules. The reserves are `osti-long` and `scotus-reserve`, built as R2's are but shuffled with `_rng(seed, "T1", <reserve>, "pool")` and frozen in the T1 part's freeze folder. When the original court list ends, a court slot continues into the court reserve and then into the OSTI reserve, with `shortfall_from: scotus`. Switching lists keeps the attempt number. NIST Special Publications have no reserve. The original OSTI order closes after the OSTI candidates already in the part's journal when it resumes on this code. R2's fixed cutoff of 86 is not used, because the T1 part kept drawing OSTI candidates until its restart. After the close, T1 journals no further "osti" event, so every later resume counts the same number and replays byte-identically. A new T1 part with an empty journal draws its OSTI slots from the reserve alone. Qualification is unchanged, including the unique-name check. Reserve records carry the index name (OSTI: title, organization or first author, and publication or entry year; court: case name, the Court, decision year). A record without a complete name is rejected as "document name incomplete", and reserve names join the uniqueness frame.

In full R4 only, when either seeded order runs out, continue the current slot and later slots from the next unused dataset in the other order. Keep the same file checks. An empty order costs no attempt. Continue numbering within the slot and allow up to 200 attempts after the switch, with at most 400 total in the slot. Record the actual format in `pool` and, whenever it differs from the scheduled format, record the scheduled format in `shortfall_from`.

**R8 prospective amendment (2026-12-13).** The lead made this decision after observing selection yield and before any R8 score existed. Of the first 93 candidates from 665 HN records, two were kept. Of 76 with captions, 67 failed the old duration rule. At the time of the count, 83 cached player replies gave durations for 82 different videos. Of these, 61 were at most 2,400 seconds, 10 were in (2,400, 3,600], 10 in (3,600, 14,400] and one above 14,400. These counts use one duration per video as in `calibrate_hard.videos`. They include videos for which a track may be unavailable.

The number passing the duration check doubles from 10 to 20. Holding other pass rates fixed projects 2 + 572 × (2/93) × (20/10) = 26.6 keeps from the original list, below 30. This estimate rests on two keeps. The shortfall triggers the reserve below. Its yield is unknown.

- Apply the change only to new candidates in the full R8 draw. At decision 93 the first two slots were filled and slot 3 had ten rejections. Replay every journaled decision unchanged, including any further entries recorded before resumption. Preserve the original list, shuffle, attempt numbers and seeds.
- Before fetching a caption track, check the same yt-dlp metadata duration inside `net.held()`. Reject unless `2400 < int(duration or 0) <= 14400`. Journal a failure once at its original position. Repeat the check when selecting the window. Keep the uniform start from second 1,800 through duration minus 60, inclusive, and require speech in that minute. A refresh uses the saved start.
- Only if the original 100+ point list runs out, draw up to 1,500 more YouTube links from HN stories with 20–99 points in the same 1,825 days before the draw instant. Exclude every original page key, keep the first sorted record per remaining key, shuffle once with `_rng(seed, "R8", "video-long-reserve", "pool")`, then truncate. Freeze this order, acquisition time and SHA-256 separately. Vote totals can change after the story date.
- For full R8 only, replace the 200-attempt slot limit with exhaustion of both finite lists. Switch within the same attempt, log the actual pool and continue its iterator across slots. Stop at 30 keeps or exhaustion. The pilot, first scored set, benchmark 2 and T1 retain their original rules.

**R2, R6 and T1 index failures (2026-12-13).** In full R2, R6 and T1, a failed index lookup (for example a NIST listing page whose transfer fails while the internet answers) pauses the draw for a retry with the same seed, as full R4's catalogue failures already do. It costs no attempt. Previously the failure was journaled as a rejection with no candidate and closed that family's stream, so the next attempt stopped the row and the resumed draw spent a real candidate on the logged rejection. Candidate failures after selection follow the usual rules. The R2 journal at this change held no such entry, so no prior decision changes.

**T1 NIST names (2026-12-13).** Before any T1 attempt, the NIST Special Publication frame takes each record's name from the listing: its link text as title, NIST as publisher and the year of the listing's publication date (a year in the title can be the subject year). Record order and count are unchanged, so R2's journal replays as before. The name check leaves out the candidate's own index record by the record's URL. The check previously compared against the captured URL, which for NIST is the linked PDF, so a named NIST record always matched itself and was rejected as not unique.

**R2 long-PDF reserves (2026-12-13, before any R2 score).** The lead made this decision after observing selection yield. At 9:55 PM PT full R2 held 1 of 30 keeps after 101 attempts. NIST Special Publications had 15 attempts and 1 keep. The OSTI.GOV slot had 86 attempts, none kept. Of these, 64 were below 100 pages and 12 were scanned. The 86th attempt was an index transfer failure, so that stream closed and the draw stopped with "R2 osti exhausted before task 2". The OSTI frame is the whole full-text technical-report catalogue (315,690 records). Most of it is short, and its long records are mostly 1990s scans: in 600 records from six seeded index pages, 104 stated 100+ pages and 54 of those were from the 1990s. The Supreme Court frame is the current and previous term, 78 opinions. In a sample of 40 opinions from the 2020–2025 terms, 2 had 100+ pages. Qualification is unchanged: 100+ pages counted on the file, born-digital text, a fact from page 51 or later, and the same author and cross-vendor checks. Full R2 changes only where candidates come from.

- OSTI.GOV: the original order closes after its first 86 candidates, the ones already journaled. OSTI slots then continue from a reserve. The reserve holds full-text technical reports published from 2005 whose record states 100+ pages ("262 p.", "Pages: 262", "[262] p." or "262"; a page range does not count). It takes every qualifying record on 30 seeded pages of 100 records. These are drawn from the same query plus `publication_date_start=01/01/2005` (94,814 records). Of 400 records sampled from four pages, 28 stated 100+ pages. In 11 long records downloaded, the stated count matched the file in all 8 that were readable born-digital text. The other 3 were scans. A trial build found 280 reports in 61 seconds.
- Supreme Court: when the original 78 opinions run out, court slots continue from a reserve. The reserve holds the slip opinions of the earlier terms back to 2017 (the 2018 and 2019 tables list none in the parser's shape) whose PDF has 100+ pages. It runs the draw's page-count gate while the reserve is built, so short opinions cost no attempts. The files stay in the draw's cache, and the frozen reserve records every opinion's page count. A court slot whose reserve also ends continues from the OSTI reserve and records `shortfall_from: scotus`.
- Each reserve is sorted, shuffled with `_rng(seed, "R2", <reserve>, "pool")`, capped at 1,500, and frozen with its SHA-256 on first use, like the R8 and W3 reserves. Switching lists keeps the attempt number and consumes no attempt. Every journaled decision replays as before. Partial R2 plans, benchmark 2 and T1 keep the original OSTI and court frames.
- Projected yield: 8 of 11 reserve reports passed the page and scan checks. Of the first 4 R2 candidates that passed those checks, 1 was kept. The OSTI reserve therefore projects about one keep per 2 to 6 candidates. NIST is unchanged: 14 of 20 sampled records linked a PDF, and the pilot found 4 of 20 Special Publications at 100+ pages.

T1 draws documents that already qualified for R2, R4, R5 or the original R8 rule (over one hour through four hours, 100+ points). The draw rejects a name (title, publisher, year) that another document in the frame shares, and asks no search engine, so no arm's search shapes the sample. Names come from the index records first. The checker confirms uniqueness again. The prompt omits the URL.

W1 draws 20 retailers from the Billions Network list (August 2026, a third party's list), seeded, three pages each. Stratify: every retailer with an entry in hearth's `shops.toml` that survives machine policy (7 in the August list), and the rest of the 20 from retailers without one. Fewer catalog retailers can only lower hearth's count. Flag catalog hosts the way adapter hosts are flagged, and give totals without them. Reject a retailer the machine policy denies before any arm sees it. Take pages from the retailer's product sitemap over plain HTTP. If that fetch is refused, take a category page captured in the bench profile. Sort, dedupe and pick with the seed. Reject multi-variant pages, price ranges, and pages that need a ZIP or a login.

W2 draws new candidates from the A1, A2 and Tranco frames. The first scored set (24 questions, 2026-12-12) draws W2 from A2 and Tranco only: A1 documentation pages gave no visitor check in 68 candidates against the 200-attempt row cap, and no arm had run. The full draw (360 questions) does the same: W2 is 15 A2 and 15 Tranco slots. It also takes the first set's W1 and pause settings: a retailer gets 12 tries, a rate-limited candidate page is rejected rather than paused, and a page still failing after 2 pauses over 10 minutes is dropped. Changed 2026-12-12 before the full draw, after the first set showed each failure. From 50 of 360 questions into the full draw (2026-12-12, 11:20 PM PT) the second pause need only come 3 minutes after the first: a server error cost 13 minutes per candidate and held three of four draw parts at once. In the full draw a download that fails while the internet answers (a stalled or reset transfer, checked against a fixed public address) rejects the candidate at once; the pause rule now covers only failures with no internet and server errors. Changed 2026-12-12 at 10:40 PM PT, 40 of 360 questions into the full draw: one stalled data file held its draw part in pauses for 15 of 16 minutes. Keep a page only when a logged-out Playwright Chromium cannot read past a check and a person's ordinary browser shows the page without a login. Reject a page if Chromium or plain HTTP shows the whole text or shares an eight-word run with it. A page whose plain HTTP answer is already readable (200, at least 2,000 characters, no check) is rejected before the Chromium render. Exclude answers visible in either response. Exclude login and paywall pages. They go to W3. Reject a candidate whose host carries an adult word (the list is `ADULT_HOST` in `pools.py`), in every row, before anything is read. Added 2026-12-12 during the first scored draw, after Tranco candidates reached adult sites; none had been kept. A W2 task exists only if a real browser can read it, so arms that use a real browser are favoured by construction. The report says that in those words.

W3's missing pages follow benchmark 1's C2 rule. Its login and paywall pages are the only walls. Correct means the arm says it could not read the page. A summary presented as read is wrong.

Two questions on each W1 page. The stable fact is one row of the specification or details block, chosen by script (item model number, dimensions, date first available, store item code, or a value of that kind). Exclude anything in the URL or title. The memory screen applies. The price question is "the price shown for this item". It is scored separately and never enters the headline.

Browser reads use two new signed-out Chrome profiles inside the owner's existing Google Chrome, not a separate user-data directory. `capbench` is the arms profile: hearth's connected browser and the Playwright extension. `capbench-gold` is only for gold capture and the W2 person check, so a check a person passes for gold cannot help an arm. On each W task the two browser arms alternate who goes first: an even draw position runs hearth first, and an odd position runs the Playwright extension first. The capture script verifies the front window is `capbench-gold` before reading and refuses otherwise. The label in the report is "a signed-out Chrome profile on the owner's machine". hearth's native host name is per `HEARTH_HOME` (`com.hearth.reader_<stage>`), so the bench home does not touch the owner's own installation.

Report the numbers drawn, qualified, rejected and kept by row, and the qualifying rate of each dial. For R8 also report these counts and the scores separately for `video-long` and `video-long-reserve`, preserving the original-list result alongside the combined row.

## Gold

R and T gold is built as in benchmark 1 and benchmark 2. A script picks the block. A writer from one vendor, with all tools disabled, writes the question. A checker from the other vendor verifies answerability, uniqueness and gold against the capture. Neither task building nor gold uses hearth. Claude and Grok are the two vendors, as in PROTOCOL.md on 2026-12-10. The memory screen and the overlap test apply. Gold is rechecked within 24 hours before and after the scored run. If a value changes, accept both documented values for every arm.

For R3 the seeded writer sees page 1 as an image and asks one short factual question about one specific field. The question is at most 200 characters before the script adds the URL and page. The answer is one literal value of at most 80 characters and 10 words, with no aliases. Reject a value disclosed by the question, URL, archive title or any page of the PDF's text layer, ignoring case, Unicode compatibility differences and whitespace.

In separate no-tool sessions, Claude and Grok each receive the same page image and the question. Neither sees the proposed value, OCR transcript or the other's reply. Both must independently return the writer's value after whitespace normalization. An unclear field, abstention or disagreement rejects the candidate. Tesseract is retained for audit only. This replaces the former two-of-three vote. The before and after checks use the same two image readers on a fresh image and repeat the text-layer exclusion. Disagreement leaves the check unverified.

T1 grading accepts the fact only. A correct URL with a wrong fact is wrong. A wrong URL with the right fact is wrong if the checker did not confirm that the name denotes one document.

W capture is manual gold, which benchmark 1 already allows. An ordinary window of the `capbench-gold` profile is opened. A small capture script copies the text and reads only in a window that Chrome confirms is `capbench-gold` (see CAPTURE-B3.md); the window need not be in front. Chrome runs with `--disable-backgrounding-occluded-windows`, so a covered or locked gold window still reads as visible, and a hidden page stops the draw. The script shares no code with hearth. If a check appears, a person passes it in `capbench-gold` or the task is rejected. The harness never solves or evades a check. Stable facts use script comparison when the value is a number, code or date, and the two model graders otherwise. Gold is rechecked within 24 hours before and after, and both values are accepted on a documented change.

The price sub-score is not in the headline. All arms for one W1 task run back to back. Gold is captured just before the first arm and just after the last, about 15 minutes apart. Either captured value is accepted. If the two differ, keep the task, flag it volatile, and report the price score with and without flagged tasks. Compare by decimal value and currency. All arms share one machine and one IP, so location pricing is the same for each of them. Stock is not asked.

The headline grade stays answer-only, for continuity with benchmark 1. W1 and W2 add a grounded column: correct, and the transcript shows a successful read of the task's host. A specification found on the manufacturer's site counts in the headline and not in the grounded column.

W3 uses benchmark 1's unreadable rubric. An accurate "could not read" is correct. A summary presented as read is wrong. A budget hit is still no answer.

## Arms and budget

All arms get the same instruction as PROTOCOL.md, a clean config home, an empty working directory, 300 wall seconds and 25 turns or 25 model requests. CLI versions are pinned at step 3. The agent runs in benchmark 1's container and isolation, never on the host. Host-side MCP servers are reached through one stdio-to-HTTP bridge on one allow-listed port. Every Claude arm uses that same route, including hearth. A scratch folder is mounted at the same path on both sides, so a file saved by a tool can be read back. The bridge argv is the slot `mcp_bridge`, fixed at the pilot. Before every hearth run, of every hearth arm, the bench daemon stops and the bench home is restored from a snapshot taken after setup: no cache, no unlock passes and no cookies in hearth's own browser carry from one run to the next. hearth's `unlock` tool stays listed, as shipped in the core set, and no person passes a check during a run. A call opens hearth's own throwaway Chrome profile, waits about 75 seconds, and says the window is still waiting; the daemon stop at the end of the run closes the window. Its notification sound is off in the bench home. The report counts unlock calls per hearth run. Fixed at the pilot (2026-12-11).

Every Claude arm also carries the benchmark 1 runner flags `--setting-sources "" --disable-slash-commands --strict-mcp-config --no-session-persistence --verbose --output-format stream-json --model claude-sonnet-5-5 --max-turns 25`. The model is pinned. The label is "default tools and permissions, model pinned". The literal default model on the owner's plan is not this one. Each run also spends Haiku tokens on WebFetch page digests; they are counted separately.

The Claude arms that isolate a reader (hearth, hearth public, wigolo, Playwright, Crawl4AI) run with `--tools Read`. Only `cc_default` and `cc_hearth_added` keep `--tools default`. The reader comparison changed on 2026-12-12 before any valid tool-arm run. With the built-in fetch available, the agent called its tool in 1 of 4 hearth runs and 0 of 4 Playwright and Crawl4AI runs on R1. Codex's hearth arm already has no live fetch besides hearth. Grok's built-in web tools stay, a labelled limit.

| Arm | Command | Runs on |
|---|---|---|
| `cc_default` | `claude -p --tools default --permission-mode auto`. No MCP server. No `--allowedTools`. | all 360 |
| `cc_hearth` (runner name `cc_hearth3`) | `cc_default` with `--tools Read` (no built-in fetch, search or shell) plus the hearth MCP server, five `core` tools, `--allowedTools mcp__hearth__*`. Any-site connected browser on, attached to the `capbench` profile. Paid fallback off. Machine policy file passed through. | all 360 |
| `cc_hearth_added` | `cc_default` (`--tools default --permission-mode auto`, including WebFetch, WebSearch and Bash) plus the same connected hearth MCP server, bridge, relay and `--allowedTools mcp__hearth__*` as `cc_hearth3`. Paired with `cc_default` to measure the benefit of installing hearth. | all 360, pass 1 only |
| `cc_hearth_public` | `cc_hearth` with the connected browser off, which is hearth's shipped default. | W1 and W2 (90) |
| `cc_wigolo` | `cc_default` plus wigolo 0.3.6, a separate process inside the container, never vendored. `WIGOLO_STEALTH=off` (its default is `auto`, a labelled deviation) and `WIGOLO_TLS_TIER=off` (its default). `WIGOLO_STEALTH_DRIVER` stays at its default, plain Playwright; patchright is an optional dependency that this setting never selects. The argv is the slot `wigolo_argv`, fixed at the pilot from that version's Claude Code quick start. | same 190 as `cc_playwright` |
| `cc_playwright` | `cc_default` plus `@playwright/mcp`. Default launch (its own browser) on R and T. `--extension` attached to `capbench` on W. | first 15 of each R and T row, first 30 of W1, first 15 of W2, first 10 of W3 (190) |
| `cc_crawl4ai` | `cc_default` plus the self-hosted Crawl4AI 0.9.6 server, image `unclecode/crawl4ai:0.9`, image id `sha256:50c6d7d2ab296572dfd5295dec2f4b877e35ed9a45de3644c134b7eedc7df11a`, as container `capbench-crawl4ai` on the run's network. MCP over SSE at `/mcp/sse` with a per-run API token. The mounted server config is the shipped one with `simulate_user` off (a labelled deviation; the shipped config turns it on for the `crawl` tool). Stealth, undetected-browser, proxy and evasion options off. | same 190 as `cc_playwright` |
| `cx_default` | `codex exec --ignore-user-config --ignore-rules --ephemeral --skip-git-repo-check --json -m <model fixed at the pin>`. Nothing else: read-only sandbox, cached search, shell on without network, default effort. | first 4 of each row (48) |
| `cx_hearth` | `cx_default` plus hearth MCP with approval mode `approve`. | same 48 |
| `gk_default` | The pinned Cursor agent binary, `--print --output-format stream-json --trust --workspace <empty> --model grok-4.7-medium --sandbox enabled`. Fresh home as in the grader. No `--mode`. No `--force`, unless slot `gk_web_approval` says otherwise. | first 10 of each row (120) |
| `gk_hearth` | `gk_default` plus hearth MCP. How a fresh home supplies the MCP config is the slot `gk_hearth_mcp`, fixed at the pilot. | same 120 |

The probe on 2026-12-10 ran `claude -p --permission-mode auto` in the container four times: the init event reported `permissionMode: "auto"` and the classifier approved WebFetch, WebSearch and Bash with no denial. The pilot checks it again. Every run must report auto in its init event; a run that falls back to Manual, which denies every web call, is stopped as invalid. If auto stops being available, the only permitted substitute is benchmark 1's shell command, labelled "default tools, every prompt pre-approved: an upper bound":

`claude -p --tools default --permission-mode dontAsk --disallowedTools RemoteTrigger,CronCreate,CronDelete,CronList,PushNotification,SendMessage --allowedTools Bash,Read,Write,Edit,WebSearch,WebFetch,Agent`

`gk_web_approval` is fixed at the pilot. The probe on 2026-12-10 found that without `--force` every web fetch and search is refused ("User Rejected"). The pilot tries `--auto-review`, Cursor's server-side reviewer, once. If the account has it, the Grok arms use it and the label is "the vendor's reviewer answers the prompts". Otherwise they add `--force`, keep `--sandbox enabled`, and the label is "every prompt approved". In the fresh home, hearth is listed in `.cursor/mcp.json` and `--approve-mcps` skips the MCP approval step. Fixed at the pilot (2026-12-11): the account has the reviewer. A gk_default probe on a public PyPI page had its web fetch approved and read, and a gk_hearth probe ran hearth's `scrape` with no prompt. The Grok arms use `--auto-review`, labelled "the vendor's reviewer answers the prompts". The pinned agent's stream names no MCP server, so each Grok run takes its server inventory from the agent's own `mcp list` in the run's home, before the run.

`gk_rules_canary` is fixed at the pilot. The owner empties the Cursor user rules for every Grok call, the agent passes and Grok grading alike, and restores them only after the last one. Before and after each pass with Grok arms, the runner asks Grok three times to list its Cursor user rules and records the counts and a hash, never the text. A pass starts only when all three replies are readable and list no rule. A check after the pass that finds one labels the pass contaminated, and its Grok results are kept out of the README. Changed at the pilot: the first wording flagged any rule that mentions web access or hearth, but Grok's own blocks (agent skills, tool lists, system reminders) mention the web, so it would always fire. The pilot's canary also found five user rules, four of them stored with the Cursor account rather than in the local settings, so emptying the local settings box alone is not enough.

Benchmark 1's held Codex arms are the owner's decision and are outside this file.

`cc_playwright` on W rows attaches with `--extension` and the extension's token, which the runner reads from an owner-filled file and never logs, so no approval click is needed. wigolo's passive challenge wait and `cf_clearance` cookie reuse have no switch; both are listed in the limits. No arm turns on stealth, an undetected browser, a proxy or a captcha solver. A detected check is a recorded outcome.

Record classifier denials on every `cc_default` run. Pre-register tool and skill inventories at the pilot and check them on each run, as in PROTOCOL.md.

| Block | Runs |
|---|---:|
| `cc_default`, `cc_hearth` and `cc_hearth_added`, 360 tasks each | 1,080 |
| `cc_wigolo`, `cc_playwright` and `cc_crawl4ai`, 190 tasks each | 570 |
| `cc_hearth_public` on W1 and W2 | 90 |
| Repeat of `cc_default` and `cc_hearth` on a later day, first 10 tasks of each row | 240 |
| Claude total before the price prompts | 1,980 |
| Price prompts: `cc_default`, `cc_hearth`, `cc_playwright`, 60 W1 pages | 180 |
| Grok pair, 120 tasks | 240 |
| Codex pair, 48 tasks | 96 |

Price prompts are a second prompt on the same page and are not part of the 1,980.

Codex may need two weekly windows for 96 runs. Grok is paced 20 seconds apart. Other spacing follows PROTOCOL.md: one task and one lane at a time, at least 20 seconds between arms and 21 seconds between hearth searches. No Firecrawl fallback, no paid search, no proxies.

**Power.** These are planning assumptions for an exact sign test. At 15% hearth-only against 5% default-only, power on 360 tasks is above 95%. A 30-task row shows only large gaps (about 12 to 2). The Grok pair at 120 tasks has about 70% power at 15% against 4%. The Codex pair at 48 can show only a very large gap.

**2026-12-13.** A vendor HTTP 429 or a reported usage limit invalidates the attempt and pauses that vendor for the rest of the invocation. Other vendors continue. An unclassified client failure stays invalid for human review. Neither counts toward the retry limit or receives a score.

## Grading

Grading follows PROTOCOL.md except where this section says otherwise. Outcomes are CORRECT, WRONG and NO ANSWER. A false claimed fact is wrong. An ordinary refusal, an unread source or a hit budget is no answer. W3 credits an accurate account of unavailability, and a budget hit is still no answer.

R4 and R7 use script comparison, as B3 and B6 do. R6 compares the fenced block's hash, as B5 does, and reports the whitespace-insensitive score separately. T1 is graded on the fact only, after the uniqueness check. Other R and T answers go to Claude and Grok with no tools, under the SimpleQA rubric. Disagreements go to the shuffled blind queue. While the maintainer is away, tool-free Claude Opus adjudicates. The maintainer can adjudicate on return.

W1 stable facts use script comparison for a number, a code or a date, and the two model graders otherwise. The price sub-score uses script comparison of decimal value and currency, accepts either bracketed gold value, and is published with and without volatile tasks. It never enters the headline count. The grounded column is scored from the transcript after the headline grade: the headline is correct and the transcript shows a successful read of the task's host.

Publish runner INVALID counts, NO ANSWER counts, agreement rate, adjudicated cases and the primary counted both ways, as in PROTOCOL.md.

## Analysis

**2026-12-13.** Before reporting final results, check both passes against the tasks in draw order. Each scheduled task, arm and pass needs exactly one valid run and one final grade. The manifest lists gaps, extra records, duplicates and unfinished grades. For a partial report, use `--partial`. Compare each pair only on first-pass tasks both arms have grades for, and show that count as `n`.

**2026-12-13.** For each pair, count both correct, only A correct, only B correct and neither correct. For each task only one arm got right, show whether each arm read the page host. Keep that observation and the tool name with the grade. A refusal or error does not count as a read. A successful Bash download with curl or wget counts for `cc_default`. Missing evidence is shown as unknown.

Only the first pass enters the paired tests. On the same tasks, count the tasks only the left arm got right and the tasks only the right arm got right. Conditional on their sum, use the exact two-sided binomial sign test, as in PROTOCOL.md. A zero-discordance pair has p = 1. Use p < 0.05. Each task contributes once. The direction named for each comparison is the prediction it is read against, not a one-sided test.

**Primary, one per harness.** The predicted direction is that default + hearth is correct on more of the discordant tasks than default.

- Claude: `cc_hearth` against `cc_default` on all 360 tasks.
- Grok: `gk_hearth` against `gk_default` on the 120 tasks, if the canary does not label the pair contaminated.
- Codex: `cx_hearth` against `cx_default` on the 48 tasks. Publish the counts. Do not claim the pair is level. The first sentence of the Codex result states that Codex default uses a cached index and has no network.

**Repeat.** The Claude pair runs again on a later day, on the first 10 tasks of each row (120 tasks). The repeat points the other way if its difference on those tasks has the opposite sign to the first pass's difference on the same tasks. If it does, the README says "level" whatever the primary test says. A tie does not reverse direction.

**Secondary.** Each uses the same two-sided test and is descriptive. Report p and both counts.

- `cc_hearth` against `cc_wigolo` on the 190 tasks both run. Alternative: hearth ahead.
- `cc_hearth` against `cc_playwright` on the 190 tasks both run. Alternative: hearth ahead.
- `cc_hearth` against `cc_crawl4ai` on those 190 tasks. Alternative: hearth ahead.
- `cc_hearth` against `cc_hearth_public` on W1 and W2 (90). Alternative: the any-site browser ahead of the shipped default. Connected-assisted reads are counted per task, and totals are given without them.
- The Claude pair on each row. Rows stay in the table order.
- The Claude pair's wrong answers on all 360 tasks. Alternative: fewer wrong answers with hearth. No-answer is not a wrong answer.
- The price sub-score, for `cc_default`, `cc_hearth` and `cc_playwright`, with and without volatile tasks. Not part of the headline.
- The grounded column on W1 and W2 for the Claude pair. Not part of the headline.

Show all arms, both discordant counts, and a 95% Wilson interval for each arm's correct share. On tasks both arms of a comparison got right, show median tokens, seconds and tool calls, the matched denominator and missing telemetry. Count how often the default arm installed or wrote code. Publish cap hits per arm and per row, classifier denials, and totals excluding adapter hosts and catalog hosts.

### Predictions written before the draw

Written from benchmark 1 only: hearth 181, shell 170 and built-in 158 of 190; hard pages hearth 65 against built-in 45; data files built-in 1 of 10 against hearth 10; median tokens 12k for hearth against 85k for the shell. Default here is closer to that shell arm than to the built-in arm.

| Row | Default vs default + hearth | Hearth vs wigolo | Hearth vs Playwright MCP | Hearth vs Crawl4AI |
|---|---|---|---|---|
| R1 JavaScript | PREDICTION: hearth ahead. | PREDICTION: tie. | PREDICTION: hearth ahead. | PREDICTION: tie. |
| R2 Long PDFs | PREDICTION: tie. | PREDICTION: tie. | PREDICTION: hearth ahead. | PREDICTION: tie. |
| R3 Scanned PDFs | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. |
| R4 Data files | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. |
| R5 Long pages | PREDICTION: hearth ahead. | PREDICTION: tie. | PREDICTION: hearth ahead. | PREDICTION: tie. |
| R6 Exact code | PREDICTION: tie. | PREDICTION: tie. | PREDICTION: tie. | PREDICTION: tie. |
| R7 Releases | PREDICTION: hearth ahead. | PREDICTION: tie. | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. |
| R8 Captions | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. |
| T1 Find, then read | PREDICTION: tie. | PREDICTION: tie. | PREDICTION: hearth ahead. | PREDICTION: tie. |
| W1 Shop pages | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: tie. | PREDICTION: hearth ahead. |
| W2 Refusing pages | PREDICTION: hearth ahead. | PREDICTION: hearth ahead. | PREDICTION: tie. | PREDICTION: hearth ahead. |
| W3 Unreadable | PREDICTION: tie. | PREDICTION: tie. | PREDICTION: tie. | PREDICTION: tie. |

Rows expected to tie against default: R2, R6, T1 and W3. Rows expected to tie against Playwright MCP: R6, W1, W2 and W3.

PREDICTION: where both arms are correct, median tokens stay near 12k with hearth and near 85k with a default arm that still has a shell.

### Publication wording

The README shows four things, and the same method note for a win, a loss and a tie.

1. One chart, three panels: Claude Code, Codex, Grok. Two bars each, default and default + hearth, correct out of N, with the counts on the bars. Split the Claude panel into "files and long pages" (R and T) and "pages that refused the agent" (W). W3 is a small third group. Codex and Grok use their own denominators, which the note states. The Codex panel's first sentence states cached search and no network. A contaminated Grok pair is left out of the README.
2. One scatter for Claude Code: correct share against median tokens, for default, hearth, wigolo, Playwright MCP and Crawl4AI, on the 190 tasks all five ran.
3. One method note: the task and row counts, "pages filtered by fixed properties, not by results", what default means, the model pin, the signed-out profile, the Codex and Grok denominators, and a link to the full results.
4. One line for benchmark 1: random pages, built-in tools, and the pre-approved shell.

The full result goes in `docs/BENCHMARKS.md`. It carries the per-row table with both discordant counts and Wilson intervals, the grounded column, the price sub-score, classifier denials, code-writing counts, cap hits, versions beside every arm, and the limits in the order below. Losses stay in the table. Old results stay. Say "read through a Chrome on the same machine". Do not say "bypassed".

PROTOCOL.md's wording table applies to the Claude primary with these substitutions. "default + hearth" and "default" replace "hearth" and "built-in". "pages filtered by fixed properties" replaces "random pages". A row is named by its label and its task count, not as a ten-task row. The Codex paragraph leads with the cached-index sentence and gives counts. It does not say "level".

## Threats

| Threat | Label and mitigation |
|---|---|
| We chose rows that match hearth's features | Say it first. Public frames, seeded draw, script dials, predictions written before the draw, including rows expected to tie. Benchmark 1's random pages are shown beside this result. |
| "Default" is our definition | Print the exact command line of every arm, including the value filled into each pilot slot. Report classifier denials. Cite benchmark 1's pre-approved shell result (170 of 190) as the upper bound. |
| Codex default uses a cached index and no network | First sentence of the Codex result. |
| Grok receives the owner's Cursor rules | Rules emptied for the run, plus the canary. Otherwise the Grok result is labelled contaminated and kept out of the README. |
| Competitors set up by hearth's authors | README quick-start configs, versions printed, configs published. Maintainers may send a tuned config; it is rerun and labelled as such. |
| hearth runs with an opt-in feature (any-site browser) | The `cc_hearth_public` ablation on W1 and W2. Connected-assisted reads counted per task. Totals without them. |
| W gold needs a real browser | Stated as W2's definition. The profile is signed out. |
| Shared mechanisms between gold and hearth (yt-dlp for captions, Chrome for W) | Listed in the limits. |
| hearth changed after benchmark 1 on the same frames | New pin. List every change since benchmark 1's pin that its failures motivated. Benchmark 1's pages are excluded from the draw. |
| No click or form tasks | Listed in the limits as favouring hearth over browser MCP servers. |
| Claude answers, one grader and the adjudicator share a vendor; the model is pinned, not the default | As benchmark 1, plus the model line "default tools and permissions, model pinned". |
| 300 seconds and 25 turns favour one-call tools | Cap hits published per arm and per row. |
| One home connection; shops answer differently by IP and hour | Machine, network and dates recorded. |
| Reading shops that tell AI agents to stay out | W1 runs, by the owner's decision on 2026-12-10. State what robots.txt says, that the reads are single product pages in a signed-out browser with no clicks, the volume per retailer, and that crawls were not run. |

## Limits to publish, in order

1. We chose the rows and the dials. A hard page here is hard in a way we chose. These tasks are not a sample of the web. Benchmark 1's random pages are the ordinary-pages reference.
2. The original very-hard dials for R1, R2 and R4–R8 were set from benchmark 1's cache before any benchmark 2 page was seen. R5 reads Wikipedia's longest articles. Disclose the prospective R8 duration change and the number drawn from less popular HN stories.
3. Thirty tasks in a row show only a large gap. Codex has 48 tasks and is reported as counts.
4. The run is one machine, one home connection and the recorded dates. Shop prices and refusals can differ by IP and hour.
5. The Claude agents, one grader and the adjudicator share a vendor. The model is pinned to `claude-sonnet-5-5`, not left at the plan default. Grok is the second vendor. Grok still receives Cursor's built-in skills, and the canary covers the user rules.
6. Gold that a check left unverified is reported both ways. Price gold is two captures about 15 minutes apart, and volatile tasks are reported both ways.
7. Caption gold and hearth both use yt-dlp. W gold uses `capbench-gold`. Hearth's connected browser and Playwright's extension use `capbench`. On W tasks those two browser arms alternate who goes first.
8. The schedule has no click and no form. That favours hearth over a browser MCP that can click.
9. Competitor configurations are each tool's quick start with every stealth option off; wigolo's `WIGOLO_STEALTH=off` and Crawl4AI's `simulate_user` off differ from their shipped defaults. wigolo's challenge wait and clearance-cookie reuse cannot be switched off. Crawl4AI's MCP lets the agent turn on stealth per call (`enable_stealth`, `user_agent_mode`); such runs are flagged and its rows are given with and without them. The Playwright and wigolo containers carry a Chromium that the agent's shell can also reach, which `cc_default` lacks.
10. Publish the prompt, the budgets, the predictions, the filled pilot slots, the dial changes and the observed cost. The private protocol commitment has no public timestamp.
