"""Recheck the frozen shop and refusing-page questions through the gold window."""

import json
import random
import sys
from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
from evals.capability import capture_bench, refresh, runtime
from evals.capability.network import Network, Reject, Rules
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from evals.capability.shops_b3 import PageView, SpecRow
from evals.capability.tasks import Record, read_jsonl, write_jsonl

URL = "https://draw.example/item"
LENGTH = SpecRow("Length", "40 mm")
FINISH = SpecRow("Finish", "satin")


def _page(*specs: SpecRow) -> PageView:
    return PageView(URL, "Bolt", specs, None, None, text="The bolt is 40 mm long.")


def _source(root: Path) -> LiveSource:
    return LiveSource(Network(root, Rules((), frozenset())), date(2026, 12, 12))


def _draw(root: Path, row: str) -> Record:
    source = _source(root)
    source.chromium = lambda _url: {"status": 403, "text": "", "plain": "", "plain_status": 403}
    source.page_view = lambda _url: _page(FINISH, LENGTH)
    url, evidence = source.capture(row, 1, Candidate(URL), random.Random(0))
    task = {
        "id": f"{row}-01",
        "row": row,
        "url": url,
        "question": "How long is the bolt?",
        "gold": "40 mm",
        "locator": evidence["locator"],
        "valid_as_of": evidence["valid_as_of"],
    }
    source.kept(task)
    return task


@pytest.mark.parametrize("row", ["W1", "W2"])
def test_refresh_check_reads_fresh_gold_at_the_drawn_locator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: str
) -> None:
    task = _draw(tmp_path, row)
    tasks, out = tmp_path / "tasks.jsonl", tmp_path / "before.jsonl"
    write_jsonl(tasks, [task])
    (tmp_path / "pin.json").write_text("{}", encoding="utf-8")
    source = _source(tmp_path)
    automated = Mock(return_value={"status": 403, "text": "", "plain": ""})
    source.chromium = automated
    monkeypatch.setattr(LiveSource, "open", Mock(return_value=source))
    # Reordering puts a different specification at the old random index.
    window = Mock(
        return_value=_page(SpecRow("Length", "45 mm"), FINISH) if row == "W1" else _page()
    )
    monkeypatch.setattr(capture_bench, "capture_page", window)
    answer = "45 mm" if row == "W1" else "40 mm"
    monkeypatch.setattr(runtime, "no_tools", Mock(return_value=json.dumps({"gold": answer})))
    args = ["refresh", "check", "--phase", "before", "--as-of", "2026-12-12"]
    args += ["--tasks", str(tasks), "--runtime", str(tmp_path), "--private", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", [*args, "--out", str(out)])

    refresh.main()

    (result,) = read_jsonl(out)
    assert result["status"] == ("changed" if row == "W1" else "valid"), result.get("reason")
    assert result["gold"] == answer
    window.assert_called_once_with(URL)
    automated.assert_not_called()


def test_shop_refresh_never_substitutes_another_specification(tmp_path: Path) -> None:
    task = _draw(tmp_path, "W1")
    recipe = json.loads((tmp_path / "recipes/W1-01.json").read_text(encoding="utf-8"))
    assert recipe["recipe"]["spec_label"] == "Length"
    source = _source(tmp_path)
    for specs in ((FINISH,), (LENGTH, SpecRow("Length", "45 mm"))):
        source.page_view = Mock(return_value=_page(*specs))
        with pytest.raises(Reject, match="missing or ambiguous"):
            source.refresh(task)


def test_old_shop_recipe_uses_the_label_in_the_task_locator(tmp_path: Path) -> None:
    task = _draw(tmp_path, "W1")
    path = tmp_path / "recipes/W1-01.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(record | {"recipe": {}}), encoding="utf-8")
    source = _source(tmp_path)
    source.page_view = lambda _url: _page(LENGTH, FINISH)
    assert source.refresh(task)["answer"] == "40 mm"
