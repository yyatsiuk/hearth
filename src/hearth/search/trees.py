"""Score feature rows with a stored gradient-boosted tree model. Pure Python, no numpy.

The model is trained offline (`evals/ranking/train.py`, LightGBM) and stored as JSON.
Evaluating it needs only comparisons and additions, so hearth carries no machine-learning
dependency. An `evidence` call orders its results again after each engine's answer, so the
trees are not walked one by one: see `_Forest`.
"""

import math
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property, reduce
from operator import add, getitem
from struct import Struct

from pydantic import BaseModel, ConfigDict, model_validator

# A tree's leaves are read back as the bits of one C integer (`_Forest`).
MOST_LEAVES = 64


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
        if len(_leaves(self, 0)) > MOST_LEAVES:
            raise ValueError("tree has too many leaves")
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

    @cached_property
    def _forest(self) -> "_Forest":
        return _Forest(self.payload.trees)

    def score(self, rows: Sequence[Mapping[str, float]]) -> tuple[float, ...]:
        """One score per row; higher is better. A feature a row lacks is missing."""
        names, nan, forest = self.payload.features, math.nan, self._forest
        shared, left = forest.every_leaf, [forest.every_leaf] * len(rows)
        for index, reachable in forest.features.items():
            name = names[index]
            values = [row.get(name, nan) for row in rows]
            masks = {value: reachable(value) for value in set(values)}
            if len(masks) == 1:  # what is true of the whole search, and pages not read
                shared &= next(iter(masks.values()))
            else:
                left = [leaves & masks[value] for leaves, value in zip(left, values, strict=True)]
        return tuple(forest.total(leaves & shared) for leaves in left)


class _Reachable:
    """One feature's nodes in every tree: the leaves that a value of it can still reach."""

    def __init__(self, nodes: Sequence[tuple[float, bool, int, int]], every_leaf: int) -> None:
        """`nodes` are (threshold, missing goes left, leaves on the left, leaves on the right)."""
        self._thresholds = sorted({threshold for threshold, *_ in nodes})
        self._missing = every_leaf
        for _, missing_left, left, right in nodes:
            self._missing &= ~(right if missing_left else left)
        # A value at or below every threshold goes left everywhere; each threshold it passes
        # turns that threshold's nodes to the right.
        turned = dict.fromkeys(self._thresholds, every_leaf)
        whole = every_leaf
        for threshold, _, left, _ in nodes:
            turned[threshold] &= ~left
        self._passed = [every_leaf]
        for threshold in self._thresholds:
            whole &= turned[threshold]
            self._passed.append(whole)

    def __call__(self, value: float) -> int:
        if math.isnan(value):
            return self._missing
        return self._passed[bisect_left(self._thresholds, value)]


class _Forest:
    """Every tree at once, as in QuickScorer (Lucchese et al., SIGIR 2015).

    A tree's leaves are bits of one number, from its leftmost leaf up, and the trees stand
    beside each other in it. A node whose test fails rules out the leaves on its left; of the
    leaves no node rules out, the leftmost is the one a walk from the root ends on. So a row is
    one AND per feature instead of a walk down each of 200 trees.
    """

    def __init__(self, trees: Sequence[TreePayload]) -> None:
        wide = max((len(_leaves(tree, 0)) for tree in trees), default=1) > MOST_LEAVES // 2
        self._split = Struct(f"<{len(trees)}{'Q' if wide else 'I'}")
        bits = MOST_LEAVES if wide else MOST_LEAVES // 2
        self._values: list[dict[int, float]] = []
        nodes: dict[int, list[tuple[float, bool, int, int]]] = {}
        self.every_leaf = self._first = 0
        for place, tree in enumerate(trees):
            shift = place * bits
            order = _leaves(tree, 0)
            self._first |= 1 << shift
            self.every_leaf |= ((1 << len(order)) - 1) << shift
            self._values.append({1 << bit: tree.leaf[leaf] for bit, leaf in enumerate(order)})
            _collect(tree, 0, shift, nodes)
        self.features = {
            feature: _Reachable(found, self.every_leaf) for feature, found in sorted(nodes.items())
        }

    def total(self, reachable: int) -> float:
        """The sum of each tree's leftmost reachable leaf, in the order of the trees."""
        # Each tree keeps at least one leaf, so taking one from each borrows from no other.
        leftmost = reachable & ~(reachable - self._first)
        chosen = self._split.unpack(leftmost.to_bytes(self._split.size, "little"))
        # Added one by one: `sum` rounds floats in another way since Python 3.12.
        return reduce(add, map(getitem, self._values, chosen), 0.0)


def _leaves(tree: TreePayload, node: int) -> list[int]:
    """The leaves below a node, from left to right."""
    if node < 0 or not tree.feature:
        return [max(-node - 1, 0)]
    return _leaves(tree, tree.left[node]) + _leaves(tree, tree.right[node])


def _collect(
    tree: TreePayload, node: int, shift: int, nodes: dict[int, list[tuple[float, bool, int, int]]]
) -> int:
    """Files each node of a tree under its feature; returns how many leaves stand below."""
    if node < 0 or not tree.feature:
        return 1
    left = _collect(tree, tree.left[node], shift, nodes)
    right = _collect(tree, tree.right[node], shift + left, nodes)
    nodes.setdefault(tree.feature[node], []).append(
        (
            tree.threshold[node],
            tree.missing_left[node],
            ((1 << left) - 1) << shift,
            ((1 << right) - 1) << (shift + left),
        )
    )
    return left + right
