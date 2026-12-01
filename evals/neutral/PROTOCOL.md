# Neutral benchmark: protocol, frozen 2026-11-29 before any run

Purpose: find out whether hearth answers questions better than its rivals on questions it
was not built or tuned on. Every earlier win was on hearth's own panels.

## Questions (frozen; `questions.jsonl`, SHA-256 `ef66a488908e28b08b3bb2e98af0939fa14e1293b0dc5309aca3822271db0d01`)

150 questions sampled with seed 20261129 from three public sets nobody here wrote:

| Set | Source | Sampled | Pool and exclusions |
|---|---|---:|---|
| SimpleQA | OpenAI, 4,326 short factual questions | 60 | 3,326 untouched: the first 1,000 in hashed order, the 160 development questions and the 159 captured ones are left out |
| SealQA (Seal-Hard) | `vtllms/sealqa`, 254 questions whose search results conflict or mislead; the set Tavily advertises on | 45 | 190 marked never-changing or slow-changing; the 64 fast-changing ones are left out because a gold answer can be stale |
| FRAMES | `google/frames-benchmark`, 824 multi-step questions over Wikipedia | 45 | all 824 |

A core of 50 (20 + 15 + 15, the first of each set in sampled order) is answered by every arm.
The other 100 are answered by the arms that have no credit limit. The SealQA rows carry a
canary string: the questions stay out of the repository and out of any published text.

## Arms (one tool set each, nothing else allowed)

| Arm | Tools | Limit |
|---|---|---|
| hearth | every tool of the hearth MCP server (the build of 2026-11-29), public reads only, a home with no credentials (no paid fallback, no signed-in browser) | none |
| builtin | Claude Code's WebSearch and WebFetch | none |
| oss | `mcp-server-fetch` and `duckduckgo-mcp-server` | none |
| firecrawl | the hosted Firecrawl server without a key: `firecrawl_search` and `firecrawl_scrape` | its keyless allowance; stops when refused |
| tavily | `tavily-mcp` 0.2.22, search and extract, a free-plan key supplied by file path | 94 credits were left on 2026-11-29: core 50 only |
| none | no tools (what the model knows) | none |

Same answering model for every arm (`claude-sonnet-5-5` in Claude Code's print mode), same
system prompt, at most eight turns, arm order rotated per question, questions run one after
another. The runner is `neutral_eval.py`.

## Grading

The SimpleQA rubric in `model.py`: a model without tools sees the
question, the gold answer and the predicted answer and returns CORRECT, INCORRECT or
NOT_ATTEMPTED. "NOT FOUND" and failed calls count as not attempted. The grader does not see
the arm. I read every row where hearth and a rival are graded differently before reporting.

## What is reported, and the decision rule (set before the run)

- Per arm and per set: correct, incorrect, not attempted; tool calls, input tokens, seconds
  per question; answering-model cost; rival credits used.
- Paired comparison of hearth with each rival on the questions both answered: wins, losses,
  two-sided exact sign test.
- "hearth is better than X" is said only when the sign test gives p < 0.05. Otherwise the
  result is "level with X" or "behind X", with the counts.
- One run first. Then two more runs of hearth, builtin and oss on the core 50 to show how much
  a run moves on its own; a difference smaller than that movement is not reported as a difference.
- Nothing in hearth is changed between the first run and the report. Misses are fixed after.

## Known limits, stated in advance

- The answering model is Anthropic's; the builtin arm uses the same vendor's own tools.
- SimpleQA and FRAMES lean on Wikipedia and on facts a model may remember; the `none` arm
  shows how much.
- Tavily and Firecrawl run on free allowances, so their arms may cover fewer questions.
- Exa, Brave, Perplexity and SerpApi are not in it: no key.
- One machine, one home connection, one evening.
