# Ranking eval

Does a different order of the search results put more useful pages at the top than the
order hearth returns today? This folder measures that on hearth's own candidate lists,
with every candidate page read and graded.

## What is measured

For each query the collection holds the full candidate pool: every result each engine
returned, with its rank in that engine's list. A system is any function that orders that
pool. A judge reads each candidate page as hearth extracts it and grades it 0 to 3 for the
query. Systems are scored on those grades (nDCG@10 first) and compared with the current
order, query by query, with a bootstrap interval.

A page hearth cannot read counts as grade 0. For an agent using hearth that result is a
dead end, so an order that puts it first is a worse order. `score --readable-only` drops
those pages instead and scores relevance alone. The exception is a page that failed only
because of this eval's own volume (an exhausted API quota, a 429, a timeout): it is
unknown, and is left out of every order (`pool.volume_failure`).

Rerankers see only what a search result carries: title, URL and snippet. The judge sees
only the page. Neither sees the other's input.

## Queries

- `queries.jsonl` (committed): 299 written coding and research queries in ten categories.
  110 of them use search syntax (a quoted phrase, `site:`), as real agent queries do:
  45% of 10,931 in a private agent search log did.
- A private set drawn from an agent search log that is not part of the repository. It
  lives under `~/.hearth/ranking/queries/` and is never committed; nor are the pages read for it.
  Two private queries in three are training data beside the public ones. The third,
  drawn by a hash of the query's ID (`pool.held_out`), is the test set: nothing is trained
  or tuned on it. Private training queries numbered from 301 were collected for volume and
  have one result in two read and graded (`pool.graded`); a held-out query keeps them all.
  Only weights are committed. On a machine without private queries every step runs on the
  public ones alone.

## Steps

All state is under `~/.hearth/ranking/`. Every step skips what is already done.

```bash
# 1. Candidate pools: one request per engine per query, slowly (engines rate-limit).
python -m evals.ranking.collect --queries evals/ranking/queries.jsonl

# 2. Orders. Fusion needs nothing; rerankers need the eval environment below.
python -m evals.ranking.run_systems
python -m evals.ranking.teacher --models qwen-0.6b qwen-4b     # quality ceiling, needs torch

# 3. Read the candidate pages through hearth (paid fallback refused), then grade them.
python -m evals.ranking.fetch_pages --max-index 30 --hearth "$(command -v hearth)"
python -m evals.ranking.judge --max-index 30

# 4. Compare.
python -m evals.ranking.score --by-category

# 5. Train the ranker hearth ships (needs lightgbm; see the module docstring).
PYTHONPATH=src:. python -m evals.ranking.train                      # folds over the training queries: choose settings here
PYTHONPATH=src:. python -m evals.ranking.train --protocol holdout   # then score on the held-out private queries
PYTHONPATH=src:. python -m evals.ranking.train --no-report --write  # src/hearth/search/ranker.json
```

The eval environment is separate from hearth's own, which has no numerical packages:

```bash
uv venv ~/.hearth/ranking/venv --python 3.12
uv pip install --python ~/.hearth/ranking/venv/bin/python -e . \
    onnxruntime tokenizers numpy safetensors huggingface_hub torch transformers lightgbm
```

Models are downloaded from Hugging Face into `~/.hearth/ranking/models/<name>`.

## Things that cost time here

- **The Ettin ONNX files are the encoder only.** Their output is `last_hidden_state`; the
  scoring head ships as separate safetensors files. `rerankers.py` applies it and its
  scores match the PyTorch reference to three decimals. Reading the first output as a
  score gives noise.
- **Engines throttle a collection run.** At one request per ten seconds yandex and naver
  timed out after about twenty requests. `collect.py` paces each engine on its own and
  cools a failing one down.
- **DuckDuckGo fails on search syntax, and it looked like throttling.** SearXNG's
  `duckduckgo web` engine answers "parsing error" to every query with a quoted phrase or a
  `word:` form (`site:`, `RuntimeError:`), and answers the same words without them. The
  first collection run blamed its pace and waited for hours. `collect.py` now asks
  DuckDuckGo for the plain words of such a query under the name `duckduckgo plain`;
  `load_pool(path, plain_fallback=True)` lets that list stand in, so the eval can measure
  what the fallback is worth. hearth's search does the same (`search/parsing.py`).
- **The daemon refuses connections when it is busy.** `fetch_pages.py` retries those and
  does not record them as page failures.

## Compare the listing order shipped by two checkouts

Run from the branch containing the replay driver. Both arms use that driver and import
Hearth from the specified checkout. Run both on the same day because “latest” uses the
local date. The public collection stores each engine's ordered rows, including its
plain-word DuckDuckGo list, but predates collection of SearXNG's optional positions and
attribution fields. An exact capture can also supply the requested engines and their full
outcomes. Replay calls the daemon's listing pipeline offline. It preserves the full order
for scoring and compares the displayed first ten before excluding unknown volume failures.
This measures listing-only search from the supplied answers. Page reads, publisher API
lookups and the acquisition of comparison subqueries are outside a stored engine pool.

```sh
kit=$PWD
work=$(mktemp -d)
git archive origin/main | tar -xf - -C "$work"
python="$HOME/.hearth/ranking/venv/bin/python"
unset HEARTH_HOME
split=held-out
# For the public copy instead:
# export HEARTH_HOME="$HOME/.hearth/evals/ranking-public"; split=public
for arm in aliases period; do
  mkdir "$work/$arm"
  git archive origin/main src | tar -xf - -C "$work/$arm"
done
git archive HEAD src/hearth/search/page_alias.py src/hearth/search/same_page.py |
  tar -xf - -C "$work/aliases"
git archive HEAD src/hearth/search/freshness.py | tar -xf - -C "$work/period"
for arm in main aliases period branch; do
  case "$arm" in
    main) src="$work/src" ;;
    branch) src="$kit/src" ;;
    *) src="$work/$arm/src" ;;
  esac
  PYTHONPATH="$src:$kit" "$python" -m evals.ranking.replay run \
    --split "$split" --output "$work/$arm.json"
done
for arm in aliases period branch; do
  PYTHONPATH="$kit/src:$kit" "$python" -m evals.ranking.replay compare \
    --before "$work/main.json" --after "$work/$arm.json" --changed "$work/$arm-changed.jsonl"
done
```

Each comparison prints URL nDCG@10 and distinct-text nDCG@10, overall and by category,
with 95% paired query-bootstrap intervals for the differences. The second metric awards
the first occurrence of a text its own URL's grade. Each later copy occupies its scored
position with zero gain. For its ideal order, each text can earn its highest judged grade
once. Missing or blank Markdown leaves each URL independent. Text equality uses the pair
audit's normalization of whitespace, Mermaid IDs and Markdown link destinations.
The two intermediate arms apply each production change separately to main.

Each JSONL file contains query IDs and both top tens, including changes with identical
grades. Both scores count a known unreadable page as zero and exclude unknown volume failures
before assigning positions or detecting copies. Both displayed orders must
have judgments for a query to be scored under the default complete-case rule. Add
`--judged-only` to the comparison for a sensitivity analysis across partial pools as well.
This removes missing judgments from both lists before scoring. The changed-order file
always records the actual first ten.
