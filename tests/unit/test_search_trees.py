"""The stored tree model: evaluation, validation, and the export it is written by."""

import math
from typing import Any

import pytest
from evals.ranking.tree_export import export_model, export_tree
from pydantic import ValidationError

from hearth.search.trees import ModelPayload, TreeModel


def model(*trees: dict[str, Any], features: tuple[str, ...] = ("a", "b")) -> TreeModel:
    payload = {
        "version": 1,
        "trained": "2026-11-17",
        "engines": ["yahoo"],
        "features": list(features),
        "trees": list(trees),
    }
    return TreeModel(ModelPayload.model_validate(payload))


def stump(
    feature: int, threshold: float, left: float, right: float, missing_left: bool
) -> dict[str, Any]:
    return {
        "feature": [feature], "threshold": [threshold], "left": [-1], "right": [-2],
        "missing_left": [missing_left], "leaf": [left, right],
    }  # fmt: skip


def test_a_value_at_the_threshold_goes_left_and_trees_add_up() -> None:
    scorer = model(stump(0, 0.5, left=1.0, right=10.0, missing_left=True),
                   stump(1, 2.0, left=100.0, right=1000.0, missing_left=False))  # fmt: skip

    scores = scorer.score([{"a": 0.5, "b": 2.0}, {"a": 0.51, "b": 2.01}])

    assert scores == (101.0, 1010.0)


def test_a_missing_value_follows_the_nodes_own_direction() -> None:
    scorer = model(stump(0, 0.5, left=1.0, right=10.0, missing_left=True),
                   stump(1, 2.0, left=100.0, right=1000.0, missing_left=False))  # fmt: skip

    # NaN is missing, and so is a feature the row does not carry at all.
    assert scorer.score([{"a": math.nan, "b": math.nan}, {}]) == (1001.0, 1001.0)


def test_a_deeper_tree_and_a_tree_that_is_one_leaf() -> None:
    deep = {
        "feature": [0, 1], "threshold": [0.0, 5.0], "left": [1, -1], "right": [-3, -2],
        "missing_left": [False, False], "leaf": [1.0, 2.0, 3.0],
    }  # fmt: skip
    leaf_only = {"feature": [], "threshold": [], "left": [], "right": [], "missing_left": [],
                 "leaf": [0.25]}  # fmt: skip
    scorer = model(deep, leaf_only)

    assert scorer.score([{"a": -1, "b": 5}, {"a": -1, "b": 6}, {"a": 1, "b": 0}]) == (
        1.25,
        2.25,
        3.25,
    )


@pytest.mark.parametrize(
    "broken",
    [
        {"left": [0]},  # a node that is its own child would never finish
        {"right": [-3]},  # a leaf that does not exist
        {"threshold": [0.5, 0.7]},  # arrays of different lengths
        {"feature": [2]},  # a feature the model does not name
        {"leaf": []},
    ],
)
def test_a_malformed_tree_is_refused_when_loaded(broken: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        model({**stump(0, 0.5, 1.0, 2.0, True), **broken})


def split(feature: int, threshold: float, left: dict[str, Any], right: dict[str, Any],
          missing: str = "NaN", default_left: bool = True) -> dict[str, Any]:  # fmt: skip
    """A split node as LightGBM's dump_model writes it."""
    return {
        "split_feature": feature, "threshold": threshold, "decision_type": "<=",
        "default_left": default_left, "missing_type": missing,
        "left_child": left, "right_child": right,
    }  # fmt: skip


def test_export_turns_a_lightgbm_dump_into_a_model_that_scores_the_same() -> None:
    structure = split(
        0, 0.5,
        left=split(1, -1.0, {"leaf_value": 1.0}, {"leaf_value": 2.0}, missing="None"),
        right={"leaf_value": 3.0},
        default_left=False,
    )  # fmt: skip
    dump = {"tree_info": [{"tree_structure": structure}, {"tree_structure": {"leaf_value": 0.5}}]}

    payload = export_model(dump, ["a", "b"], ("yahoo",), notes="test")
    scorer = TreeModel(ModelPayload.model_validate(payload))

    assert payload["trees"][0]["left"] == [1, -1] and payload["trees"][0]["right"] == [-3, -2]
    assert scorer.score([{"a": 0.0, "b": -2.0}, {"a": 0.0, "b": 0.0}, {"a": 1.0, "b": 0.0}]) == (
        1.5,
        2.5,
        3.5,
    )
    # A split that saw missing values sends them its default way; LightGBM reads a missing
    # value as 0 at a split that saw none, and 0 is above this -1.0 threshold.
    assert scorer.score([{"a": math.nan, "b": 0.0}, {"a": 0.0, "b": math.nan}]) == (3.5, 2.5)


def test_export_refuses_a_split_hearth_cannot_evaluate() -> None:
    categorical = {**split(0, 1.0, {"leaf_value": 1.0}, {"leaf_value": 2.0}), "decision_type": "=="}
    zero_as_missing = split(0, 1.0, {"leaf_value": 1.0}, {"leaf_value": 2.0}, missing="Zero")

    for structure in (categorical, zero_as_missing):
        with pytest.raises(ValueError, match="unsupported split"):
            export_tree(structure)
