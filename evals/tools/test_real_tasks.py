"""Failures that would silently change a paired measurement."""

import json
from datetime import date
from pathlib import Path

import hard_tasks_report
import pytest
import real_tasks
from real_tasks_agent import Record, cited_blocks, grade_inputs, metrics, read_calls
from real_tasks_providers import ALLOWED
from real_tasks_tavily import rejected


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
    assert item["run_date"] == "2026-03-06"
    overnight = {**row, "started_question": "2026-03-07T00:01:00+00:00"}
    item, _ = grade_inputs(case, overnight, trace, "2026-03-06")
    assert item and item["run_date"] == "2026-03-07"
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


@pytest.mark.parametrize(
    ("tool", "reply"),
    [
        (
            "mcp__tavily__tavily_search",
            "Answer: 9%\nDetailed Results:\n\nTitle: Rate notice\nID: 123\n"
            "URL: https://official.example/rate\nContent: March 5 rate 5%\n\n"
            "Title: March 6 rate 9%\nURL: https://other.example/story\nContent: other\n",
        ),
        (
            "mcp__ddg__search",
            "Found 2 search results:\n\n1. Rate notice\n   URL: https://official.example/rate\n"
            "   Summary: March 5 rate 5%\n\n2. March 6 rate 9%\n   URL: https://other.example/story\n"
            "   Summary: other",
        ),
        (
            "mcp__fetch__fetch",
            "Contents of https://official.example/rate:\nMarch 5 rate 5%\n"
            "See also https://other.example/story",
        ),
    ],
)
def test_rival_evidence_is_bound_to_a_single_result(tool: str, reply: str) -> None:
    call = {"tool": tool, "reply": reply}
    blocks = cited_blocks("https://official.example/rate", ["official.example"], [call])
    assert len(blocks) == 1 and "March 5 rate 5%" in blocks[0] and "9%" not in blocks[0]
    assert not cited_blocks("https://official.example/else", ["official.example"], [call])
    assert not cited_blocks(
        "https://official.example/rate", ["official.example"], [{**call, "error": True}]
    )


def test_tavily_extract_world_bank_equivalence_limits_the_shared_data() -> None:
    url = "https://api.worldbank.org/v2/country/AAA/indicator/SERIES?format=json"
    payload = json.dumps([{"page": 1, "lastupdated": "March 5"}, [{"value": 123}, {"value": 987}]])
    reply = f"Detailed Results:\n\nTitle: undefined\nURL: {url}&per_page=5\nContent: undefined\nRaw Content: {payload}"
    trace = [{"tool": "mcp__tavily__tavily_extract", "reply": reply}]
    evidence = cited_blocks(url, ["worldbank.org"], trace)
    assert len(evidence) == 1 and "123" in evidence[0] and "987" not in evidence[0]
    assert not cited_blocks(url.replace("AAA", "BBB"), ["worldbank.org"], trace)


def test_ddg_structured_text_is_decoded_before_matching_cited_results() -> None:
    reply = json.dumps(
        {
            "result": "Found 1 search results:\n\n1. Notice\n   URL: https://city.example/notice\n   Summary: The event is on March 8."
        }
    )
    blocks = cited_blocks(
        "https://city.example/notice",
        ["city.example"],
        [{"tool": "mcp__ddg__search", "reply": reply}],
    )
    assert len(blocks) == 1 and "March 8" in blocks[0]


def test_resume_recovers_complete_pairs_and_leaves_partial_group_for_inspection(
    tmp_path: Path,
) -> None:
    old = tmp_path / "old"
    dirs = {a: tmp_path / "new" / a for a in ("hearth", "ddg")}
    manifest = {"revision": "111", "started": "t1", "protocol": 3}
    cases = [{"id": "a"}, {"id": "b"}]
    for arm, directory in dirs.items():
        (directory / "traces").mkdir(parents=True)
        src = old / arm
        (src / "traces").mkdir(parents=True)
        rows = []
        for case in cases if arm == "hearth" else cases[:1]:
            qid = case["id"]
            rows.append(
                {
                    "id": qid,
                    "arm": arm,
                    "started_question": "t1",
                    "question_hash": real_tasks.digest(json.dumps(case, sort_keys=True).encode()),
                }
            )
            (src / "traces" / f"{qid}.json").write_text("[]")
        (src / "answers.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (old / "manifest.json").write_text(json.dumps(manifest))
    result = real_tasks.resume_prefix(old, dirs, cases, {**manifest, "started": "t2"})
    assert {a: [r["id"] for r in rows] for a, rows in result.items()} == {
        "hearth": ["a"],
        "ddg": ["a"],
    }
    assert (old / "hearth/traces/b.json").exists() and not (
        dirs["hearth"] / "traces/b.json"
    ).exists()
    with pytest.raises(ValueError, match="different panel, revision"):
        real_tasks.resume_prefix(old, dirs, cases, {**manifest, "revision": "222"})


def test_unavailable_name_can_only_be_retained_as_a_rejected_call() -> None:
    init = {"type": "system", "subtype": "init", "tools": ALLOWED["ddg"]}
    attempted = {
        "message": {"content": [{"type": "tool_use", "id": "1", "name": "fetch", "input": {}}]}
    }
    rejected = {
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "1",
                    "content": "No such tool available: fetch",
                    "is_error": True,
                }
            ]
        }
    }
    calls = read_calls([init, attempted, rejected], "ddg")
    assert calls[0]["not_advertised"] and calls[0]["error"]
    with pytest.raises(RuntimeError, match="without a rejection"):
        read_calls([init, attempted], "ddg")
    with pytest.raises(RuntimeError, match="inventory"):
        read_calls([{**init, "tools": [*ALLOWED["ddg"], "Bash"]}], "ddg")


def test_tavily_multiline_title_starts_a_separate_primary_source() -> None:
    reply = (
        "Detailed Results:\n\nTitle: Reseller\nURL: https://shop.example/other\nContent: 999 USD\n"
        "\nTitle: Price tracker\n    |\n    Example Market\nID: 1\nURL: https://market.example/listing\n"
        "Content: undefined\nRaw Content: 12 USD on May 9."
    )
    trace = [{"tool": "mcp__tavily__tavily_extract", "reply": reply}]
    official = cited_blocks("https://market.example/listing", ["market.example"], trace)
    other = cited_blocks("https://shop.example/other", ["shop.example"], trace)
    assert len(official) == 1 and "12 USD" in official[0] and "999 USD" not in official[0]
    assert len(other) == 1 and "12 USD" not in other[0]


@pytest.mark.parametrize(
    "url",
    [
        "/tmp/synthetic-output",
        "file:///tmp/book",
        "https://127.0.0.1/doc",
        "https://service.local/doc",
    ],
)
def test_hosted_extract_rejects_local_references_before_dispatch(url: str) -> None:
    def request(urls: list[str]) -> dict[str, object]:
        return {
            "method": "tools/call",
            "params": {"name": "tavily_extract", "arguments": {"urls": urls}},
        }

    public = "https://example.org/report"
    assert rejected(request([public, url]))
    assert not rejected(request([public, "example.org/report"]))
    assert rejected(
        {
            "method": "tools/call",
            "params": {
                "name": "tavily_search",
                "arguments": {"query": "read /tmp/synthetic-output"},
            },
        }
    )
