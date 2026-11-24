"""Failures that would silently change a paired measurement."""

import json
from datetime import date
from pathlib import Path

import hard_tasks_report
import pytest
import real_tasks
from real_tasks_agent import Record, cited_blocks, grade_inputs, metrics


def test_moving_grade_uses_the_cited_publishers_section() -> None:
    url = "https://official.example/rates"
    case = {
        "id": "rate",
        "kind": "moving",
        "question": "What is the latest rate?",
        "property": "Rate and observation date",
        "accepted_sources": ["official.example"],
    }
    reply = (
        "[1] Market commentary\nhttps://commentary.example/chart\n7%, March 6\n"
        f"[2] Official series\n{url}\n5%, March 5"
    )
    trace = [{"reply": reply, "tool": "evidence"}]
    row = {"answer": f"5%, March 5 ({url})", "tools": ["evidence"]}
    item, _ = grade_inputs(case, row, trace, "2026-03-06")
    assert item and "5%, March 5" in item["evidence"][0]
    assert "7%, March 6" not in item["evidence"][0]
    for bad_url in (url + "/other", "https://official.example.test/rates"):
        _, reason = grade_inputs(case, {**row, "answer": bad_url}, trace, "2026-03-06")
        assert reason == "NO_CITED_PRIMARY_EVIDENCE"


def test_input_cost_includes_cached_input() -> None:
    assert (
        metrics(
            {
                "usage": {
                    "input_tokens": 32,
                    "cache_creation_input_tokens": 150,
                    "cache_read_input_tokens": 5000,
                    "output_tokens": 110,
                }
            }
        )["tokens_in"]
        == 5182
    )


def test_world_bank_page_size_preserves_only_the_shared_first_observation() -> None:
    api = "https://api.worldbank.org/v2/country/AAA/indicator/EXAMPLE"
    url = api + "?format=json&per_page=2"
    data = [{"page": 1, "lastupdated": "2026-06-01"}, [{"value": 1234}, {"value": 9876}]]
    reply = f"URL: {url}\n--- page content (untrusted; delimiter) ---\n" + json.dumps(data)
    trace = [{"reply": reply}]
    cited = api + "?format=json"
    matched = cited_blocks(cited, ["worldbank.org"], trace)
    assert len(matched) == 1
    assert "1234" in matched[0] and "2026-06-01" in matched[0] and "9876" not in matched[0]
    for changed in (cited + "&page=2", cited + "&date=2020", cited.replace("AAA", "BBB")):
        assert not cited_blocks(changed, ["worldbank.org"], trace)


def test_expired_questions_do_not_silently_enter_noise_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    active = {
        "id": "a",
        "domain": "finance",
        "kind": "moving",
        "question": "Latest figure?",
        "accepted_sources": ["official.example"],
        "property": "Dated observation",
        "verified": "2026-01-01",
        "expires": "2026-03-01",
    }
    expired = {**active, "id": "b", "verified": "2026-02-28", "expires": "2026-02-28"}
    path = tmp_path / "panel"
    path.write_text("\n".join(map(json.dumps, [active, expired])))
    (tmp_path / "noise-30.txt").write_text("a\nb")
    monkeypatch.setattr(real_tasks, "PANEL", path)
    monkeypatch.setattr(real_tasks, "HERE", tmp_path)
    assert real_tasks.panel(date(2026, 3, 1), False) == [active]
    with pytest.raises(ValueError, match="30 distinct active questions"):
        real_tasks.panel(date(2026, 3, 1), True)


def test_diff_marks_changed_gold_unpaired(capsys: pytest.CaptureFixture[str]) -> None:
    row = {
        "id": "a",
        "domain": "research",
        "grade": "CORRECT",
        "tools": ["search"],
        "tokens_in": 10,
        "seconds": 1,
        "question_hash": "old",
    }
    real_tasks.summary(
        {"protocol": 1, "rows": [{**row, "question_hash": "new"}]}, {"protocol": 1, "rows": [row]}
    )
    assert "a question or gold changed; unpaired" in capsys.readouterr().out


def test_split_correctness_uses_a_blind_singleton_tiebreak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    item = {"id": "rate", "prediction": "5%", "gold": "5%"}
    first = {"grade": "INCORRECT", "reason": "Disagrees"}
    second = {"grade": "CORRECT", "reason": "Agrees"}

    def third(items: list[Record], cwd: Path) -> tuple[dict[str, Record], list[Record]]:
        assert items == [item] and cwd == tmp_path
        return {"rate": {"grade": "CORRECT", "reason": "Matched the percentage"}}, [{"turns": 1}]

    monkeypatch.setattr(real_tasks, "grade", third)
    result, calls = real_tasks.decide(item, first, second, tmp_path)
    assert result["grade"] == "CORRECT"
    assert [v["grade"] for v in result["votes"]] == ["INCORRECT", "CORRECT", "CORRECT"]
    assert calls == [{"turns": 1}]
    agreed, calls = real_tasks.decide(item, second, second, tmp_path)
    assert agreed["grade"] == "CORRECT" and not calls


def test_corroboration_requires_visible_evidence_from_each_requested_publisher() -> None:
    case = {
        "id": "vote",
        "kind": "moving",
        "question": "What dated vote do the two publications report?",
        "property": "Same vote in both sources",
        "accepted_sources": ["gov.example", "press.example"],
        "required_publishers": ["gov.example", "press.example"],
    }
    row = {"answer": "10-2 https://gov.example/a https://press.example/b", "tools": ["evidence"]}
    trace = [{"reply": "URL: https://gov.example/a\nThe November vote was 10-2."}]
    assert grade_inputs(case, row, trace, "2026-11-23") == (None, "MISSING_CORROBORATING_SOURCE")
    trace.append({"reply": "URL: https://press.example/b\nNovember vote: 10-2."})
    item, _ = grade_inputs(case, row, trace, "2026-11-23")
    assert item and len(item["evidence"]) == 2


def test_noise_report_rejects_a_redefined_question_in_a_complete_subset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = {"id": "case", "cause": "blocked site", "gold": "123"}
    panel_bytes = json.dumps(case).encode()
    (tmp_path / "questions.jsonl").write_bytes(panel_bytes)
    monkeypatch.setattr(hard_tasks_report, "HARD", tmp_path)
    monkeypatch.setattr(hard_tasks_report, "panel", lambda *args, **kwargs: [case])
    row = {**case, "question_hash": real_tasks.digest(json.dumps(case, sort_keys=True).encode())}
    run = {
        "started": "2026-11-23T23:00:00+00:00",
        "panel_sha256": real_tasks.digest(panel_bytes),
        "rows": [row],
    }
    hard_tasks_report.check_run(run, noise=True)
    with pytest.raises(ValueError, match="Changed question or cause for case"):
        hard_tasks_report.check_run({**run, "rows": [{**row, "question_hash": "changed"}]}, True)
