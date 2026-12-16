"""Export a copied benchmark 3 draw while the original still has slots to fill."""

import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from evals.capability import sample
from evals.capability.network import Network, Page, PoolError, Reject
from evals.capability.pools import LiveSource
from evals.capability.pools_index import WIKIPEDIA_API, Candidate


def _index(self: Network, url: str, *args: Any, **kwargs: Any) -> Page:
    if url.startswith(WIKIPEDIA_API):
        titles = [{"ns": 0, "title": f"Title {i}"} for i in range(5)]
        data = {"query": {"querypage": {"results": titles}}}
    elif "/metadata/" in url:
        data = {"files": [{"format": "Image Container PDF", "name": "sheet.pdf"}]}
    else:
        data = {"response": {"numFound": 1, "docs": [{"identifier": "sheet"}]}}
    return Page(url, 200, {"content-type": "application/json"}, json.dumps(data).encode())


def _snapshot(root: Path) -> dict[Path, tuple[int, bytes]]:
    return {p: (p.stat().st_ino, p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def test_kept_only_stops_before_requesting_another_candidate() -> None:
    source = Mock()
    source.stream.return_value = iter([Candidate("https://draw.example/one")])
    event = {"row": "R5", "ordinal": 1, "attempt": 1, "pool": "wikipedia", "decision": "rejected"}
    forbidden = Mock(side_effect=AssertionError("advanced the draw"))
    assert (
        sample.draw(
            "seed",
            {"R5": ("wikipedia",)},
            source,
            forbidden,
            forbidden,
            restored=[event],
            kept_only=True,
        )
        == []
    )


def test_export_interrupted_row_replays_only_the_copied_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private, copy = tmp_path / "private", tmp_path / "copy"
    full, partial = tmp_path / "full", tmp_path / "partial"
    panels = tmp_path / "evals" / "panels"
    panels.mkdir(parents=True)
    (panels / "sources.json").write_text("[]", encoding="utf-8")
    monkeypatch.setitem(sample.B3, "R3", ("scanned",))
    monkeypatch.setitem(sample.B3, "R5", ("wikipedia",) * 3)

    def run(root: Path, out: Path, *flags: str) -> None:
        args = ["sample", "--design", "b3", "--rows", "R5,R3", "--seed", "0123456789abcdef"]
        args += ["--as-of", "2030-01-01T00:00:00Z", "--runtime", "unused"]
        args += ["--private-evals", str(panels.parent), "--private", str(root), "--out", str(out)]
        monkeypatch.setattr(sys, "argv", [*args, *flags])
        sample.main()

    def author(row: str, n: int, url: str, *args: Any, **kwargs: Any) -> sample.Data:
        return {"id": f"{row}-{n:02}", "row": row, "url": url, "question": "Quelle année?"}

    failures = iter((Reject("no checkable fact"), InterruptedError()))

    def capture(
        self: LiveSource, row: str, n: int, c: Candidate, *args: Any, **kwargs: Any
    ) -> tuple[str, sample.Data]:
        if row == "R5" and n == 3 and (failure := next(failures, None)):
            raise failure
        return c.url, {}

    monkeypatch.setattr(Network, "_curl", _index)
    monkeypatch.setattr(LiveSource, "capture", capture)
    monkeypatch.setattr(sample, "write_task", author)
    with pytest.raises(InterruptedError):
        run(private, full)
    assert not full.exists()
    shutil.copytree(private, copy)
    before = _snapshot(copy)
    forbidden = Mock(side_effect=AssertionError("live work during export"))
    with monkeypatch.context() as offline:
        offline.setattr(Network, "_curl", forbidden)
        offline.setattr(LiveSource, "capture", forbidden)
        offline.setattr(sample, "write_task", forbidden)
        run(copy, partial, "--kept-only")
    assert _snapshot(copy) == before
    run(private, full)
    for name, count in (("tasks.jsonl", 3), ("draw.jsonl", 4)):
        lines = (full / name).read_bytes().splitlines(keepends=True)
        assert len(lines) == count + 1
        assert (partial / name).read_bytes() == b"".join(lines[:count])

    monkeypatch.setattr(Network, "_curl", forbidden)
    journal = copy / "draw-journal.jsonl"
    original = journal.read_bytes()
    journal.write_bytes(original.replace(b'"ordinal": 3', b'"ordinal": 4'))
    with pytest.raises(ValueError, match="draw journal disagrees with the replayed pool"):
        run(copy, partial, "--kept-only")
    journal.write_bytes(original)
    for meta in (copy / "http").glob("*.json"):
        meta.unlink()
    with pytest.raises(PoolError, match="missing cached"):
        run(copy, partial, "--kept-only")
    forbidden.assert_not_called()


@pytest.mark.parametrize(("fetch", "cache_only"), [(False, True), (True, False)])
def test_kept_only_fetches_missing_indexes_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fetch: bool, cache_only: bool
) -> None:
    seen: dict[str, object] = {}

    class Stop(Exception):
        pass

    def opened(*_args: Any, **kwargs: Any) -> None:
        seen.update(kwargs)
        raise Stop

    monkeypatch.setattr(sample.LiveSource, "open", opened)
    flags = ["--kept-only", *(["--fetch-indexes"] if fetch else [])]
    base = ["--seed", "0123456789abcdef", "--as-of", "2030-01-01T00:00:00Z"]
    paths = ["--private", str(tmp_path), "--out", str(tmp_path / "out"), "--runtime", "x"]
    args = sample._parser().parse_args([*base, *paths, *flags])
    with pytest.raises(Stop):
        sample._open_source(args, tmp_path, datetime(2030, 1, 1, tzinfo=UTC))
    assert seen["cache_only"] is cache_only
