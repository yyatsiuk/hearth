"""Frozen sample identity, matching order and publisher drift. All rows are invented."""

import hashlib
import tempfile
from pathlib import Path

import pytest
from evals.neutral import sample as sample_module
from evals.neutral.fetch_questions import match_rows, write_questions
from evals.neutral.sample import Sample, Source, question_id


def test_identity_hashes_exact_utf8_including_whitespace() -> None:
    text = "  Café clock?\n"
    assert question_id("frames", text) == "frames-" + hashlib.sha256(text.encode()).hexdigest()[:10]
    assert question_id("frames", text) != question_id("frames", text.strip())


def test_rebuild_keeps_sample_order_and_core_membership() -> None:
    one, two = "Copper awning?", " Paper boat?"
    sample = [
        Sample(question_id("frames", two), True),
        Sample(question_id("frames", one), False),
    ]
    rows = [
        Source(question="Unused wheel?", gold="green"),
        Source(question=one, gold="red"),
        Source(question=two, gold="blue"),
    ]
    got = match_rows("frames", sample, rows)
    assert [(r["question"], r["gold"], r["core"]) for r in got] == [
        (two, "blue", True),
        (one, "red", False),
    ]
    with pytest.raises(ValueError, match=r"frames.*publisher.*missing"):
        match_rows("frames", sample, [*rows[:-1], Source(question=two.strip(), gold="blue")])
    with pytest.raises(ValueError, match="duplicate"):
        match_rows("frames", sample, [*rows, Source(question=two, gold="another")])


def test_changed_gold_keeps_previous_file(tmp_path: Path) -> None:
    question = "Colour of the clockwork plum?"
    sample = [Sample(question_id("sealqa", question), True)]
    old = match_rows("sealqa", sample, [Source(question=question, gold="purple")])
    path = tmp_path / "questions.jsonl"
    digest = write_questions(path, old)
    before = path.read_bytes()
    changed = match_rows("sealqa", sample, [Source(question=question, gold="green")])
    with pytest.raises(ValueError, match="changed"):
        write_questions(path, changed, expected=digest)
    assert path.read_bytes() == before


def test_the_temporary_file_is_closed_before_it_replaces_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows cannot rename a file that is still open; other systems would not notice."""
    opened: list[object] = []
    open_at_replace: list[bool] = []
    real_create = tempfile.NamedTemporaryFile
    real_replace = Path.replace

    def create(*args: object, **kwargs: object) -> object:
        handle = real_create(*args, **kwargs)  # type: ignore[call-overload]
        opened.append(handle)
        return handle

    def replace(self: Path, target: Path) -> Path:
        open_at_replace.append(not opened[0].closed)  # type: ignore[attr-defined]
        return real_replace(self, target)

    monkeypatch.setattr(sample_module.tempfile, "NamedTemporaryFile", create)
    monkeypatch.setattr(Path, "replace", replace)
    target = tmp_path / "private" / "out.bin"
    sample_module.write_private(target, b"data")
    assert open_at_replace == [False]
    assert target.read_bytes() == b"data"
    assert [p.name for p in target.parent.iterdir()] == ["out.bin"]
