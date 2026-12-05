"""A change to a reading's source invalidates it, including shared extraction helpers."""

from pathlib import Path

import pytest

from hearth.cache import store as cache


def test_installed_reader_inputs_produce_an_epoch() -> None:
    assert cache.reader_epoch.__wrapped__() != "unknown"


@pytest.mark.parametrize(
    "reader_input",
    [
        "temporal.py",
        "temporal_projection.py",
        "text/article_datelines.py",
        "text/period_text.py",
        "text/page_date_context.py",
        "engine/browser/ad_hosts.txt",
        "output/abstract_access_phrases.txt",
        "output/sections.py",
        "answers/passages/table_headers.py",
        "structured/tree.py",
        "cache/inputs.py",
        "offers/availability/public_page.py",
    ],
)
def test_epoch_tracks_reader_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader_input: str
) -> None:
    for name in (*cache._READER_FILES, "engine/reader.py", reader_input):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("original")
    monkeypatch.setattr(cache, "__file__", str(tmp_path / "cache/store.py"))
    # Recompute as a new daemon would, without replacing the process-wide cached value.
    epoch = cache.reader_epoch.__wrapped__
    baseline = epoch()
    assert baseline != "unknown"
    (tmp_path / "cli").mkdir()
    (tmp_path / "cli/__init__.py").write_text("changed")
    assert epoch() == baseline
    (tmp_path / reader_input).write_text("changed")
    assert epoch() != baseline
