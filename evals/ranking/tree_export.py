"""Turn a LightGBM model dump into the small JSON that `hearth.search.trees` evaluates."""

from __future__ import annotations

from datetime import date
from typing import Any


def export_tree(structure: dict[str, Any]) -> dict[str, list[Any]]:
    """One tree as parallel arrays; a child below zero is leaf ``-child - 1``."""
    tree: dict[str, list[Any]] = {
        "feature": [], "threshold": [], "left": [], "right": [], "missing_left": [], "leaf": [],
    }  # fmt: skip

    def walk(node: dict[str, Any]) -> int:
        if "split_feature" not in node:
            tree["leaf"].append(node["leaf_value"])
            return -len(tree["leaf"])
        if node["decision_type"] != "<=" or node["missing_type"] not in ("NaN", "None"):
            raise ValueError(f"unsupported split: {node['decision_type']} {node['missing_type']}")
        index = len(tree["feature"])
        tree["feature"].append(node["split_feature"])
        tree["threshold"].append(node["threshold"])
        # LightGBM reads a missing value as 0 at a split that saw none in training.
        saw_missing = node["missing_type"] == "NaN"
        tree["missing_left"].append(node["default_left"] if saw_missing else node["threshold"] >= 0)
        tree["left"].append(0)
        tree["right"].append(0)
        tree["left"][index] = walk(node["left_child"])
        tree["right"][index] = walk(node["right_child"])
        return index

    walk(structure)
    return tree


def export_model(
    dump: dict[str, Any], features: list[str], engines: tuple[str, ...], notes: str
) -> dict[str, Any]:
    return {
        "version": 1,
        "trained": date.today().isoformat(),
        "engines": list(engines),
        "features": features,
        "trees": [export_tree(info["tree_structure"]) for info in dump["tree_info"]],
        "notes": notes,
    }
