"""Score feature rows with a stored gradient-boosted tree model. Pure Python, no numpy.

The model is trained offline (`evals/ranking/train.py`, LightGBM) and stored as JSON.
Evaluating it needs only comparisons and additions, so hearth carries no machine-learning
dependency: a search of 40 results walks 200 small trees per result in a few milliseconds.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, model_validator


class TreePayload(BaseModel):
    """One tree as stored. Node 0 is the root; a child below zero is leaf ``-child - 1``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature: tuple[int, ...]
    threshold: tuple[float, ...]
    left: tuple[int, ...]
    right: tuple[int, ...]
    # Where a missing value goes at each node.
    missing_left: tuple[bool, ...]
    leaf: tuple[float, ...]

    @model_validator(mode="after")
    def consistent(self) -> "TreePayload":
        nodes = len(self.feature)
        if not all(
            len(part) == nodes
            for part in (self.threshold, self.left, self.right, self.missing_left)
        ):
            raise ValueError("tree arrays differ in length")
        if not self.leaf:
            raise ValueError("tree has no leaf")
        for node, children in enumerate(zip(self.left, self.right, strict=True)):
            for child in children:
                # A child is a later node, so a walk always ends, or an existing leaf.
                if not (node < child < nodes or -len(self.leaf) <= child < 0):
                    raise ValueError("tree child out of range")
        return self


class ModelPayload(BaseModel):
    """The stored model: the features it reads, by name, and its trees."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int
    trained: str
    engines: tuple[str, ...]
    features: tuple[str, ...]
    trees: tuple[TreePayload, ...]
    notes: str = ""

    @model_validator(mode="after")
    def features_exist(self) -> "ModelPayload":
        if any(not 0 <= index < len(self.features) for t in self.trees for index in t.feature):
            raise ValueError("tree reads a feature the model does not name")
        return self


@dataclass(frozen=True)
class TreeModel:
    payload: ModelPayload

    @property
    def engines(self) -> tuple[str, ...]:
        return self.payload.engines

    def score(self, rows: Sequence[Mapping[str, float]]) -> tuple[float, ...]:
        """One score per row; higher is better. A feature a row lacks is missing."""
        names = self.payload.features
        nan = math.nan
        return tuple(
            _score([row.get(name, nan) for name in names], self.payload.trees) for row in rows
        )


def _score(values: Sequence[float], trees: Sequence[TreePayload]) -> float:
    total = 0.0
    for tree in trees:
        node = 0 if tree.feature else -1
        while node >= 0:
            value = values[tree.feature[node]]
            missing = math.isnan(value)
            go_left = tree.missing_left[node] if missing else value <= tree.threshold[node]
            node = tree.left[node] if go_left else tree.right[node]
        total += tree.leaf[-node - 1]
    return total
