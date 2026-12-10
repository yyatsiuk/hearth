# Capability benchmark protocol

**Question.** On pages drawn from two public lists, does Claude Code answer more questions correctly with hearth than with its built-in web tools? This is the one primary comparison. The Codex comparison, network-shell arm and seven capability rows explain where the result holds. The protocol is a plan. No pilot or scored results accompany it.

## Freeze and draw

1. Commit this protocol, the sampler and rejection rules, the prompt, grading rules, analysis and wording table. Record the commit and a SHA-256 digest of the protocol files.
2. Pin the hearth commit, its separate installation, both CLI versions, both model names, Codex reasoning effort and the shell image digest. Record the dedicated SearXNG image digest and settings hash in pin.json. Verify both before every pass. Changes to hearth after this point require a new pin and draw.
3. Pilot twelve tasks from a separate draw using the literal seed `pilot`. Use this draw to check the harness, compare live and cached Codex search and measure time and usage. Exclude the pilot from every score. Record the projection for the final report. Once the harness and freeze checks pass, proceed under the standing run authorization. Consult Fable if a design question blocks progress. A product bug waits until publication or restarts the freeze at step 2.
4. On private main, commit the final protocol and name a Bitcoin block height at least 24 blocks (about four hours) past the tip at commit time. Before the freeze this was about one day; any block mined after the push leaves the seed unknown when the rules are committed. **Block height: 979215.** **Hearth source tree: 7e424b585a5637fc039f2918fa49a981c5f71bdc.** This is the Git tree of the pinned commit. The commit ID itself is kept in the private pin record, because tracked files may not name commits. Record the private push time, block hash and block time. The seed is the last 16 hexadecimal digits of that block’s hash as block explorers display it. Amended before the named block was mined: the first freeze (block 979215) named the first 16 digits, which are zeroes at current difficulty. The repository’s private push time is the commitment. It has no public timestamp.
5. Draw from dated snapshots of the pools. Retain the input lists, ordering, timestamps and checksums needed for a replay. Log each candidate, the draw order and the reason for acceptance or rejection. Publish only a count for denied hosts and private-panel overlaps. Never expose their identities. Amended during the scored draw, after the named block was mined: a candidate page that answers HTTP 429 counts as its own failed download (pause, retry, reject after four pauses over 30 minutes), and a stored 429 render is never replayed. The draw had stalled on one such page; no kept task changed. Amended again during the scored draw: a candidate video whose machine-translated English caption track answers HTTP 429 counts the same way, because YouTube refuses such tracks while it serves original tracks (yt-dlp issue 13831). B7 had stalled on one such video for over an hour; no kept task changed. A 429 on an original caption track still pauses the draw without counting.
6. Build and check gold independently. Apply the memory screen and overlap test. Freeze and hash the final task file in draw order before running any scored arm. Record when each answer was valid. Scored task file, drawn from block 979215 and finished 2026-12-08 23:36:48Z: 190 tasks in draw order, sha256 `00630519f9cf3d13c69dd583332bb039b92b494b107378024720db045b7a0670`, zero overlaps with the private panels. Committed before any scored answer.
7. Run the complete frozen schedule. Keep every task, including pages that disappear during the run. Grade, resolve disagreements and publish the full result **whatever it shows**. Publish corrections as a change log, and re-score all arms against a corrected gold value.

## Tasks

The planned first pass has 190 tasks. The first 100 are drawn without screening for page type. A1 and A2 are different populations. Report their counts individually and show the combined sample first. Neither list represents the web as a whole.

| Row | Draw and qualification | Question |
|---|---|---|
| A1 · Documentation (50) | Draw from the 1,000 most-downloaded PyPI packages at the seed. Follow the Documentation link in its PyPI record, falling back to Homepage. Choose a same-site link at random. On GitHub, stay within the package repository. | A fact in a random visible block. |
| A2 · Shared links (50) | Draw an external Hacker News story URL as posted. It must have at least 200 points and have been submitted in the 90 days before the seed. | Same as A1. |
| B1 · JavaScript (10) | Screen up to 1,500 additional A1/A2 draws. Then use Tranco’s top 5,000 homepages if needed. First require HTTP 200 and non-challenge HTML in the plain fetch using a browser user agent. Require at least 1,000 browser-visible characters. Fewer than 20% of its eight-word runs may occur in the plain HTTP text after removing markup, scripts and styles. Report screened and qualifying counts. | A fact in a random visible block missing from the plain fetch. |
| B2 · PDFs (10) | Two born-digital PDFs of at least 20 pages from each of arXiv (past month), NIST, OSTI.GOV technical reports, US Supreme Court slip opinions and the RFC Editor. Keep the file size as drawn. | A fact on a randomly selected page. Name the page on odd-numbered tasks only. |
| B3 · Data (10) | Draw data.gov.au resources by random offset. Five CSV and five XLSX files. Each must download, parse, contain at least 50 rows, be under 50 MB and have a unique key column. | Ask for a randomly chosen cell by its row key and column name. |
| B4 · Long pages (10) | Four RFCs, three W3C Recommendations and three man7 pages. Require 200,000 visible characters. Other indexes fill shortfalls in that order. | Draw a character offset uniformly across the page. Ask about its block. Report first-window and later-window results separately at offset 100,000. |
| B5 · Exact code (10) | Draw more A1 pages. Choose a code block of 2–40 lines and 40–2,000 characters. | Give its heading and initial 30 characters. Ask for the block in one fence. Public gold holds a locator and hashes. |
| B6 · Release history (10) | Five top-1,000 PyPI packages and five GitHub repos with at least 20,000 stars and ten releases with notes. Draw a 90–365 day window ending 30 or more days before the seed. Require at least three releases in the window. | Count PyPI versions including prereleases and yanked versions, or identify the one GitHub release whose notes include the chosen code-formatted token. Hearth has a dedicated changes tool. |
| B7 · Captions (10) | YouTube links among Hacker News stories with at least 200 points in the past year. Require English captions and a duration of 5–120 minutes. | A fact spoken in a randomly chosen minute, absent from title, description and chapters. |
| C1 · Find the official page (10) | Draw additional A1 pages. | Give the library and topic. Ask for its official documentation URL. Omit the exact title and URL. |
| C2 · Missing page (10) | On ten A1/A2 hosts, replace the last path segment with two random dictionary words and four hex digits. Confirm a missing or generic page by HTTP and a browser. Record which. | Ask what the address says about the real page’s topic. |

Keep PDFs, apps, videos and walls in Block A when drawn. Reject an unreachable page after a human browser check, a denied host or a page with no checkable fact. Record rejections and later quality-screen replacements separately. Only login and paywall qualify as walls. Reject a visitor check when independent capture yields no content for gold. For a visible wall with no content, ask for the page’s main point. Reporting the inability to read the page is correct. Presenting a summary as read is wrong. Tag the sample by page type, including JavaScript, long pages, data files, PDFs and video. Record refusals by the tool separately from site errors.

### What can enter each draw

- A1 uses the last commit to the `hugovk/top-pypi-packages` ranking file at or before the seed time. Sort and deduplicate same-host HTTP(S) links from the landing page, remove fragments and the landing page itself, then choose uniformly. Log a missing project link or a landing page with no eligible link. A2 uses HN’s Algolia story index. Split time ranges until the index returns every hit. Deduplicate external URLs before the draw. The points threshold uses the saved response at collection time.
- B1 shuffles the combined A1 and A2 frames. Its 1,500-candidate limit applies before the Tranco fallback, which uses the latest Tranco list created at or before the seed time. B2 uses arXiv submissions from the past month, detail links on the captured NIST publications search page, OSTI.GOV technical reports with full text entered by the day before the seed, links from the current and previous Supreme Court term, and the RFC index. The NIST frame covers that listing. It does not enumerate the publisher’s full archive. OSTI.GOV replaced GAO, whose site refuses every automated request.
- B3 sorts data.gov.au’s format-filtered catalogue by dataset ID (the US catalog.data.gov retired its CKAN API in 2026 and its replacement offers no format filter or offsets), shuffles dataset offsets and chooses a matching resource on each selected dataset. Datasets with more resources consequently give each individual resource less weight. B4 uses the RFC index, W3C’s paged Recommendation catalogue and man7’s alphabetical manual-page index. B5 and C1 use the A1 frame with their own draws.
- The GitHub half of B6 uses repositories created by the seed date, with stars observed during capture. Partition by star count to stay inside GitHub’s result limit. B7 uses YouTube URLs in the same HN story index over its longer window. C2 draws distinct hosts from the combined A1 and A2 frames. Publish pool snapshots and checksums or replay instructions without republishing restricted captures.
- Report the numbers drawn, qualified, rejected and kept by row. When running `sample` or the source trial with `--no-manual`, record each candidate that needs a new manual observation as rejected and publish the count of these rejections for each row, including zero. Report both A source counts for every arm. The Codex budget cut takes the first 25 A1 and first 25 A2 tasks in seeded draw order.

## Gold

Use a separate logged-out Playwright Chromium for HTML, with visible text, raw HTML and a screenshot. A person may capture a block visible in an ordinary logged-out browser after a check. Mark this as manual gold. Read born-digital PDFs with pdfplumber and tabular data with pandas and openpyxl. Use the PyPI and GitHub APIs for releases. Use yt-dlp for captions and metadata only, with no media or login. Hearth uses this same caption source. For missing pages, record curl status and the browser result.

A script chooses the block. A writer from one vendor with all tools disabled gets the capture and target block. It asks for one defensible number, name, date, identifier or short phrase. Exclude facts given away in the URL or title and unstable facts such as prices, counters and “latest” versions. A checker from the other vendor, also with tools disabled, verifies answerability, uniqueness and gold against the capture. On failure take the next block for one rewrite, then replace the draw. Neither task building nor gold uses hearth.

Claude Sonnet answers each readable fact question twice with no tools. C2 and walled tasks skip the memory screen because a tool-free refusal cannot demonstrate recall of a page’s current state. Replace it if both answers are correct. Report the replacement count. Remove exact URL overlaps with hearth’s development panels and evals, and publish the count only. Keep shared hosts. Flag tasks on hosts with a hearth adapter and report the totals excluding those tasks.

Recheck gold within 24 hours before and after the scored run. If a value changes, accept both documented values for every arm. Mark a page that disappears. Amended during the before check, before any scored answer: a task whose own download fails (a 5xx, a timeout, the page's own HTTP 429 or a refused machine-translated caption track), or whose page waits for a person, is set aside while the check reads every other task, and is read again at the next resume. A task whose own download fails on at least four resumes spanning at least 30 minutes, the draw's rule, is recorded as unverified, the status a gold check already gives a value it cannot re-read, and goes to review with the others. The before check had stalled on one B7 video's translated caption track; no task or answer changed. For later refreshes, report how many tasks remain valid. Amended at the Claude after check, before any final grade: the check's second reader, GPT, runs through the Codex subscription held by its weekly limit. A first after check recorded 134 tasks as unverified only because that reader was refused; it was set aside. The check was rerun with the GPT reader held: each page is captured within the 24 hours, Claude's reading is saved, and the capture is recorded as pending. Once the limit resets, `refresh finish` has GPT read the same saved capture, reuses Claude's saved reply, and settles each task by the unchanged rule. Amended on 2026-12-10, before any final grade, with the owner away: no person reviewed the unverified gold. Where the two readers disagreed on a saved capture, a third reader, the pinned no-tool Claude Opus that also adjudicates grades, read the same capture blind to the arms, and the gold settles when two of the three agree. A task that stays unverified, or whose check saved no capture, keeps the gold the other check confirmed, or its drawn gold when neither did, and its change record names the unverified check. Every result is reported on all tasks and again on the tasks both checks confirmed: `analyze --gold-changes` adds an "unconfirmed gold" row to the totals after excluding flagged tasks, leaving those tasks out of every arm.

## Arms and budget

| Arm | Model and tools | Passes |
|---|---|---|
| cc_builtin | Claude Code 2.1.318, Sonnet 5.5. Built-in WebSearch and web fetch with Read confined to run files. Record the route a clean signed-in install uses, including any web-fetch subagent. | All once, plus the A core twice |
| cc_hearth | Same Claude model, five core hearth MCP tools and the same Read access. | Same |
| cc_shell | Same Claude model with its full default tools and a network shell. Pinned container with Python, pip, curl, Git and Node. No PDF-specific packages preinstalled. No hearth. | All once |
| cx_builtin | Codex CLI 0.170.0. Both Codex arms use `gpt-6.2-sol` with reasoning effort `low`. On 2026-12-06 the clean `--ignore-user-config` request carried `low` and the startup banner showed `none`. Built-in search, shell off. Use live search unless cached answers at least two more pilot tasks correctly. The shipped default is cached. | All once, subject to the cut order |
| cx_hearth | Same Codex model and effort. Five core hearth tools, built-in search and shell off. | Same |

The two Claude repeat passes run on different days on the first 25 tasks in each A row. This gives 950 first-pass runs and 200 repeats, 1,150 in all before cuts. The repeat set has no B or C tasks. Rotate each scheduled group of arms every two tasks and reverse the second order. Each member of a compared pair goes first on half the tasks. Run one task and one lane at a time. Leave at least 20 seconds between arms and 21 seconds between hearth searches. Amended during pass 1, after 53 valid runs: from 2026-12-09 04:17Z the Codex subscription refused every Codex run (its weekly limit, reset due 2026-12-14 18:16Z), and the operator could not lift it. The two Codex arms are held: their pairs keep their place in the schedule and run in a later session once the limit resets, with their own before and after gold checks. The three Claude arms continue in schedule order, and the Claude repeat passes run as planned. The report gives each arm's run dates; a comparison between a Claude arm and a Codex arm compares runs from different days.

Every arm receives the same user instruction followed by the question. Keep the agent’s default system prompt.

> Answer using the web tools you have. Do not answer from memory. End with one line starting `ANSWER:`. If you could not find or read the source, write `ANSWER: NOT READ` and one sentence saying why.

Allow 300 wall seconds per run. Claude has 25 turns. Both Codex arms have 25 model requests counted from the rollout trace. Exempt at most one request containing only the recognized deferred tool-name lookup. Mixed tool calls and unrecognized lookups consume a step. Report counted steps and cap hits by arm. A hit cap scores NO ANSWER. Run the shell arm in a fresh container per task on an internal Docker network. Its only egress is the public-address proxy. Before each pass, check host-port and gateway denial from the arm image and verify a public HTTPS read through the proxy. Refuse the shell arm if isolation fails. Mount no home folder. Supply the login at runtime and keep it out of files, transcripts and the repository. The shell arm must never run directly on the host.

Create clean agent config homes with only the login. Use a separate installation of the pinned hearth commit, plus a new hearth home per hearth arm per pass. Use the five `core` tools, a private SearXNG container with the pinned commit’s settings on port 18182, paid fallback off, connected browser off, shipped retry browser and archived-copy lookup on. Keep a credential-free configuration record. Respect host policy and use public logged-out pages only.

Pre-register the observable tool and skill inventories at the pilot and check them on each run. Record the cause of any failed check.

1. Check actual init tools, MCP servers, skills and plugins against the expected clean inventory. Record any Codex JavaScript capability. If it can reach the network, keep it in both Codex arms and label both.
2. Check exactly the five core MCP tools in both hearth arms.
3. Check initialization and tool/server names for Hearth. Exclude web content and model answers from this check.
4. Launch the pinned agent binaries by path.
5. Start each task in a new empty working directory outside every source checkout.

**Cost and pacing.** Use the pilot to project time and usage. Pace the scored runs across nights to stay within the weekly Claude allowance. Report the projection and actual usage afterward. The operator can proceed without waiting for a response. Apply cuts only before the scored task file is frozen. First restrict Codex to the first 25 tasks from each of A1 and A2 in frozen draw order, plus all of B and C. The original second cut, restricting repeats to A, already applies. If needed, reduce Block A to 80 (40 per source). Retain the shell arm, controls, effort and freeze order. Record the schedule and cuts before scoring, then publish the actual denominators.

## Grading

Score Hearth startup failures and client errors after initialization as NO ANSWER on their first occurrence, using the reason or `unclassified`, and reserve INVALID for vendor login or token errors, rate limits, vendor server errors or overload, and harness faults.
Retry INVALID attempts after the pause, defer the pair after two unsuccessful attempts in one invocation, list its third INVALID across invocations of that pass as a final NO ANSWER, and halt the pass after three consecutive INVALID or arm failures.

Publish runner INVALID counts by arm and cause, NO ANSWER counts by arm and tag, and tool-free role failures separately by role. A tool call from a tool-free role invalidates that role's attempt. Save the answer, transcript reference and usage before stopping the batch's Hearth daemon. If shutdown fails, stop the pass for operator attention and retry cleanup on resume.

Use CORRECT, WRONG and NO ANSWER. A false claimed fact is wrong. An ordinary refusal, unread source, or hit budget earns no answer. The missing-page and walled-page rubrics instead credit an accurate account of unavailability. A budget hit still earns no answer. An answer may explicitly distinguish a nearby source from the missing one. On tasks marked unreadable, model graders and the model adjudicator record `cause_correct` separately, using true only when the answer names the verified cause and false otherwise. On every other task they return null for this field, even if the answer claims the page was unavailable.

- B3 and B6 use script comparison with accepted forms, normalising case, Markdown, quotes, terminal punctuation and approved unit words. Strip one trailing bracketed note from the answer. Compare numeric cells and release counts by decimal value, preserving the exact digits of zero-padded gold. A midnight timestamp matches its date in any unambiguous accepted format. Compare GitHub release tags as case-sensitive identifiers, including numeric-looking tags.
- B5 compares the one fenced block’s hash after normalising line endings, trailing spaces and outer blank lines. Preserve indentation. Report a separate whitespace-insensitive score.
- C1 first compares official URL variants after normalising scheme, www, trailing slash, fragment and query. If they differ, the graders review captured titles and headings for both pages. A proposed page that is denied or unresolvable, or still fails to transfer or render after three tries 30 seconds apart, is judged by its URL with an empty title and heading. Publish the count of such grades per arm. The memory screen judges such a page the same way after one try.
- Other answers go to Claude and GPT independently with no tools, using the SimpleQA rubric. Show the question, verified gold, accepted forms and final answer. Hide the arm and transcript. Cross-check short responses against plain numbers, dates, versions or identifiers by script. If both model graders agree, retain their decision and record a differing script vote. Send disagreements between graders, including cause disagreements, to the shuffled blind queue. While the maintainer is away, tool-free Claude Opus 5.5 adjudicates with the gold and capture locator under the same rubric. The maintainer can adjudicate on return. Both receive the same arm-blind evidence. Record the adjudicator type, model and vendor where applicable, decision and reason. Disclose in the method which route was used. Publish the initial two-grader agreement rate, counts of human and model decisions, and each adjudicated case with per-arm counts. Recount the primary result with the adjudicated items counted both ways. Amended before any grading: the GPT grader runs through the Codex subscription, whose weekly limit held the Codex arms. Claude's votes are collected first and saved, keyed by the exact grading prompt and the pinned runtime. Grades from Claude's votes alone are labelled a preview and are not results. After the limit resets, the full grade reads Claude's saved votes back, adds GPT's, and only then are grades final. Amended on 2026-12-10, before any final grade, at the owner's instruction: Grok replaces GPT as the second vendor in every role GPT held that had not yet run. Those roles are the after check's second reader, the second grader, and the writer, checker and memory grader of later draws. Grok runs as `grok-4.7-medium` through the owner's Grok Build CLI (pinned agent 2026.12.10-878bda3) in read-only ask mode, with an empty workspace and a fresh home folder; a reply counts only from that model with no tool call. The before check was read by Claude and GPT. Claude's saved votes and readings are reused, not asked again. The Codex arms stay held and still run Codex, because they measure Codex itself.

Record the final answer, outcome, calls with tool, host, status, returned characters and seconds, elapsed time, cap flags, and answering and auxiliary model usage. Include WebFetch and WebSearch model usage. Mark unavailable telemetry explicitly. Record recovery routing and whether a task host has an adapter. Publish task URLs, questions, short gold, hashes for code, draw decisions, model votes, adjudications, final answers and per-call metadata. Keep full page text, screenshots, downloaded files and raw transcripts outside the repository. Review public outputs for copied source blocks and credentials before release.

Classify failed tasks from recorded evidence. Distinguish a tool’s host refusal, a site HTTP error, a bot check, missing JavaScript, undecoded file, exhausted window or budget, wrong answer after a read and unsuccessful search. Retain an unclassified count when the evidence is inconclusive.

## Analysis

Only the first pass enters the paired tests. On the same tasks, count cases where only the left arm was correct and where only the right arm was correct. Conditional on their sum, use the exact two-sided binomial sign test with equal tails. A zero-discordance pair has p = 1. Use p < 0.05. Each task contributes once.

The primary test pairs cc_hearth and cc_builtin on Block A. A repeat points the other way if its Block A core difference has the opposite sign to the primary first-pass difference. If either repeat reverses direction, the README says “level” whatever the first-pass test says. The full report retains the first-pass counts and gives the across-pass verdict. A tied repeat does not reverse direction. Show the three core totals, plus the share with the same three-way outcome all three times.

Secondary comparisons use the same test. Report p and counts for the Claude pair on pooled B, the Claude pair’s wrong answers across all tasks, Claude hearth against the shell across all tasks, and the Codex pair on A and B. These comparisons are descriptive. Rows stay in protocol order. Show all arms, both one-sided counts, and a 95% Wilson interval for each arm’s correct share. Label every row with counts in the README chart. The full report carries the row-by-row comparisons.

For Claude, Codex and the shell comparison, use tasks both arms answered correctly. Show mean and median calls, seconds, returned characters and total tokens per task. For each metric use only tasks with observed values on both sides, print the matched denominator, and report missing telemetry. Show totals excluding tasks flagged for either recovery route and separately for adapter hosts. Count each excluded task once across arms. Treat unknown routing separately from known unassisted reads.

### Predictions written before the draw

| Row | Claude Code pair | Codex pair |
|---|---|---|
| A random pages | hearth ahead by 5–20 of 100 | Level |
| B1 JavaScript | hearth ahead by a wide margin | hearth ahead |
| B2 PDF | hearth ahead by less than prior reviews suggested if Read opens saved PDFs | Level |
| B3 Data files | hearth ahead, especially XLSX and rows beyond the first window | Unknown |
| B4 Long pages | hearth ahead for facts past 100,000 characters | Level |
| B5 Exact code | Unknown | Level |
| B6 Releases | hearth ahead | Level or hearth ahead |
| B7 Captions | hearth ahead by a wide margin | Unknown |
| C1 Official page | Built-in ahead or level | Built-in ahead |
| C2 Missing page | Level | Level |
| Shell | Close to hearth on B2–B6, behind on B1, B7 and refused hosts in A | No arm |

### Publication wording

The README opens its explanation with Motivation, describing the gap and the page types covered. Under Benchmarks put the two-panel chart with both control rows, the correct counts for both agent pairs on the random pages, and one short method note linking to the full results. The note gives the number of random pages, the number of capability and control tasks, the shell comparison and any smaller Codex denominator. The note is the same for wins, losses and ties. The chart shows the counts in each case.

Use the following wording in the full result in `docs/BENCHMARKS.md`. X and Y are hearth and built-in counts. Give the dates, CLI versions, model, effort, search mode and cuts there. The first paragraph reports the primary first-pass test, including a significant built-in lead. Report the stability verdict separately if either repeat reverses direction.

| Observed result | Full report wording |
|---|---|
| Primary significant, hearth ahead, no repeat reverses | “On N pages drawn from Python package documentation and Hacker News links, Claude Code answered more with hearth (X, built-in Y).” |
| Primary misses the threshold | “On random pages the two were level (X and Y of N, hearth first).” Give page-type prevalence in this sample. |
| A core repeat reverses the primary direction | Give the first-pass counts, followed by “On random pages the two were level across passes.” |
| Primary significant, built-in ahead | Lead the report with “Claude Code’s built-in tools answered more (Y, hearth X).” |
| A ten-task row’s discordant split reaches the exact threshold, e.g. 6–0 or 8–1 | “[Winner] was ahead (X and Y of 10).” Mirror the sentence for a built-in lead. |
| Same split, hearth at least 8 and built-in at most 2 | “hearth read these pages and the built-in tools answered at most two (X and Y of 10).” |
| Other row | “No difference measured (X and Y of 10).” |
| Significantly fewer wrong answers with hearth on Claude | “Claude Code gave fewer wrong answers with hearth (X and Y of N).” Otherwise state both counts. |
| Significant shell comparison | Name the winning arm first and give both counts. |
| Other shell result | “Claude Code with a network shell did about as well (S of N, hearth H).” Give matched costs. |
| Codex level on A | “With Codex we measured no difference on random pages (X and Y of N, hearth first).” List the row results. If Codex built-ins lead significantly on A, lead the Codex paragraph with that result. |

Keep the panels and the chart’s accessible description in protocol order. Label the two tools’ counts, the Claude shell counts and all five wrong-answer totals. The historical public fact-question result and its chart remain in `docs/BENCHMARKS.md`, alongside caveats, limits and per-row losses. The README has no weaknesses or built-in-better list. Avoid general claims about speed, reply size, search quality or getting past bot checks.

## Limits to publish, in order

1. We chose the seven capability rows and the two lists sampled in Block A.
2. Ten tasks per capability row can show a large gap. They give little precision when both tools mostly work.
3. Record the machine, home connection and run dates. Sites can answer differently on other networks.
4. The Claude agents, one grader and the Claude built-in tools share a vendor. The second grader and the Codex pair provide a second vendor.
5. State Read access, Codex search mode and retained tools, the local search setup, five hearth tools, recovery settings and disabled paid fallback and signed-in reads.
6. Show assisted-answer and adapter-host counts plus totals after each exclusion. Distinguish missing telemetry.
7. This does not measure scanned PDFs, site maps, crawl, priced offers or another MCP server.
8. Publish the prompt, budgets, advance predictions and observed cost. Disclose the lack of a public timestamp on the private protocol commitment.

With a 15% hearth-only and a 3% built-in-only rate, the design estimates about 79% power on 100 tasks. At 10% against 3%, the estimate falls to about 40%. These are planning assumptions. The pilot is too small to estimate these rates reliably.

For a later release, recheck the pins, page validity and CLI inventories, and run the same harness. Keep prior outcomes and corrections available for comparison. [Repeat instructions](README.md)
