"""A stored run uses the daemon's listing and filter order and keeps ungraded changes."""

import json
from pathlib import Path

import pytest
from evals.ranking import pool, replay


async def test_pool_replay_filters_before_taking_ten_and_uses_plain_words() -> None:
    row = {
        "q": "blue otter site:example.org",
        "engines": {
            "duckduckgo plain": {
                "results": [
                    {"url": "https://other.example/otter", "title": "Blue otter", "snippet": ""},
                    {"url": "https://example.org/guide", "title": "Blue otter", "snippet": ""},
                ]
            }
        },
    }
    client = replay.offline_client()
    try:
        assert await replay.replay(client, row) == ["https://example.org/guide"]
    finally:
        await client.close()


def test_paired_score_reports_incomplete_pool_changes_without_printing_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(pool, "HOME", tmp_path)
    judgments = tmp_path / "judgments"
    judgments.mkdir()
    for qid in ("pub-1", "pub-2"):
        (judgments / f"{qid}.json").write_text(json.dumps({"a": {"grade": 3}, "b": {"grade": 1}}))
    before, after, changes = (tmp_path / name for name in ("before", "after", "changes"))
    for path, reverse in ((before, False), (after, True)):
        run = {}
        for qid, urls in [("pub-1", ["a", "b"]), ("pub-2", ["a", "unjudged-secret"])]:
            run[qid] = {
                "category": "docs",
                "pool": "digest",
                "day": "2026-01-02",
                "urls": urls[::-1] if reverse else urls,
            }
        path.write_text(json.dumps(run))
    replay.compare(before, after, changes)
    out = capsys.readouterr().out
    assert out.count("overall  1 ") == 2 and "unjudged-secret" not in out
    assert "URL nDCG@10" in out and "Distinct-text nDCG@10" in out
    assert [json.loads(line)["id"] for line in changes.read_text().splitlines()] == [
        "pub-1",
        "pub-2",
    ]
    replay.compare(before, after, changes, judged_only=True)
    assert "overall  2 " in capsys.readouterr().out
