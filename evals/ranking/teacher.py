"""Qwen3-Reranker as the quality ceiling and, later, the teacher. Needs torch.

    python -m evals.ranking.teacher --models qwen-0.6b qwen-4b [--styles tus]

The prompt format is the one on the model card: a system line, then
`<Instruct>: ... <Query>: ... <Document>: ...`, and the score is the log-odds of "yes"
against "no" at the last position. Saved as runs, like run_systems.py does.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import torch
from evals.ranking.pool import HOME, ordered, text_of
from evals.ranking.run_systems import pools, save
from transformers import AutoModelForCausalLM, AutoTokenizer

MODELS = {"qwen-0.6b": "Qwen3-Reranker-0.6B", "qwen-4b": "Qwen3-Reranker-4B"}
INSTRUCTION = "Given a web search query, retrieve relevant passages that answer the query"
PREFIX = (
    "<|im_start|>system\nJudge whether the Document meets the requirements based on the Query "
    'and the Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n'
    "<|im_start|>user\n"
)
SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"


class QwenReranker:
    def __init__(self, root: Path, device: str = "mps") -> None:
        self._tokenizer = AutoTokenizer.from_pretrained(root, padding_side="left")
        self._model = (
            AutoModelForCausalLM.from_pretrained(root, torch_dtype=torch.float16).to(device).eval()
        )
        self._device = device
        self._yes = self._tokenizer.convert_tokens_to_ids("yes")
        self._no = self._tokenizer.convert_tokens_to_ids("no")

    @torch.no_grad()
    def score(
        self, query: str, texts: list[str], batch: int = 12, instruction: str = INSTRUCTION
    ) -> list[float]:
        prompts = [
            f"{PREFIX}<Instruct>: {instruction}\n<Query>: {query}\n<Document>: {text}{SUFFIX}"
            for text in texts
        ]
        scores: list[float] = []
        for start in range(0, len(prompts), batch):
            inputs = self._tokenizer(
                prompts[start : start + batch], padding=True, return_tensors="pt"
            ).to(self._device)
            # Only the last position decides yes or no, so the vocabulary head runs on that
            # one position. Scoring every position, and letting the MPS allocator keep each
            # batch shape it has seen, grew the 4B model to 23 GB on the pilot.
            hidden = self._model.model(**inputs).last_hidden_state[:, -1, :]
            logits = self._model.lm_head(hidden).float()
            scores.extend((logits[:, self._yes] - logits[:, self._no]).cpu().tolist())
            del inputs, hidden, logits
            if self._device == "mps":
                torch.mps.empty_cache()
        return scores


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--models", nargs="+", default=list(MODELS))
    parser.add_argument("--styles", nargs="+", default=["tus"])
    parser.add_argument("--max-index", type=int, default=0)
    args = parser.parse_args()
    all_pools = pools(max_index=args.max_index)
    for name in args.models:
        model = QwenReranker(HOME / "models" / MODELS[name])
        for style in args.styles:
            run: dict[str, list[tuple[str, float]]] = {}
            millis: dict[str, float] = {}
            for p in all_pools:
                started = time.perf_counter()
                scores = model.score(p.query, [text_of(c, style) for c in p.candidates])
                millis[p.id] = (time.perf_counter() - started) * 1000
                run[p.id] = [(c.url, s) for c, s in ordered(p, scores)]
            save(f"{name}.{style}", run, millis)
        del model
        torch.mps.empty_cache()
    return 0


if __name__ == "__main__":
    sys.exit(main())
