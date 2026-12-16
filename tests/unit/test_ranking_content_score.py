"""Copies keep their rank and contribute gain only on the first occurrence."""

import json
from pathlib import Path

import pytest
from evals.ranking import pool
from evals.ranking.content_score import content_ndcg, stored_text_key
from evals.ranking.score import ndcg


def test_text_identity_uses_the_pair_audits_normalized_markdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pool, "HOME", tmp_path)
    (tmp_path / "pages").mkdir()
    for url, text in {
        "a": "## Diagram mermaid-123\n[manual](guide_(one))   Text",
        "b": "## Diagram mermaid-7  [manual](other)\nText",
        "c": "## Diagram mermaid-7 [memo](other) Text",
        "empty": "  \n",
    }.items():
        pool.page_path(url).write_text(json.dumps({"markdown": text}), encoding="utf-8")
    assert stored_text_key("a") == stored_text_key("b") != stored_text_key("c")
    assert stored_text_key("empty") is stored_text_key("missing") is None


def test_copy_gain_and_ideal_use_distinct_text_and_keep_the_slots() -> None:
    grades = {"low": 1, "high": 3, "no-body": 2, "absent": 2}
    texts: dict[str, bytes | None] = {
        "low": b"same",
        "high": b"same",
        "no-body": None,
        "absent": None,
    }
    first = ["low", "high", "no-body", "absent"]
    assert content_ndcg(first, grades, texts) == ndcg([1, 0, 2, 2], [3, 2, 2], 10)
    assert content_ndcg(["high", "no-body", "absent"], grades, texts) == 1.0


def test_omitted_ungraded_copy_does_not_consume_the_judged_pages_gain() -> None:
    assert (
        content_ndcg(["unknown", "judged"], {"judged": 3}, {"judged": b"body", "unknown": b"body"})
        == 1.0
    )
