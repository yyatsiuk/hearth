# Research tasks

These 64 original questions have 89 required source–answer pairs. We froze 60 questions before measuring the baseline. After implementation, we froze four additional two-step questions and ran them on both revisions without further product changes. A comparison needs three rows, each supported by its own source. A two-step question needs both the identification and the follow-up fact. The literature questions cover method attribution, two papers citing BERT since 2020, a table cell, and the proceedings versions of preprints.

We opened every accepted URL on November 20, 2026 (US Pacific). Each fact in [cases.yaml](cases.yaml) pairs one answer pattern with one or more equivalent source URLs. All 97 URL/pattern checks passed across 74 URLs on 27 hosts. The [verification log](gold.jsonl) records the source read time in UTC, the status and the PDF page counts. German, Spanish and French questions use the original-language texts. The recent questions concern releases on August 19, October 9 and November 12, and Nobel announcements on October 5–9, 2026. The six long-document facts were checked on physical PDF pages 79, 108, 110, 113, 144 and 403. Those documents range from 151 to 3,290 pages.

## Method

Each question goes through the MCP server in order. First comes `evidence(question)` with all defaults, then `search(query, deep=true)`. The eight tasks with a supplied URL also call `scrape(url, query, fallback=false)`. The discovery calls receive only the question. The scorer receives the gold URLs and patterns. No model writes the questions or grades the replies at runtime. Hearth uses its ordinary search ranker. Gold verification uses a separate page cache.

The harness saves each tool reply, wall-clock duration, character count and the daemon response that produced it. It counts the first displayed source position, starting at one. It checks answer patterns against the text under each source, ignoring the question echo, attribution header, link destinations and continuation notices. A different page on the same host can answer correctly and still miss the accepted URL. For example, NASA has several pages identifying Cassini’s destination. Source and answer counts therefore measure retrieval of the specified evidence. A date is an explicit publication, update or listing date attached to the source. Fetch times and years in article titles do not count.

For eight of the twelve two-step questions, none of the designated first pages contained the follow-up answer pattern when opened in full. Four questions in the original 60 (`juno-tilt`, `neutrino-birth`, `peace-career`, `squad-citation`) have a text overlap, so requiring two named sources there is a stricter test of corroboration. The four follow-up questions were selected specifically for distinct evidence. For example, UCI identifies the license on the Iris dataset and the license's legal code states the duty concerning earlier modifications.

The engine recorder keeps each engine’s response to each distinct query, including its order, errors and elapsed time. Repeat calls receive that response after its recorded delay. It forwards at most one request per engine every two seconds and stops forwarding an engine after a rate limit. Page reads still go through Hearth. Duplicate queries can therefore be paired even when the live index changes. Elapsed tool time includes daemon calls and rendering. A fresh run records a different sample of the web. For the original 60, the paired run used the 48 known-item queries first in each arm. The four later questions ran separately with cold homes. Swisscows returned a rate limit during the first arm and the recorder stopped forwarding to it. The after arm replayed old queries and recorded new comparison queries. Page reads used a fresh home in each arm and shared the cache between calls within an arm.

## What the first 60 questions showed before implementation

This diagnosis used the original panel on the first build of 2026-11-20 (before the evidence and comparison-search changes). Each column assigns one outcome to each required source–answer pair. Evidence and deep search each had 81 pairs. The supplied-URL calls had eight.

| Observed outcome | Default evidence | Deep search | Supplied URL |
|---|---:|---:|---:|
| Accepted URL absent from every captured engine list | 35 | 35 | 0 |
| An engine returned the URL, outside the final ten | 6 | 10 | 0 |
| Listed, outside the set of completed evidence reads | 8 | 0 | 0 |
| Read contained the answer, selected passages omitted it | 6 | 0 | 0 |
| Returned deep listing omitted the answer | 0 | 19 | 0 |
| Read returned a timeout | 4 | 0 | 0 |
| Read returned a DNS error | 1 | 0 | 0 |
| Read contained the answer, entire source omitted from reply | 1 | 0 | 0 |
| PDF window ended before the answer page | 0 | 0 | 1 |
| Answer present under an accepted URL | **20** | **17** | **7** |

The PostgreSQL manual illustrates the PDF boundary. Both default reads returned pages 1–300 of 3,290. The verified SQL/JSON example is on page 403.

Dates are independent of answer success. Of the displayed accepted source rows, 22 of 27 in evidence, 36 of 36 in deep search and eight of eight in the supplied-URL reads lacked a source date. The engine traces show what these queries returned. They cannot establish whether an absent page was indexed.

The largest loss was in discovery. On the six comparison questions, separate searches for the three items, interleaved, surfaced 12 of 18 required URLs in the first ten in an exploratory run. The original queries surfaced six. Adding the original query as a fourth list reduced that trial to 11, so we left it out. Only one of the 18 row answers appeared in the interleaved engine snippets.

The next experiment held pages fixed. For 11 deep listings whose snippet missed the answer, we had both a completed page-read status and the source text from the same question's evidence call or local cache. Selecting passages with budgets of 400, 650, 900 and 1,200 characters recovered 3, 4, 6 and 7 answers respectively. This motivated returning text from the reads already paid for by deep search.

A link to a missing accepted URL appeared in a returned page for 11 of the 35 evidence discovery misses. That is an upper bound for following those links even with perfect selection. We did not add automatic link chasing. General search already returned all required URLs for six of eight literature questions in deep mode. This run did not establish a separate scholarly-index failure or a benefit from a new external service, DOI resolver or date filter. Search already accepts `time_range`, and the arXiv reader reports citing works.

## Results on November 20, 2026

Each tool cell gives three counts in order. The first counts tasks that displayed **all required sources**, the second counts tasks with **all answers under their required sources**, and the third counts tasks where **all required sources carried a date**. The final column combines source-bound answers across the calls for one question. A supplied URL goes only to the scrape call. Arrows run from the first build of 2026-11-20 to the second build of 2026-11-20 (after surfacing page evidence in deep search and searching each item in comparisons).

| Kind | Tasks | Evidence B → A | Deep search B → A | Supplied URL B → A | Combined complete |
|---|---:|---|---|---|---|
| comparison | 6 | 0/0/0 → 1/0/0 | 0/0/0 → 2/1/0 | — | 0 → 1 |
| literature | 8 | 2/2/0 → 2/2/0 | 6/3/0 → 6/4/5 | 1/1/0 → 1/1/0 | 4 → 5 |
| long-document | 6 | 0/0/0 → 0/0/0 | 1/0/0 → 1/0/0 | 6/5/0 → 6/5/0 | 5 → 5 |
| non-English | 8 | 3/2/0 → 3/2/0 | 2/0/0 → 5/5/0 | — | 2 → 5 |
| official-number | 8 | 4/2/2 → 4/2/3 | 6/2/0 → 6/2/2 | 1/1/0 → 1/1/0 | 4 → 4 |
| primary-source | 8 | 2/2/0 → 2/2/0 | 2/1/0 → 2/2/0 | — | 2 → 2 |
| recent | 8 | 7/6/0 → 7/6/0 | 7/5/0 → 7/7/0 | — | 6 → 7 |
| two-step | 12 | 1/0/1 → 1/0/1 | 2/0/0 → 2/2/1 | — | 1 → 2 |
| Total | 64 | 19/14/3 → 20/14/4 | 26/11/0 → 31/23/8 | 8/7/0 → 8/7/0 | 24 → 31 |

On the original 60 questions, the combined calls completed 24 before and 31 after. Both versions missed all four separately measured two-step questions. All 24 previous successes were retained.

| Tool | Median reply characters, before → after | Median seconds, before → after | Median accepted rank per displayed fact, before → after | Dated / displayed accepted fact rows, before → after |
|---|---:|---:|---:|---:|
| evidence | 3,968 → 3,970 | 2.61 → 2.67 | 1 → 2 | 5/28 → 9/34 |
| search | 5,081 → 13,631 | 9.62 → 9.85 | 2 → 3 | 0/37 → 12/48 |
| scrape | 21,142 → 21,142 | 3.72 → 3.69 | 1 → 1 | 0/8 → 0/8 |

### What changed the result

- On the six comparisons, default evidence received 6 → 12 of 18 required URLs in its ten candidates. Deep search displayed 4 → 12 required URLs and supplied 1 → 6 of the 18 answers. The comparison median for default evidence was 2.5 → 6.1 seconds. Each comparison can issue three searches; in this run they ran one after another. They now start together within the client's two query slots and start pacing (measured afterwards on six live comparison questions with the order balanced: about 1.1 s faster per question). The 2.5 → 6.1 s figure predates that change.
- Holding the final deep rankings, reads and engine snippets fixed, stripping only the labelled page passages lowers complete deep answers from 23 to 14. On the same replies, 22 required facts already appeared in the listings, and 35 appeared with the passages. NASA’s Pluto fact sheet, for example, supplied the requested equatorial diameter in the page passage.
- Across all three calls on the same candidate replies, keeping the page passages raised complete questions from 25 to 31. Three German government pages had DNS errors in the baseline evidence reads and loaded successfully in the after arm. All three entered the final deep top ten, and their engine snippets already contained the answers. Two had already been answered by baseline evidence. Thus one combined gain on the original panel coincided with a live-site recovery.
- The 48 known-item searches passed in both runs, at identical per-case ranks, with all four site restrictions honored. Median search time was 1.8 s before and 1.6 s after. [Paired ranks and times](known-items.tsv).
- An actual MCP `tools/list` handshake measured 11,914 → 11,885 characters for the 14-tool set and 6,311 → 6,282 for the four-tool set, serialized as compact JSON. Both shrank by 29 characters. The earlier README numbers of 11,822 and 6,263 were measured on November 19. Ten already-open MCP versions spanning the builds of 2026-11-19 to 2026-11-20 read a cached deep reply from the upgraded daemon. The PID and policy fingerprint stayed stable.

### Remaining misses across all 64 questions

Each entry counts missing source–answer pairs before and after. Evidence and deep search each attempted 89 pairs. Eight pairs had a supplied URL.

| Observed cause | Default evidence | Deep search | Supplied URL |
|---|---:|---:|---:|
| Accepted URL absent from every recorded engine list | 41 → 34 | 41 → 34 | — |
| Engine returned the URL below the final listing cutoff | 7 → 8 | 11 → 7 | — |
| Listed outside completed evidence reads | 8 → 6 | — | — |
| Returned deep text lacked the answer | — | 19 → 13 | — |
| Read contained answer, selected passages omitted it | 6 → 9 | — | — |
| Read timed out | 5 → 8 | — | — |
| DNS error | 1 → 0 | — | — |
| Read contained answer, source omitted from reply | 1 → 1 | — | — |
| PDF window ended before the answer page | — | — | 1 → 1 |

Of the 13 final deep rows that displayed an accepted URL without the answer, eight had a completed page read and five had no reported read status. Source dates are counted independently in the table above.

### Limits

This is a small development set concentrated in NASA, Nobel and ACL sources, with four separately measured follow-up questions. Multiple facts can come from the same institution. The count rewards a matching answer under a pre-accepted URL. A number elsewhere in a table can match, and an equivalent unlisted primary page can miss. The scorer cannot judge the reasoning, the context of every match, or the completeness of a literature survey. Page reads were live and subject to deadlines. Counts can change between runs even where the code path is identical.

[Before observations](before.jsonl) and [after observations](after.jsonl) give the first displayed rank, best recorded rank per engine, read status when reported, source date flag, passage match, reply size and elapsed time. The recount command below also prints every miss category for both arms.

## Fixed-capture evidence follow-up

On the November 20 captures used for the after column, the revised evidence reply completed
16/64 questions, up from 14/64. It kept every previous success. Two first replies now contained
both required facts for two-step questions. One quoted Pluto’s equatorial diameter on NASA’s
facts page. The other paired the Peace Prize announcement snippet with the place where the
laureate founded her firm. The earlier evidence-only count was 0/12.

A separate recorded-page experiment took up to two visible outbound links in order and passed
them to one `evidence(question, urls)` call. It selected the URLs before checking the stored
pages or answer patterns. A destination without a stored reading contributed no facts.
Combining the two replies completed 4/12, including the physics laureate’s birthplace and
the medicine laureate’s laboratory. The score requires an actual passage or listing under
each accepted URL. The table above uses evidence and deep search for its 2/12 combined score.

## Additional two-step questions

[Two-step extension](two-step-extension.yaml) adds 18 questions to the 12 in the original
research set. Each question identifies an entity from one source and asks for a second
fact supported by another. The added cases cover biography, missions, standards, release
notes, licensing and electoral votes. All 36 source–answer pairs were checked by opening
both sources with Hearth on November 23, 2026. The [verification log](two-step-gold.jsonl)
records the reads. The 64-question panel stays in [cases.yaml](cases.yaml).

## Reproduction

Run from the checkout containing these eval scripts after `uv sync`. This command recounts the published observations without a daemon or network access.

```sh
uv run python evals/tools/research_report.py evals/research/before.jsonl evals/research/after.jsonl
```

For a new paired run, give each revision its own home and use one private SearXNG for the pair. The published numbers were measured on the builds of 2026-11-20, which are older than the public repository's first commit, so the command below reproduces the method on any two revisions you have. The recorder listens only on loopback. Both ports must be free.

```sh
set -eu
: "${BASE_REVISION:?set BASE_REVISION to the older revision to compare against}"
run=$(mktemp -d /tmp/hearth-research.XXXXXX)
export PATH="$PWD/.venv/bin:$PATH"
export HEARTH_SEARXNG_PORT=18631
export SEARXNG_SECRET=$(openssl rand -hex 32)
docker compose -p hearth-research-eval up -d
python evals/tools/research_engines.py --port 18632 --upstream-port 18631 --out "$run/engines" &
recorder=$!
cleanup() {
  case "${HEARTH_HOME:-}" in "$run/"*-home) hearth daemon stop || true ;; esac
  kill "$recorder" 2>/dev/null || true
  docker compose -p hearth-research-eval down
}
trap cleanup EXIT
mkdir -p "$run/base"
git archive "$BASE_REVISION" | tar -xf - -C "$run/base"

for panel in original follow-up; do
 for arm in before after; do
  if [ "$arm" = before ]; then export PYTHONPATH="$run/base/src"; else export PYTHONPATH="$PWD/src"; fi
  export HEARTH_HOME="$run/$panel-$arm-home"
  mkdir -p "$HEARTH_HOME"
  cat > "$HEARTH_HOME/config.toml" <<'TOML'
[search]
searxng_url = "http://127.0.0.1:18632"
[fallback.firecrawl]
enabled = false
TOML
  if [ "$panel" = original ]; then python evals/tools/search_eval.py --backend hearth > "$run/known-$arm.log"; fi
  python evals/tools/research_eval.py --panel "$panel" --out "$run/$arm" --engine-calls "$run/engines/calls.jsonl"
  hearth daemon stop
 done
done
for arm in before after; do
  python evals/tools/research_score.py --captures "$run/$arm" --engines "$run/engines" --out "$run/$arm.jsonl"
done
python evals/tools/research_report.py "$run/before.jsonl" "$run/after.jsonl"
```

To recheck gold against today's sources, set `HEARTH_HOME` to a separate empty directory and run `python evals/tools/research_gold.py --out "$run/gold.jsonl"`, then `hearth daemon stop`. The checker fails if a source cannot be read or its pattern no longer matches. For long documents it checks the specified page and the page count. Raw captures belong outside the repository. The two published JSONL files contain scores and diagnostics.
