"""Cross-encoder rerankers on ONNX Runtime: score (query, text) pairs on the CPU.

Two export shapes exist in the wild and both are handled:
- a classifier export whose output is `logits` (MS MARCO MiniLM, hs-rerank-1);
- an encoder-only export whose output is `last_hidden_state` (the Ettin rerankers). Their
  scoring head (CLS pooling, Dense+GELU, LayerNorm, Dense) ships as separate safetensors
  files and is applied here in numpy. Without it the "scores" are meaningless.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as ort
from safetensors.numpy import load_file
from tokenizers import Tokenizer

_ERF = np.vectorize(math.erf)


@dataclass(frozen=True)
class Head:
    dense: np.ndarray
    norm_weight: np.ndarray
    norm_bias: np.ndarray
    out_weight: np.ndarray
    out_bias: np.ndarray

    def score(self, hidden: np.ndarray) -> np.ndarray:
        pooled = hidden[:, 0, :] @ self.dense.T
        pooled = 0.5 * pooled * (1.0 + _ERF(pooled / math.sqrt(2.0)))
        mean = pooled.mean(axis=-1, keepdims=True)
        variance = pooled.var(axis=-1, keepdims=True)
        normed = (pooled - mean) / np.sqrt(variance + 1e-5) * self.norm_weight + self.norm_bias
        return (normed @ self.out_weight.T + self.out_bias)[:, 0]


def load_head(root: Path) -> Head | None:
    if not (root / "4_Dense" / "model.safetensors").exists():
        return None
    pooling = json.loads((root / "1_Pooling" / "config.json").read_text())
    if pooling.get("pooling_mode") != "cls":
        raise ValueError(f"unsupported pooling {pooling.get('pooling_mode')!r} in {root}")
    dense = load_file(root / "2_Dense" / "model.safetensors")
    norm = load_file(root / "3_LayerNorm" / "model.safetensors")
    out = load_file(root / "4_Dense" / "model.safetensors")
    return Head(
        dense["linear.weight"],
        norm["norm.weight"],
        norm["norm.bias"],
        out["linear.weight"],
        out["linear.bias"],
    )


class OnnxReranker:
    def __init__(
        self,
        root: Path,
        variant: str = "onnx/model.onnx",
        *,
        max_length: int = 256,
        threads: int = 0,
    ) -> None:
        options = ort.SessionOptions()
        if threads:
            options.intra_op_num_threads = threads
        self._session = ort.InferenceSession(
            str(root / variant), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {item.name for item in self._session.get_inputs()}
        self._head = load_head(root)
        output = self._session.get_outputs()[0].name
        if (output == "last_hidden_state") != (self._head is not None):
            raise ValueError(f"{root.name}: output {output!r} does not match the head files")
        self._tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=max_length, strategy="only_second")
        pad = next(
            (
                t
                for t in ("[PAD]", "<pad>", "<|padding|>")
                if self._tokenizer.token_to_id(t) is not None
            ),
            None,
        )
        if pad is None:
            raise ValueError(f"{root.name}: no padding token found")
        self._tokenizer.enable_padding(pad_id=self._tokenizer.token_to_id(pad), pad_token=pad)

    def score(self, query: str, texts: list[str], batch: int = 64) -> list[float]:
        scores: list[float] = []
        for start in range(0, len(texts), batch):
            encoded = self._tokenizer.encode_batch(
                [(query, t) for t in texts[start : start + batch]]
            )
            feed = {
                "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64),
            }
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.array([e.type_ids for e in encoded], dtype=np.int64)
            output = self._session.run(None, feed)[0]
            values = self._head.score(output) if self._head else output[:, 0]
            scores.extend(float(v) for v in values)
        return scores

    def timed(self, query: str, texts: list[str]) -> tuple[list[float], float]:
        started = time.perf_counter()
        scores = self.score(query, texts)
        return scores, (time.perf_counter() - started) * 1000
