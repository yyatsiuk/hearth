import json
import random
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evals.capability.authors import CHECK, MEMORY, WRITER, prepare
from evals.capability.capture_manual import ObservationPending, observe
from evals.capability.draw_pauses import KEPT_FAILING, DownloadPauses
from evals.capability.failure import failure_tag, result_text
from evals.capability.grade import adjudicate, agreement, grade_runs
from evals.capability.grade import main as grade_cli
from evals.capability.grade_adjudicator import validate_queue
from evals.capability.grade_rules import code_hashes, exact_code, exact_url, exact_value
from evals.capability.held_readers import ReplyBook, reading
from evals.capability.invalid import InvalidRun
from evals.capability.network import DownloadFailed, PoolError, Reject, TooManyRequests
from evals.capability.refresh import check, finish, reconcile, set_aside, tiebreak
from evals.capability.refresh_review import resolve
from evals.capability.tasks import Record, Task, read_jsonl, write_jsonl
from evals.capability.tasks_progress import InputsPending, completed


@pytest.mark.parametrize(
    ("actual", "gold", "correct"),
    [
        ("1997.", "1997", True),
        ("1996.", "1997", False),
        ("**42**", "42", True),
        ("**4.2**", "42", False),
        ('"v2.3.1"', "v2.3.1", True),
        ('"v2.3.0"', "v2.3.1", False),
        ("1,200.", "1200", True),
        ("`12.50`", "12.5", True),
        ("4,213 stars.", "4213", True),
        ("4,214 stars.", "4213", False),
        ("12.50 dogs", "12.5", False),
        ("12 releases", "12 stars", False),
        ("03/05/2024", "2024-03-05", False),
        ("3/5/2024", "03/05/2024", True),
        ("13/05/2024", "2024-05-13", True),
        ("05/13/2024", "2024-05-13", True),
        ("03/05/2024", "05/03/2024", False),
        ("8,002", "8002", True),
        ("80,02", "8002", False),
        ("March 4, 2021", "2021-03-04", True),
        ("March 4", "2021-03-04", False),
        ("1.2.3", "1.2.30", False),
        ("4, or possibly 5", "4", False),
        ("Snow  WHITE", "snow white", True),
    ],
)
def test_exact_scalar(actual: str, gold: str, correct: bool) -> None:
    assert exact_value(actual, [gold]) is correct


def test_code_fences_and_indentation() -> None:
    strict, lenient = code_hashes("run():\n  stop()")
    assert exact_code("ANSWER:\n```py\r\n\r\nrun(): \r\n  stop()\r\n```", [strict], [lenient]) == (
        True,
        True,
    )
    assert exact_code("```\nrun():\nstop()\n```", [strict], [lenient]) == (False, True)
    assert exact_code("run():\n  stop()", [strict], [lenient]) == (False, False)


def test_the_same_code_given_twice_counts_as_one_block() -> None:
    """The prompt asks for the block and for a final `ANSWER:` line, so agents often give both."""
    strict, lenient = code_hashes("run():\n  stop()")
    block = "```py\nrun():\n  stop()\n```"
    twice = f"{block}\n\nANSWER:\n{block}"
    assert exact_code(twice, [strict], [lenient]) == (True, True)
    assert exact_code(f"{twice}\n{block}", [strict], [lenient]) == (True, True)


@pytest.mark.parametrize("second", ["run():\nstop()", "run():\n  stop()\n  stop()", "other()"])
def test_two_different_blocks_are_no_exact_answer(second: str) -> None:
    strict, lenient = code_hashes("run():\n  stop()")
    reply = f"```\nrun():\n  stop()\n```\nANSWER:\n```\n{second}\n```"
    assert exact_code(reply, [strict], [lenient]) == (False, False)


def test_a_wrong_block_given_twice_stays_wrong() -> None:
    strict, lenient = code_hashes("run():\n  stop()")
    wrong = "```\nother()\n```"
    assert exact_code(f"{wrong}\nANSWER:\n{wrong}", [strict], [lenient]) == (False, False)


def test_url_script_requires_one_unambiguous_public_page() -> None:
    gold = ["https://docs.example.test/Widget"]
    assert exact_url("http://www.docs.example.test/Widget/?nav=1#alpha", gold)
    assert not exact_url("https://docs.example.test/widget", gold)
    assert not exact_url("https://docs.example.test/Widget or https://abc.example.test/", gold)
    assert not exact_url("https://x@docs.example.test/Widget", gold)


def test_author_checks_assigned_blocks_and_screens_without_gold(tmp_path: Path) -> None:
    url = "https://quarry.example.test/spec"
    seen: list[tuple[str, str]] = []
    evidence = {
        "title": "Workshop manual",
        "blocks": ["The label is Aspen.", "The label is Larch."],
        "locators": ["char 0", "char 20"],
        "locator": "char 0",
        "valid_as_of": "2024-01-01",
    }

    def model(vendor: str, prompt: str, runtime: Path) -> str:
        seen.append((vendor, prompt))
        if prompt.startswith(MEMORY):
            return "I do not know."
        payload = json.loads(prompt.splitlines()[-1])
        if prompt.startswith(WRITER):
            gold = "Aspen" if "Aspen" in payload["block"] else "Larch"
            return json.dumps({"question": "What is the label?", "gold": gold})
        assert prompt.startswith(CHECK)
        return json.dumps({"ok": "Larch" in payload["block"]})

    task = prepare("A1", 1, url, evidence, random.Random(10), invoke=model, runtime=tmp_path)
    assert task["gold"] == "Larch" and task["locator"] == "char 20"
    assert seen[0][0] != seen[1][0] and seen[2][0] == seen[0][0]
    assert seen[-2:] == [("claude", MEMORY + json.dumps(task["question"]))] * 2
    assert "Larch" not in seen[-1][1]


def test_both_memory_answers_are_required_for_rejection(tmp_path: Path) -> None:
    evidence = {
        "blocks": ["bucket=birch"],
        "locator": "bucket",
        "valid_as_of": "2024-01-01",
        "question": "Which tree was recorded?",
        "answer": "birch",
    }

    def screen(replies: list[str]) -> Record:
        def model(vendor: str, prompt: str, runtime: Path) -> str:
            if prompt.startswith(WRITER):
                return '{"question":"Which tree was recorded?","gold":"birch"}'
            return '{"ok":true}' if prompt.startswith(CHECK) else replies.pop(0)

        return prepare(
            "B3",
            1,
            "https://tree.example.test/a",
            evidence,
            random.Random(1),
            invoke=model,
            runtime=tmp_path,
        )

    assert screen(["Birch", "I do not know"])["gold"] == "birch"
    with pytest.raises(Reject, match="memory screen"):
        screen(["Birch", "birch"])


def make_task(row: str = "A1", **overrides: object) -> Task:
    fields = {
        "id": row + "-01",
        "row": row,
        "url": "https://quarry.example.test/doc",
        "question": "Which tree was recorded?",
        "gold": "birch",
        "locator": "char 0",
        "valid_as_of": "2024-01-01",
    }
    return Task.model_validate(fields | overrides)


def run_record(task: Task, **changes: object) -> Record:
    return {
        "id": task.id,
        "row": task.row,
        "arm": "cc_hearth",
        "pass": 1,
        "valid": True,
        "budget_hit": False,
        "call_failed": False,
        "answer": "ANSWER: birch",
        "calls": [
            {
                "tool": "scrape",
                "host": "quarry.example.test",
                "status": "ok",
                "characters": 25,
                "seconds": 2,
            }
        ],
    } | changes


def never_called(vendor: str, prompt: str, runtime: Path) -> str:
    pytest.fail("a model was called unnecessarily")


def test_invalid_runs_and_failed_clients_are_rejected_and_caps_score_no_answer(
    tmp_path: Path,
) -> None:
    task = make_task()
    tasks = {task.id: task}
    with pytest.raises(ValueError, match="invalid"):
        grade_runs(tasks, [run_record(task, valid=False, budget_hit=True)], never_called, tmp_path)
    with pytest.raises(ValueError, match="invalid failed client"):
        grade_runs(tasks, [run_record(task, call_failed=True)], never_called, tmp_path)
    runs = [run_record(task, budget_hit=True, call_failed=True)]
    grades, queue = grade_runs(tasks, runs, never_called, tmp_path)
    assert [r["outcome"] for r in grades] == ["NO ANSWER"]
    assert grades[0]["failure_tag"] == "window or budget ran out"
    assert not queue


def test_blind_disagreement_decisions_are_complete_and_auditable(tmp_path: Path) -> None:
    task = make_task()
    run = run_record(task, answer="ANSWER: a birch tree")
    private = tmp_path / "transcript.jsonl"
    private.write_text('{"type":"assistant","message":{"content":"HTTP 404"}}\n', encoding="utf-8")
    run["transcript_path"] = str(private)

    def grade(vendor: str, prompt: str, runtime: Path) -> str:
        assert "cc_hearth" not in prompt and "transcript" not in prompt
        return json.dumps(
            {"grade": "CORRECT" if vendor == "grok" else "INCORRECT", "cause_correct": None}
        )

    results, queue = grade_runs({task.id: task}, [run], grade, tmp_path)
    assert len(queue) == 1 and results[0]["outcome"] is None
    assert "cc_hearth" not in json.dumps(queue)
    assert str(private) not in json.dumps(results)
    assert results[0]["pending_failure"]["WRONG"] == "page read but answer wrong"
    with pytest.raises(ValueError, match="each"):
        adjudicate(results, [])
    vote = {"review_id": queue[0]["review_id"], "outcome": "CORRECT", "reason": "Names the tree"}
    final = adjudicate(results, [vote])
    assert final[0]["outcome"] == "CORRECT" and final[0]["failure_tag"] is None
    assert final[0]["script"] == "WRONG" and len(final[0]["votes"]) == 2
    assert agreement(final)["human_decisions"] == 1


def test_walled_not_read_is_graded_and_cause_is_separate(tmp_path: Path) -> None:
    task = make_task("C2", cause="generic redirect", gold="The page does not exist.")
    run = run_record(task, answer="ANSWER: NOT READ. It cannot be opened.")
    grades, queue = grade_runs(
        {task.id: task}, [run], lambda *_: '{"grade":"CORRECT","cause_correct":false}', tmp_path
    )
    assert not queue and grades[0]["outcome"] == "CORRECT" and not grades[0]["cause_correct"]


def test_refresh_reconciles_both_values_and_keeps_disappeared_tasks(tmp_path: Path) -> None:
    first = make_task("B3", gold="earlier")
    second = make_task("B6", gold="77")
    tasks = {first.id: first, second.id: second}
    start = datetime(2024, 1, 1, 12, tzinfo=UTC)
    end = start + timedelta(hours=15)

    def fresh(task: Record) -> Record:
        return {"valid_as_of": "2024-01-01", "answer": "quartz" if task["row"] == "B3" else "77"}

    def changed(task: Record) -> Record:
        if task["row"] == "B6":
            raise Reject("gone")
        return {"valid_as_of": "2024-01-02", "answer": "jasper"}

    before = check(tasks, fresh, never_called, tmp_path, "before", lambda: start)
    after = check(tasks, changed, never_called, tmp_path, "after", lambda: end)
    merged, changes = reconcile(tasks, before, after, start, end)
    assert [r["id"] for r in merged] == list(tasks)
    assert merged[0]["gold"] == "quartz" and merged[0]["accepted"] == ["jasper"]
    assert merged[1]["gold"] == "77" and changes[1]["after"]["status"] == "gone"
    with pytest.raises(ValueError, match="24-hour"):
        reconcile(tasks, before, after, start + timedelta(days=2), end + timedelta(days=2))


def test_official_page_uses_headings_and_keeps_other_urls_blind(tmp_path: Path) -> None:
    task = make_task(
        "C1", gold="https://quarry.example.test/doc", title="Woodwork", heading="Timber"
    )
    wrong = "https://stone.example.test/timber"
    observed = []

    def grader(vendor: str, prompt: str, runtime: Path) -> str:
        data = json.loads(prompt.splitlines()[-1])
        assert data["answered_page"]["title"] == "Dictionary"
        assert data["expected_page"]["heading"] == "Timber"
        assert "hearth" not in data["answer"]
        observed.append(vendor)
        return '{"grade":"INCORRECT","cause_correct":null}'

    results, queue = grade_runs(
        {task.id: task},
        [run_record(task, answer=f"hearth returned {wrong}")],
        grader,
        tmp_path,
        lambda url: {"title": "Dictionary", "heading": "Glossary"},
    )
    assert not queue and results[0]["outcome"] == "WRONG" and observed == ["claude", "grok"]


def test_public_code_grade_contains_only_hashes(tmp_path: Path) -> None:
    code = "def colour():\n    return 'violet in invented example'"
    strict, loose = code_hashes(code)
    task = make_task("B5", gold=strict, lenient_hashes=[loose])
    answer = f"ANSWER:\n```py\n{code}\n```"
    results, queue = grade_runs(
        {task.id: task}, [run_record(task, answer=answer)], never_called, tmp_path
    )
    assert not queue and results[0]["outcome"] == "CORRECT" and results[0]["lenient_correct"]
    assert results[0]["answer_hashes"] == {"strict": strict, "lenient": loose}
    assert "violet" not in json.dumps(results)


def test_unverified_after_state_can_be_reviewed_without_dropping_control(tmp_path: Path) -> None:
    task = make_task("C2", gold="The page is missing.", cause="not found")
    tasks = {task.id: task}
    moment = datetime(2024, 1, 1, 12, tzinfo=UTC)

    def recapture(fields: Record) -> Record:
        return {"valid_as_of": "2024-01-01", "cause": "not found"}

    before = check(tasks, recapture, never_called, tmp_path, "before", lambda: moment)
    after = [before[0] | {"status": "unverified", "phase": "after", "reason": "target changed"}]
    review = {
        "id": task.id,
        "state": "readable",
        "gold": "copper",
        "captured_at": moment.isoformat(),
        "reason": "The restored page identifies copper.",
        "evidence_sha256": "a" * 64,
    }
    resolved = resolve(tasks, after, [review])
    public, changes = reconcile(tasks, before, resolved, moment, moment)
    assert public[0]["restored_answers"] == ["copper"]
    assert changes[0]["after"]["manual_review"]["original_check"]["status"] == "unverified"
    assert after[0]["status"] == "unverified"


def test_resuming_refresh_reuses_verified_manual_observation(tmp_path: Path) -> None:
    measured: list[str] = []
    inputs = [{"id": "A1-01"}, {"id": "A1-02"}]
    output = tmp_path / "verified.jsonl"

    def read_once(row: Record) -> Record:
        measured.append(row["id"])
        if len(measured) == 2:
            raise RuntimeError("second ordinary-browser observation is pending")
        return row | {"valid": True}

    with pytest.raises(RuntimeError, match="pending"):
        completed(tmp_path, output, {"phase": "before"}, inputs, read_once)
    assert len(completed(tmp_path, output, {"phase": "before"}, inputs, read_once)) == 2
    assert measured == ["A1-01", "A1-02", "A1-02"]
    with pytest.raises(ValueError, match="inputs"):
        completed(tmp_path, output, {"phase": "after"}, inputs, read_once)


def test_checker_can_reject_conflict_outside_assigned_block(tmp_path: Path) -> None:
    evidence = {
        "blocks": ["Workshop label: Larch."],
        "context_blocks": ["The label is Larch.", "x" * 49000, "Another workshop label is Indigo."],
        "locator": "char 0",
        "valid_as_of": "2024-01-01",
    }
    checked_parts = []

    def model(vendor: str, prompt: str, runtime: Path) -> str:
        data = json.loads(prompt.splitlines()[-1])
        if prompt.startswith(WRITER):
            return '{"question":"Which label does the workshop use?","gold":"Larch"}'
        assert prompt.startswith(CHECK)
        checked_parts.append(data["context"])
        return json.dumps({"ok": "Indigo" not in data["context"]})

    with pytest.raises(Reject, match="cross-vendor"):
        prepare(
            "A2",
            1,
            "https://works.example.test/doc",
            evidence,
            random.Random(1),
            invoke=model,
            runtime=tmp_path,
        )
    assert len(checked_parts) == 2


def test_pinned_model_resolves_only_blind_queue_and_discloses_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = make_task()
    # The vendors disagree. The final adjudicator receives neither their votes nor arm IDs.
    pending, queue = grade_runs(
        {task.id: task},
        [run_record(task, answer="ANSWER: a birch tree")],
        lambda vendor, *_: json.dumps(
            {"grade": "CORRECT" if vendor == "grok" else "INCORRECT", "cause_correct": None}
        ),
        tmp_path,
    )
    out, queue_file, pending_file = [tmp_path / name for name in ("final", "queue", "pending")]
    write_jsonl(queue_file, queue)
    write_jsonl(pending_file, pending)
    (tmp_path / "pin.json").write_text("{}", encoding="utf-8")
    seen = []

    def isolated(vendor: str, prompt: str, runtime: Path) -> str:
        seen.append(vendor)
        assert vendor == "opus" and runtime == tmp_path
        data = json.loads(prompt.splitlines()[-1])
        assert set(data) == {"question", "answer", "gold", "accepted", "locator"}
        assert data["locator"] == task.locator
        assert all(word not in prompt for word in ("cc_hearth", "A1-01", queue[0]["review_id"]))
        return '{"grade":"CORRECT","cause_correct":null,"reason":"Both answers identify birch."}'

    monkeypatch.setattr("evals.capability.runtime.no_tools", isolated)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "grade",
            "adjudicate-model",
            "--grades",
            str(pending_file),
            "--queue",
            str(queue_file),
            "--runtime",
            str(tmp_path),
            "--out",
            str(out),
        ],
    )
    grade_cli()
    grade_cli()
    assert seen == ["opus"]
    (result,) = read_jsonl(out)
    assert result["model_decision"] == {
        "vendor": "claude",
        "model": "claude-opus-5-5",
        "outcome": "CORRECT",
        "cause_correct": None,
        "reason": "Both answers identify birch.",
    }
    assert "human_decision" not in result and result["failure_tag"] is None
    assert agreement([result])["model_decisions"] == agreement([result])["overridden_cases"] == 1
    with pytest.raises(ValueError, match="does not match"):
        validate_queue(pending, [queue[0] | {"gold": "misbound"}])
    with pytest.raises(ValueError):
        validate_queue(pending, [queue[0] | {"arm": "cc_hearth"}])


def test_semantic_agreement_overrides_scalar_script_and_skips_sentence_gold(tmp_path: Path) -> None:
    def agree(vendor: str, prompt: str, runtime: Path) -> str:
        data = json.loads(prompt.splitlines()[-1])
        assert data["answer"] == "It returns a tuple." and "locator" not in data
        return '{"grade":"CORRECT","cause_correct":null}'

    for gold, script in [("tuple", "WRONG"), ("It returns a tuple.", None)]:
        task = make_task(gold=gold)
        answer = (
            "I searched with my built-in tools.\nANSWER: It returns a tuple."
            "\ue200cite\ue202turn1search3\ue201\n\nSources:\n- [Manual](https://manual.example.test)"
        )
        grades, queue = grade_runs(
            {task.id: task}, [run_record(task, answer=answer)], agree, tmp_path
        )
        assert not queue
        assert grades[0]["outcome"] == "CORRECT" and grades[0]["script"] == script


def test_exhausted_grader_submits_only_verified_evidence_to_blind_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("evals.capability.invalid.PAUSE", 0)
    task = make_task()

    def vote(vendor: str, prompt: str, runtime: Path) -> str:
        if vendor == "grok":
            raise InvalidRun("zero calls", "non-isolated grader")
        return '{"grade":"CORRECT","cause_correct":null}'

    grade_rows, queue = grade_runs({task.id: task}, [run_record(task)], vote, tmp_path)
    assert grade_rows[0]["outcome"] is None and grade_rows[0]["exhausted_grader"] == "grok"
    assert len(grade_rows[0]["votes"]) == 1
    assert queue[0]["locator"] == task.locator and "arm" not in queue[0]
    attempts = read_jsonl(tmp_path / "invalid-runs.jsonl")
    assert [(r["task"], r["arm"], r["step"], r["vendor"], r["attempt"]) for r in attempts] == [
        (task.id, "cc_hearth", "grader", "grok", attempt) for attempt in (1, 2)
    ]


def test_successful_page_body_cannot_supply_a_failure_tag() -> None:
    page = "The HTTP 403 status and captcha are covered below."

    def tag(event: Record) -> str | None:
        run = {"calls": [{"status": "ok", "tool": "WebFetch", "characters": 333}]}
        return failure_tag(run, "WRONG", result_text(event))

    block = {"type": "tool_result", "content": page}
    assert tag({"type": "user", "message": {"content": [block]}}) == "page read but answer wrong"
    assert (
        tag({"type": "user", "message": {"content": [dict(block, is_error=True)]}}) == "bot check"
    )
    assert (
        tag({"type": "capability.tool_result", "result": {"value": page}})
        == "page read but answer wrong"
    )


def test_a_pending_observation_does_not_stop_the_inputs_after_it(tmp_path: Path) -> None:
    # The before check collects every page that needs a person in one pass, so the person
    # observes them in one sitting instead of one per resume.
    measured: list[str] = []
    waiting = {"A1-01", "A1-03"}
    inputs = [{"id": f"A1-0{n}"} for n in (1, 2, 3, 4)]
    output = tmp_path / "before.jsonl"

    def read(row: Record) -> Record:
        measured.append(row["id"])
        if row["id"] in waiting:
            raise ObservationPending("ordinary logged-out observation required")
        return row | {"valid": True}

    with pytest.raises(InputsPending, match="2 of 4 inputs wait") as raised:
        completed(tmp_path, output, {"phase": "before"}, inputs, read, defer=(ObservationPending,))
    assert isinstance(raised.value.__cause__, ObservationPending)
    assert measured == ["A1-01", "A1-02", "A1-03", "A1-04"]
    waiting.clear()
    rows = completed(
        tmp_path, output, {"phase": "before"}, inputs, read, defer=(ObservationPending,)
    )
    assert [r["id"] for r in rows] == ["A1-01", "A1-02", "A1-03", "A1-04"]
    assert measured[4:] == ["A1-01", "A1-03"]


def test_an_error_that_is_not_deferred_still_stops_at_once(tmp_path: Path) -> None:
    measured: list[str] = []

    def read(row: Record) -> Record:
        measured.append(row["id"])
        raise PoolError("index answered HTTP 503; retry with the same seed")

    with pytest.raises(PoolError, match="503"):
        completed(
            tmp_path,
            tmp_path / "before.jsonl",
            {"phase": "before"},
            [{"id": "A1-01"}, {"id": "A1-02"}],
            read,
            defer=(ObservationPending,),
        )
    assert measured == ["A1-01"]


def test_a_missing_manual_response_is_a_pending_observation(tmp_path: Path) -> None:
    with pytest.raises(ObservationPending, match="ordinary logged-out observation required"):
        observe(tmp_path, "https://draw.example/article", True)
    assert issubclass(ObservationPending, PoolError)


def test_a_failed_download_is_set_aside_while_a_quota_pause_still_stops(tmp_path: Path) -> None:
    measured: list[str] = []

    def read(row: Record) -> Record:
        measured.append(row["id"])
        if row["id"] == "B7-01":
            raise DownloadFailed("translated caption track answered HTTP 429")
        if row["id"] == "B7-03":
            raise TooManyRequests("original caption track answered HTTP 429")
        return row | {"valid": True}

    inputs = [{"id": f"B7-0{n}"} for n in (1, 2, 3, 4)]
    with pytest.raises(TooManyRequests):
        completed(
            tmp_path,
            tmp_path / "before.jsonl",
            {"phase": "before"},
            inputs,
            read,
            defer=set_aside(),
        )
    assert measured == ["B7-01", "B7-02", "B7-03"]


def test_a_gold_check_marks_a_task_unverified_once_its_download_kept_failing(
    tmp_path: Path,
) -> None:
    task = make_task("B7")
    moments = iter(
        datetime(2024, 1, 1, 12, tzinfo=UTC) + timedelta(minutes=m) for m in (0, 30, 60, 90)
    )
    pauses = DownloadPauses(tmp_path / "gold-check-pauses.jsonl", clock=lambda: next(moments))

    def refused(_task: Record) -> Record:
        raise DownloadFailed("translated caption track answered HTTP 429")

    def recheck() -> list[Record]:
        return check({task.id: task}, refused, never_called, tmp_path, "before", pauses=pauses)

    for _ in range(3):
        with pytest.raises(DownloadFailed):
            recheck()
    (record,) = recheck()
    assert record["status"] == "unverified"
    assert record["reason"].startswith(KEPT_FAILING)
    with pytest.raises(DownloadFailed):
        check({task.id: task}, refused, never_called, tmp_path, "before")


def test_a_held_reader_leaves_the_capture_pending_and_finish_reuses_the_first_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("evals.capability.invalid.PAUSE", 0)
    task = make_task()
    when = datetime(2024, 1, 1, 12, tzinfo=UTC)

    def capture(row: Record) -> Record:
        return {
            "valid_as_of": "2024-01-01",
            "locator": "char 0",
            "blocks": ["The tree recorded that spring was a birch."],
            "title": "Trees",
        }

    asked: list[str] = []
    limited = {"grok": True}

    def readers(vendor: str, prompt: str, runtime: Path) -> str:
        asked.append(vendor)
        if vendor == "grok" and limited["grok"]:
            raise InvalidRun("vendor", "gpt rate limit")
        return '{"gold":"birch"}'

    replies = tmp_path / "replies.jsonl"
    held = reading(readers, ReplyBook(replies, "pin"), frozenset({"grok"}))
    rows = check({task.id: task}, capture, held, tmp_path, "after", lambda: when)
    assert asked == ["claude"]
    assert rows[0]["status"] == "pending" and rows[0]["evidence"]["blocks"]
    pending = json.loads(json.dumps(rows))

    with pytest.raises(InvalidRun):
        finish({task.id: task}, pending, reading(readers, ReplyBook(replies, "pin")), tmp_path)
    assert asked == ["claude", "grok", "grok"]

    limited["grok"] = False
    done = finish({task.id: task}, pending, reading(readers, ReplyBook(replies, "pin")), tmp_path)
    assert asked == ["claude", "grok", "grok", "grok"]
    assert done[0]["status"] == "valid" and done[0]["gold"] == "birch"
    assert done[0]["checked_at"] == when.isoformat() and "evidence" not in done[0]


def test_a_third_reader_settles_two_disagreeing_readers_on_the_same_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("evals.capability.invalid.PAUSE", 0)
    birch, pine = make_task(), make_task(id="A1-02", question="Which other tree was recorded?")
    tasks = {birch.id: birch, pine.id: pine}
    when = datetime(2024, 1, 1, 12, tzinfo=UTC)

    def capture(row: Record) -> Record:
        return {
            "valid_as_of": "2024-01-01",
            "locator": "char 0",
            "blocks": ["The tree recorded that spring was a birch, not a pine."],
            "title": "Trees",
        }

    asked: list[str] = []

    def readers(vendor: str, prompt: str, runtime: Path) -> str:
        asked.append(vendor)
        return '{"gold":"birch"}' if vendor == "claude" else '{"gold":"oak"}'

    replies = tmp_path / "replies.jsonl"
    held = reading(readers, ReplyBook(replies, "pin"), frozenset({"grok"}))
    pending = json.loads(json.dumps(check(tasks, capture, held, tmp_path, "after", lambda: when)))
    done = finish(tasks, pending, reading(readers, ReplyBook(replies, "pin")), tmp_path)
    assert [row["status"] for row in done] == ["unverified", "unverified"]
    asked.clear()

    def opus(vendor: str, prompt: str, runtime: Path) -> str:
        asked.append(vendor)
        assert vendor == "opus"
        return '{"gold":"birch"}' if len(asked) == 1 else '{"gold":"pine"}'

    settled = tiebreak(tasks, pending, done, reading(opus, ReplyBook(replies, "pin")), tmp_path)
    assert asked == ["opus", "opus"]
    assert settled[0]["status"] == "valid" and settled[0]["tie_break"] == "opus"
    assert settled[0]["checked_at"] == when.isoformat()
    assert settled[1]["status"] == "unverified" and settled[1]["tie_break"] == "opus"


def test_unconfirmed_gold_is_kept_only_when_asked_and_named_in_its_change() -> None:
    first, second = make_task("B3", gold="quartz"), make_task("B6", gold="77")
    tasks = {first.id: first, second.id: second}
    start = datetime(2024, 1, 1, 12, tzinfo=UTC)
    end = start + timedelta(hours=15)

    def fresh(day: str) -> Callable[[Record], Record]:
        return lambda task: {
            "valid_as_of": day,
            "answer": "quartz" if task["row"] == "B3" else "77",
        }

    before = check(tasks, fresh("2024-01-01"), never_called, Path(), "before", lambda: start)
    after = check(tasks, fresh("2024-01-02"), never_called, Path(), "after", lambda: end)
    unverified = {"status": "unverified", "reason": "readers could not verify one fresh answer"}
    before[0] = {k: v for k, v in before[0].items() if k != "gold"} | unverified
    for rows in (before, after):
        rows[1] = {k: v for k, v in rows[1].items() if k != "gold"} | unverified
    with pytest.raises(ValueError, match="unverified before gold"):
        reconcile(tasks, before, after, start, end)
    merged, changes = reconcile(tasks, before, after, start, end, keep_unconfirmed=True)
    assert merged[0]["gold"] == "quartz" and merged[0]["valid_as_of"] == after[0]["checked_at"][:10]
    assert merged[1] == second.model_dump(mode="json", exclude_none=True)
    assert [c["id"] for c in changes] == [first.id, second.id]
