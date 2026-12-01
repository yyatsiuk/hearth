# Answers to public questions

From the repository root, recount the published accuracy, paired comparisons, repeat spread
and tool-list tokens with Python 3.12. These commands use the CSVs in `results/` and work
offline. [Published tables](../../docs/BENCHMARKS.md) · [Protocol frozen before run 1](PROTOCOL.md)

```sh
uv run --frozen python evals/neutral/analyze.py
uv run --frozen python evals/neutral/fixed_cost.py --recorded
```

## Rebuild the questions

Choose a private directory **outside the checkout**. Keep it for the duration of the run.
The fetch uses curl and reads two text tables and one Parquet file. The script declares
PyArrow 22.0.0 for the Parquet reader. `uv` installs it in a separate script environment.

```sh
export HEARTH_EVALS_DIR="$(mktemp -d)"
uv run --script evals/neutral/fetch_questions.py
```

The output is `$HEARTH_EVALS_DIR/neutral/questions.jsonl`. To choose another location,
pass `--out DIRECTORY` to the fetcher and `--questions DIRECTORY/questions.jsonl` to the
runner. Each publisher supplies its own data under the following licence.

| Set | Publisher file and fields | Licence |
|---|---|---|
| SimpleQA | [OpenAI test CSV](https://openaipublic.blob.core.windows.net/simple-evals/simple_qa_test_set.csv), `problem` and `answer` | MIT. [OpenAI benchmark references](https://github.com/openai/simple-evals/blob/main/README.md) |
| SealQA | [vtllms Seal-Hard Parquet](https://huggingface.co/datasets/vtllms/sealqa/resolve/0e75db526ad93dd039714897b7631afc03510e30/seal-hard.parquet), `question`, `answer`, `freshness` and `effective_year` | Apache-2.0. [Publisher licence](https://huggingface.co/datasets/vtllms/sealqa/blob/0e75db526ad93dd039714897b7631afc03510e30/LICENSE) |
| FRAMES | [Google test TSV](https://huggingface.co/datasets/google/frames-benchmark/resolve/58d9fb6330f3ab1316d1eca12e5e8ef23dcc22ef/test.tsv), `Prompt` and `Answer` | Apache-2.0. [Publisher dataset card](https://huggingface.co/datasets/google/frames-benchmark/blob/58d9fb6330f3ab1316d1eca12e5e8ef23dcc22ef/README.md) |

Each ID is the lowercase set name, a hyphen and the first ten hexadecimal digits of
SHA-256 over the question's exact UTF-8 bytes. Keep spaces, line breaks, punctuation and
Unicode unchanged. `sample.csv` fixes the selected IDs in sampled order, including the
core flag. This recovers the original draw without access to hearth's development panels.
Duplicate or missing matches fail. A final checksum detects changes to answers, metadata
or order before replacing the output. The expected file SHA-256 is
`ef66a488908e28b08b3bb2e98af0939fa14e1293b0dc5309aca3822271db0d01`.

## Run the answering model

Use Claude Code signed in to an account with access to `claude-sonnet-5-5`. Every arm and
the grader use that model. The local hearth arm uses Docker for SearXNG. Start the search
service with hearth setup or point `--searxng-url` at an existing JSON-enabled instance.
The default endpoint is `http://127.0.0.1:8081`. The runner keeps a separate reader home in
`agent-home/` beside the output so the reader can reuse its cache across phases and repeats.
The free toolset needs `uvx` and network access to its two packages. Tavily needs Node's
`npx` and a key with credits. [Search setup](../../docs/CONFIGURATION.md#search)

To test the protocol build, install it in a separate checkout and point the runner at its
executable. Omitting `NEUTRAL_HEARTH` tests the current checkout's `.venv/bin/hearth`.

```sh
git worktree add --detach "$HEARTH_EVALS_DIR/reader-79ed4d5" 79ed4d5
uv sync --frozen --project "$HEARTH_EVALS_DIR/reader-79ed4d5"
export NEUTRAL_HEARTH="$HEARTH_EVALS_DIR/reader-79ed4d5/.venv/bin/hearth"
uv run --frozen python evals/neutral/neutral_eval.py --help
uv run --frozen python evals/neutral/neutral_eval.py --dry-run --limit-arm tavily=50 --limit-arm firecrawl=50
```

The dry run checks the sample and the presence of executables and any supplied key file.
The following commands spend model usage. Run the core with six arms, then resume the
same output with the four unrestricted arms. These two invocations reproduce the arm
rotation and the two separate grading passes of run 1.

```sh
kit=evals/neutral
run="$HEARTH_EVALS_DIR/neutral"
uv run --frozen python "$kit/neutral_eval.py" --core --out "$run/run1.csv" --tavily-key-file /path/to/key
uv run --frozen python "$kit/neutral_eval.py" --arms hearth builtin oss none --out "$run/run1.csv"
uv run --frozen python "$kit/neutral_eval.py" --core --arms hearth builtin oss --out "$run/repeat2.csv"
uv run --frozen python "$kit/neutral_eval.py" --core --arms hearth builtin oss --out "$run/repeat3.csv"
uv run --frozen python "$kit/analyze.py" "$run/run1.csv" --repeat "$run/repeat2.csv" --repeat "$run/repeat3.csv"
```

For the four unrestricted arms alone, start at the second command with a fresh output.
On the recorded run the six arms made 700 answering invocations, including the keyless
Firecrawl trial. Claude Code reported 15,797,352 input tokens including cache reads and
writes and $25.40 in answering-model usage. The five arms in the main table accounted for
14,637,585 tokens and $24.35. Core repeats added $6.31 and $6.09. These figures exclude
grading and any search-provider credits. Exact usage and web answers vary.

Each output has a private `.checkpoint.json` containing predictions for grading. Keep the
checkpoint outside the tree and give every independent run its own CSV name. Resume with
the same model, executable and settings. `--grade-only` grades pending predictions from
the checkpoint. The public CSV contains only ID, set, arm, verdict, tool-call count, input
tokens and elapsed seconds. Blank measurements mean the answering call failed.

To repeat the later full run, use the hearth executable built at `75fab5b` and a new
output, then compare it with the earlier run.

```sh
uv run --frozen python "$kit/neutral_eval.py" --hearth /path/to/later/hearth --arms hearth --out "$run/later.csv"
uv run --frozen python "$kit/analyze.py" "$run/run1.csv" --later "$run/later.csv"
```

## How the protocol was implemented

- The no-tools arm gets its own from-memory prompt. The other arms get the same web-tools
  prompt. Both are in `model.py`. The answering limit is eight turns or 600 seconds.
  The runner waits four seconds after each hearth answer and one after another arm.
- The protocol names Tavily search and extract. The runner allowed the entire
  `mcp__tavily` server at version 0.2.22. Its core-only limit came from the run invocation.
  Firecrawl allowed search and scrape. Its daily quota refusal came back inside a tool
  response, so the runner continued through 50 core attempts. Only three consecutive
  failed **model calls** dropped an arm. Firecrawl's 21 pre-limit answers have no published
  accuracy score.
- The grader gets the first 300 characters of the stripped prediction and grades batches
  of up to 12 cases, without arm labels. Any prediction containing `NOT FOUND` (case
  insensitive), a failed call or an error result skips the grader. Malformed grader
  replies are retried up to three times. A missing grade or exhausted retry counts as
  no answer. The runner reports failed calls and grades separately. On resume, it removes
  failed answering calls before selecting work, including in grade-only mode. An existing
  failed grade stays recorded. These details preserve the scoring and retry behavior of
  the protocol run.
- Sign tests pair by question ID and compare correct with all other outcomes. Only
  discordant pairs enter the exact two-sided test. An unasked question has no row.
  Answering-model dollar usage comes from Claude Code's result events. The original
  manual review of discordant answers and the account-level credit observations cannot
  be recovered from the text-free CSVs.
- `results/run1.csv` includes the original core phase once. The two repeat files contain
  only the three repeated arms. `later.csv`, `toolsets.csv` and `default_set.csv` hold
  comparisons made after the protocol run. Pass a single CSV to `analyze.py` to inspect
  it, including the Firecrawl attempts when run 1 is passed explicitly.

## Measure the cost of a tool list

```sh
uv run --frozen python evals/neutral/fixed_cost.py --recorded
uv run --frozen python evals/neutral/fixed_cost.py --sets core small research all
uv run --frozen python evals/neutral/fixed_cost.py --sets tavily --tavily-key-file /path/to/key
```

The first command recounts the two recorded sessions from `results/tool_list.csv`. The
others use one model turn for a no-server baseline and one per selected list. To measure
all five lists with one baseline, give `--sets core small research all tavily` and the key
path together. No benchmark question is used. The command asks for OK, checks that Claude
loaded the list and made no tool call, then sums input, cache-creation and cache-read tokens.

To compare the historical tool definitions, use the morning hearth build `75fab5b` for
`small` and `all`. For the afternoon five-tool default and six-tool research list, use
the definitions merged at `0ec9019b`. Select builds with `--hearth` or `NEUTRAL_HEARTH`.
Subtract each session's own baseline first. The benchmark puts the resulting shares on
the morning run's 590-token basis. Claude Code's version, prompt overhead and the loaded
definitions can all affect a fresh measurement.
