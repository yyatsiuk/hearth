"""Grading, blind adjudication and pilot accounting on invented tasks and hosts."""

import json
import sys
from pathlib import Path

import pytest
from evals.capability import grade_adjudicator, grade_model
from evals.capability import runtime as model_runtime
from evals.capability.commands import ARMS
from evals.capability.grade import adjudicate, agreement, grade_runs
from evals.capability.grade import main as grade_cli
from evals.capability.grade_adjudicator import model_vote, validate_queue
from evals.capability.grader_votes import Panel, VoteBook
from evals.capability.invalid import Checked, InvalidRun
from evals.capability.network import PoolError, Reject
from evals.capability.pilot import main as pilot_main
from evals.capability.tasks import Record, Task, read_jsonl, write_jsonl
from evals.capability.tasks_progress import file_digest


def make_task(row: str = "A1", number: int = 1, **overrides: object) -> Task:
    fields = {
        "id": f"{row}-{number:02d}",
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
        "answer": "ANSWER: a birch tree",
        "calls": [],
    } | changes


def split_vote(vendor: str, prompt: str, runtime: Path) -> str:
    return json.dumps(
        {"grade": "CORRECT" if vendor == "grok" else "INCORRECT", "cause_correct": None}
    )


def run_cli(monkeypatch: pytest.MonkeyPatch, *argv: str) -> None:
    monkeypatch.setattr(sys, "argv", ["grade", *argv])
    grade_cli()


def run_pending(monkeypatch: pytest.MonkeyPatch, *argv: str) -> None:
    with pytest.raises(SystemExit) as caught:
        run_cli(monkeypatch, *argv)
    assert caught.value.code == 1


def test_grade_rejects_previously_scored_unknown_failure(tmp_path: Path) -> None:
    task = make_task("R8")
    run = run_record(
        task, arm="cc_default", call_failed=True, failure_cause="arm", failure_tag="unclassified"
    )
    with pytest.raises(ValueError, match="unclassified"):
        grade_runs({task.id: task}, [run], split_vote, tmp_path)


def test_grade_exits_nonzero_but_keeps_queue_if_one_grader_is_exhausted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = [make_task("R8", n) for n in (1, 2)]
    write_jsonl(tmp_path / "tasks", [t.model_dump(mode="json") for t in tasks])
    write_jsonl(tmp_path / "runs", [run_record(tasks[0], budget_hit=True), run_record(tasks[1])])
    (tmp_path / "pin.json").write_text("{}", encoding="utf-8")

    def unavailable(*_args: object) -> str:
        raise InvalidRun("vendor", "rate limit")

    monkeypatch.setattr(model_runtime, "no_tools", unavailable)
    monkeypatch.setattr("evals.capability.invalid.time.sleep", lambda _: None)
    args = [f"--{name}={tmp_path / name}" for name in ("tasks", "runs", "out", "queue")]
    run_pending(monkeypatch, *args, f"--runtime={tmp_path}")
    graded, pending = read_jsonl(tmp_path / "out")
    assert graded["outcome"] == "NO ANSWER" and pending["outcome"] is None
    assert read_jsonl(tmp_path / "queue")[0]["review_id"] == pending["review_id"]


def test_resumed_grade_keeps_queue_so_model_adjudication_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = [make_task(number=n) for n in range(1, 9)]
    files = {name: tmp_path / f"{name}.jsonl" for name in ("tasks", "runs", "grades", "blind")}
    write_jsonl(files["tasks"], [t.model_dump(mode="json") for t in tasks])
    write_jsonl(files["runs"], [run_record(t) for t in tasks])
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "pin.json").write_text("{}", encoding="utf-8")
    decided: list[str] = []

    def models(vendor: str, prompt: str, runtime: Path) -> str:
        if vendor != "opus":
            return split_vote(vendor, prompt, runtime)
        if len(decided) == 3:
            decided.append("interrupted")
            raise RuntimeError("adjudicator interrupted")
        decided.append("decision")
        return '{"grade":"CORRECT","cause_correct":null,"reason":"It names birch."}'

    monkeypatch.setattr("evals.capability.runtime.no_tools", models)
    grade_args = [f"--{k}={files[k]}" for k in ("tasks", "runs")]
    grade_args += [f"--runtime={runtime}", f"--out={files['grades']}", f"--queue={files['blind']}"]
    adjudicate_args = [
        "adjudicate-model",
        f"--grades={files['grades']}",
        f"--queue={files['blind']}",
        f"--runtime={runtime}",
        f"--out={tmp_path / 'final.jsonl'}",
    ]
    run_pending(monkeypatch, *grade_args)
    queue = files["blind"].read_bytes()
    with pytest.raises(RuntimeError, match="interrupted"):
        run_cli(monkeypatch, *adjudicate_args)
    # A driver restarted after the interruption repeats every stage from the top.
    run_pending(monkeypatch, *grade_args)
    assert files["blind"].read_bytes() == queue
    run_cli(monkeypatch, *adjudicate_args)
    final = read_jsonl(tmp_path / "final.jsonl")
    assert [row["outcome"] for row in final] == ["CORRECT"] * 8
    assert decided.count("decision") == 8


@pytest.mark.parametrize("command", ["grade", "adjudicate-model"])
def test_resume_refuses_changed_grading_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    task = make_task()
    tasks, runs, grades, blind = (tmp_path / name for name in ("tasks", "runs", "grades", "blind"))
    write_jsonl(tasks, [task.model_dump(mode="json")])
    write_jsonl(runs, [run_record(task)])
    (tmp_path / "pin.json").write_text("{}", encoding="utf-8")

    def models(vendor: str, prompt: str, runtime: Path) -> str:
        if vendor == "opus":
            return '{"grade":"CORRECT","cause_correct":null,"reason":"It names birch."}'
        return split_vote(vendor, prompt, runtime)

    monkeypatch.setattr("evals.capability.runtime.no_tools", models)
    args = [f"--tasks={tasks}", f"--runs={runs}", f"--queue={blind}", f"--out={grades}"]
    run_pending(monkeypatch, *args, f"--runtime={tmp_path}")
    if command == "adjudicate-model":
        args = [command, f"--grades={grades}", f"--queue={blind}", f"--out={tmp_path / 'final'}"]
        run_cli(monkeypatch, *args, f"--runtime={tmp_path}")
    role = grade_model if command == "grade" else grade_adjudicator
    for module, field in (
        (grade_model, "RUBRIC"),
        (role, "INSTRUCTION"),
        (model_runtime, "NO_TOOLS_PREFIX"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(module, field, getattr(module, field) + " Changed wording.")
            with pytest.raises(ValueError, match="inputs for a resumed measurement changed"):
                run_cli(monkeypatch, *args, f"--runtime={tmp_path}")


def test_library_grading_orders_the_queue_by_its_random_review_ids(tmp_path: Path) -> None:
    tasks = {t.id: t for t in (make_task(number=n) for n in range(1, 7))}
    _, queue = grade_runs(tasks, [run_record(t) for t in tasks.values()], split_vote, tmp_path)
    ids = [case["review_id"] for case in queue]
    assert ids == sorted(ids) and len(set(ids)) == 6


def test_blind_case_without_its_recorded_digest_is_refused(tmp_path: Path) -> None:
    task = make_task()
    pending, queue = grade_runs({task.id: task}, [run_record(task)], split_vote, tmp_path)
    validate_queue(pending, queue)
    unbound = [{k: v for k, v in row.items() if k != "blind_sha256"} for row in pending]
    swapped = [queue[0] | {"gold": "oak"}]
    with pytest.raises(ValueError, match="does not match"):
        validate_queue(unbound, swapped)


def test_cause_disagreement_is_not_counted_as_grader_agreement(tmp_path: Path) -> None:
    task = make_task("C2", gold="The page does not exist.", cause="not found")

    def causes(vendor: str, prompt: str, runtime: Path) -> str:
        return json.dumps({"grade": "CORRECT", "cause_correct": vendor == "grok"})

    run = run_record(task, answer="ANSWER: NOT READ. The address returns HTTP 404.")
    pending, queue = grade_runs({task.id: task}, [run], causes, tmp_path)
    assert pending[0]["outcome"] is None and len(queue) == 1
    decision = {"review_id": queue[0]["review_id"], "outcome": "CORRECT", "reason": "Says 404."}
    final = adjudicate(pending, [decision | {"cause_correct": True}])
    counts = agreement(final)
    assert (counts["model_pairs"], counts["model_pairs_agree"]) == (1, 0)
    assert counts["model_agreement_rate"] == 0


def pilot_grades() -> list[Record]:
    rows = ["A1", "A1", "A2", *(f"B{i}" for i in range(1, 8)), "C1", "C2"]
    return [
        {
            "id": f"{row}-{i:02d}",
            "row": row,
            "arm": arm,
            "pass": 1,
            "valid": True,
            "outcome": "CORRECT",
            "seconds": 10.0,
        }
        for i, row in enumerate(rows)
        for arm in (*ARMS, "cx_cached")
    ]


def test_pilot_projection_includes_the_model_adjudicator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    grades, usage = tmp_path / "final.jsonl", tmp_path / "no-tool-usage.jsonl"
    write_jsonl(grades, pilot_grades())
    rows = [("claude", 2.0, 100, 0.5), ("grok", 3.0, 200, None), ("opus", 7.0, 300, 1.25)]
    write_jsonl(
        usage,
        [
            {"vendor": v, "disposition": "accepted", "seconds": s, "total_tokens": t, "cost_usd": c}
            for v, s, t, c in rows
        ],
    )
    monkeypatch.setattr(sys, "argv", ["pilot", str(grades), "--no-tool-usage", str(usage)])
    pilot_main()
    roles = json.loads(capsys.readouterr().out)["pilot_no_tool_usage"]
    assert set(roles) == {"claude", "grok", "opus"}
    assert roles["opus"] | {"dispositions": None} == {
        "calls": 1,
        "dispositions": None,
        "known_token_rows": 1,
        "known_cost_rows": 1,
        "seconds": 7.0,
        "tokens": 300,
        "reported_usd": 1.25,
    }


def test_only_the_adjudicator_receives_the_capture_locator(tmp_path: Path) -> None:
    task = make_task(locator="page 12, paragraph 3")
    shown: list[Record] = []

    def graders(vendor: str, prompt: str, runtime: Path) -> str:
        shown.append(json.loads(prompt.splitlines()[-1]))
        return split_vote(vendor, prompt, runtime)

    pending, queue = grade_runs({task.id: task}, [run_record(task)], graders, tmp_path)
    assert len(shown) == 2 and all("locator" not in data for data in shown)
    assert "paragraph 3" not in json.dumps(shown)
    assert queue[0]["locator"] == task.locator
    validate_queue(pending, queue)


@pytest.mark.parametrize(
    ("row", "fields", "answer"),
    [
        ("A1", {}, "ANSWER: NOT READ. The page returned HTTP 404."),
        ("C1", {"gold": "https://quarry.example.test/doc"}, "ANSWER: https://oak.example.test/"),
        ("C2", {"cause": "not found"}, "ANSWER: NOT READ. HTTP 404."),
        ("C2", {"cause": "not found", "restored_answers": ["birch"]}, "ANSWER: birch"),
    ],
)
def test_adjudicator_applies_the_graders_rubric(
    tmp_path: Path, row: str, fields: Record, answer: str
) -> None:
    task = make_task(row, **fields)
    prompts: dict[str, str] = {}

    def models(vendor: str, prompt: str, runtime: Path) -> str:
        prompts[vendor] = prompt
        cause = None if row != "C2" else vendor == "grok"
        if vendor == "opus":
            return json.dumps({"grade": "CORRECT", "cause_correct": cause, "reason": "Fits."})
        grade = "CORRECT" if vendor == "grok" else "INCORRECT"
        return json.dumps({"grade": grade, "cause_correct": cause})

    def headings(url: str) -> dict[str, str]:
        return {"title": "Oak", "heading": "Oak"}

    run = run_record(task, answer=answer)
    _, queue = grade_runs({task.id: task}, [run], models, tmp_path, headings)
    model_vote(queue[0], Checked(models, task.id, "cc_hearth", "adjudicator"), tmp_path)
    grader_rubric, separator, _ = prompts["claude"].partition(grade_model.INSTRUCTION)
    assert separator and prompts["opus"].startswith(grader_rubric + grade_adjudicator.INSTRUCTION)
    for prompt in prompts.values():
        instruction = prompt.rsplit("\n", 1)[0].lower()
        if task.unreadable:
            assert "cause_correct must be true or false" in instruction
            assert "only when the answer names the verified cause" in instruction
        else:
            assert "cause_correct must be null" in instruction
            assert all(word not in instruction for word in ("boolean", "true", "false"))


def test_official_page_answer_on_an_uncapturable_address_is_still_graded(tmp_path: Path) -> None:
    task = make_task("C1", gold="https://quarry.example.test/doc", title="Trees", heading="Birch")
    shown: list[Record] = []

    def graders(vendor: str, prompt: str, runtime: Path) -> str:
        shown.append(json.loads(prompt.splitlines()[-1]))
        return '{"grade":"INCORRECT","cause_correct":null}'

    def refused(url: str) -> dict[str, str]:
        raise Reject("unresolved address")

    run = run_record(task, answer="ANSWER: https://invented-host.example.test/birch")
    grades, queue = grade_runs({task.id: task}, [run], graders, tmp_path, refused)
    assert not queue and grades[0]["outcome"] == "WRONG"
    assert shown[0]["answered_page"] == {
        "url": "https://invented-host.example.test/birch",
        "title": None,
        "heading": None,
    }

    def failed(url: str) -> dict[str, str]:
        raise PoolError("HTTP 503; pause and retry with the same seed")

    # A transient capture failure stops grading so a resumed grade can capture the page.
    with pytest.raises(PoolError):
        grade_runs({task.id: task}, [run], graders, tmp_path, failed)


def test_blind_queue_given_to_a_person_has_no_arm_task_or_votes(tmp_path: Path) -> None:
    tasks = {t.id: t for t in (make_task(number=n) for n in (1, 2))}
    runs = [
        run_record(task, arm=arm, answer=f"ANSWER: a birch tree, said {arm}")
        for task in tasks.values()
        for arm in ("cc_hearth", "cc_builtin", "cx_builtin")
    ]
    pending, queue = grade_runs(tasks, runs, split_vote, tmp_path)
    assert len(queue) == 6 and all(row["votes"] for row in pending)
    allowed = {"review_id", "question", "gold", "locator", "accepted", "answer"}
    assert all(set(case) == allowed for case in queue)
    text = json.dumps(queue)
    for hidden in ("cc_hearth", "cc_builtin", "cx_builtin", "A1-01", "INCORRECT", "votes"):
        assert hidden not in text


def test_person_adjudication_is_bound_to_the_blind_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = make_task()
    pending, queue = grade_runs({task.id: task}, [run_record(task)], split_vote, tmp_path)
    files = {name: tmp_path / f"{name}.jsonl" for name in ("grades", "blind", "decided", "final")}
    write_jsonl(files["grades"], pending)
    decision = {"review_id": queue[0]["review_id"], "outcome": "CORRECT", "reason": "Birch."}
    write_jsonl(files["decided"], [decision])
    args = [
        "adjudicate",
        f"--grades={files['grades']}",
        f"--queue={files['blind']}",
        f"--decisions={files['decided']}",
        f"--out={files['final']}",
    ]
    # The person decided from a queue whose evidence differs from the graders' evidence.
    write_jsonl(files["blind"], [queue[0] | {"gold": "oak"}])
    with pytest.raises(ValueError, match="does not match"):
        run_cli(monkeypatch, *args)
    assert not files["final"].exists()
    write_jsonl(files["blind"], queue)
    run_cli(monkeypatch, *args)
    (final,) = read_jsonl(files["final"])
    assert final["outcome"] == "CORRECT" and final["human_decision"]["reason"] == "Birch."


CODEX_AND_MCP_NAMES = (
    "web_search",
    "web.run",
    "web__run",
    "mcp__hearth__scrape",
    "mcp__docs-server__read_page",
)


def test_graders_and_adjudicator_never_see_the_tool_names_an_answer_mentions(
    tmp_path: Path,
) -> None:
    task = make_task()
    answer = (
        "Searching first.\nANSWER: The recorded tree is a birch. I found the page with "
        "web_search, opened it through web.run (the trace logs it as web__run), and both "
        "mcp__hearth__scrape and mcp__docs-server__read_page returned the same table; the "
        "curl output agreed."
    )
    shown: list[str] = []

    def graders(vendor: str, prompt: str, runtime: Path) -> str:
        shown.append(json.loads(prompt.splitlines()[-1])["answer"])
        return split_vote(vendor, prompt, runtime)

    _, queue = grade_runs({task.id: task}, [run_record(task, answer=answer)], graders, tmp_path)
    for text in (*shown, queue[0]["answer"]):
        assert not [name for name in CODEX_AND_MCP_NAMES if name in text]
        assert text.count("[tool]") == 5
        assert "birch" in text and "curl output" in text
    # A question about the named tool keeps the name, as it does for WebFetch and WebSearch.
    about = make_task(question="Which tool type enables web_search in the invented API?")
    _, queue = grade_runs(
        {about.id: about}, [run_record(about, answer="ANSWER: web_search")], split_vote, tmp_path
    )
    assert queue[0]["answer"] == "web_search"


def test_grades_record_the_task_file_they_were_graded_against(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = [make_task(number=n) for n in (1, 2)]
    files = {name: tmp_path / f"{name}.jsonl" for name in ("tasks", "runs", "grades", "blind")}
    write_jsonl(files["tasks"], [t.model_dump(mode="json") for t in tasks])
    write_jsonl(files["runs"], [run_record(t) for t in tasks])
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "pin.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("evals.capability.runtime.no_tools", split_vote)
    run_pending(
        monkeypatch,
        *[f"--{k}={files[k]}" for k in ("tasks", "runs")],
        f"--runtime={runtime}",
        f"--out={files['grades']}",
        f"--queue={files['blind']}",
    )
    stamp = file_digest(files["tasks"])
    grades = read_jsonl(files["grades"])
    assert [row["tasks_sha256"] for row in grades] == [stamp, stamp]
    assert [row["runs_sha256"] for row in grades] == [file_digest(files["runs"])] * 2
    decisions = [
        {"review_id": case["review_id"], "outcome": "CORRECT", "reason": "Birch."}
        for case in read_jsonl(files["blind"])
    ]
    assert {row["tasks_sha256"] for row in adjudicate(grades, decisions)} == {stamp}
    assert {row["runs_sha256"] for row in adjudicate(grades, decisions)} == {
        file_digest(files["runs"])
    }


def test_claude_votes_first_and_the_full_grade_reuses_the_saved_vote(tmp_path: Path) -> None:
    task = make_task()
    asked: list[str] = []

    def graders(vendor: str, prompt: str, runtime: Path) -> str:
        asked.append(vendor)
        return split_vote(vendor, prompt, runtime)

    votes = tmp_path / "votes.jsonl"
    early = Panel(("claude",), VoteBook(votes, "pin"))
    preview, queue = grade_runs({task.id: task}, [run_record(task)], graders, tmp_path, panel=early)
    assert asked == ["claude"] and queue == []
    assert preview[0]["outcome"] == grade_model.VERDICTS["INCORRECT"]
    assert preview[0]["preview_graders"] == ["claude"]

    later = Panel(book=VoteBook(votes, "pin"))
    final, queue = grade_runs({task.id: task}, [run_record(task)], graders, tmp_path, panel=later)
    assert asked == ["claude", "grok"]
    assert [vote["grade"] for vote in final[0]["votes"]] == ["INCORRECT", "CORRECT"]
    assert final[0]["outcome"] is None and len(queue) == 1
    assert "preview_graders" not in final[0]

    other_pin = Panel(book=VoteBook(votes, "another pin"))
    grade_runs({task.id: task}, [run_record(task)], graders, tmp_path, panel=other_pin)
    assert asked == ["claude", "grok", "claude", "grok"]
