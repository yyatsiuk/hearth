"""Exercise the capability pipeline with invented sources, answers, telemetry and model votes."""

import argparse
import json
import random
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

from evals.capability import fixture_events, overlap, qualify
from evals.capability.analyze import analyze
from evals.capability.authors import CHECK, MEMORY, WRITER, prepare
from evals.capability.grade import adjudicate, bind_tasks, grade_runs
from evals.capability.grade_model import RUBRIC
from evals.capability.grade_rules import final_text
from evals.capability.network import Reject
from evals.capability.pools_index import Candidate
from evals.capability.refresh import RECHECK, check, reconcile
from evals.capability.runner import plan
from evals.capability.sample import PILOT, draw
from evals.capability.tasks import Prompt, Record, Task, Tier, read_tasks, write_jsonl
from evals.capability.tasks_progress import file_digest
from evals.capability.vendors import SECOND

DAY = date(2001, 4, 5)
START = datetime(2001, 4, 5, 12, tzinfo=UTC)
TEXT = "The workshop uses cobalt as its marker for completed ceramic tiles."
CODE = 'def mark_tile(tile):\n    return tile.with_label("cobalt")'
SEED = "invented-workshop"


def snapshot(url: str, row: str) -> Record:
    lines = 3_200 if row == "B4" else 25 if row == "B1" else 1
    return {
        "url": url,
        "text": "\n".join([TEXT] * lines),
        "title": "Workshop manual",
        "heading": "Finishing tiles",
        "code": [("Mark a tile", CODE)],
        "status": 200,
        "plain": "A workshop loading screen.",
    }


class FixtureSource:
    """A local capture boundary with a frozen recipe for each accepted locator."""

    def __init__(self, blocked: frozenset[bytes]) -> None:
        self.blocked = blocked
        self.recipes: dict[str, tuple[str, int, str, Record]] = {}
        self.kept_ids: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        # An undersized browser capture is the first B1 draw, so a real rule must refill it.
        labels = list(range(2, 12))
        rng.shuffle(labels)
        for i in [1, *labels]:
            yield Candidate(f"https://{family}-{i}.example.test/guide", family)

    def check(self, url: str) -> None:
        if not (urlsplit(url).hostname or "").endswith(".example.test"):
            raise ValueError("fixture accepts invented hosts only")
        if overlap.key(url) in self.blocked:
            raise Reject("overlap")

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: Tier | None = None
    ) -> tuple[str, Record]:
        url = f"{c.url}/{row.lower()}"
        recipe: Record = {"tier": tier} if tier else {}
        evidence = self.evidence(row, n, url, c.kind, rng, recipe)
        self.recipes[url] = row, n, c.kind, recipe
        return url, evidence | ({"tier": tier} if tier else {})

    def kept(self, task: Record) -> None:
        self.kept_ids.append(task["id"])

    def fresh(self, task: Record, *, after: bool = False) -> Record:
        row, n, kind, recipe = self.recipes[task["url"]]
        rng = random.Random(SEED)  # noqa: S311 - invented reproducible captures
        ev = self.evidence(row, n, task["url"], kind, rng, recipe.copy())
        if after and row == "A2":
            return {**ev, "blocks": [s.replace("cobalt", "ochre") for s in ev["blocks"]]}
        return ev

    @staticmethod
    def evidence(
        row: str, n: int, url: str, kind: str, rng: random.Random, recipe: Record
    ) -> Record:
        if row == "B2":
            ev = qualify.pdf([TEXT] * 21, n, rng, recipe)
        elif row == "B3":
            rows = [[f"serial-{i}", "cobalt"] for i in range(50)]
            ev = qualify.data_file(["serial", "marker"], rows, url, rng, recipe)
        elif row == "B6":
            releases = [
                (f"0.{i}", DAY - timedelta(days=i * 3), f"Add `tile_{i}`.") for i in range(200)
            ]
            ev = qualify.releases(releases, kind, "invented-tiles", DAY, rng, recipe)
        elif row == "B7":
            video = {
                "duration": 360,
                "events": [(t, TEXT) for t in range(0, 360, 10)],
                "title": "A workshop visit",
                "description": "A tour",
                "chapters": [],
            }
            ev = qualify.video(video, rng, recipe)
        elif row == "C2":
            missing = {
                "url": url,
                "text": "Not found",
                "heading": "Not found",
                "title": "Missing",
                "status": 404,
            }
            ev = qualify.missing(missing, 404, url) | {"topic": "tile finishing"}
        else:
            snap = snapshot(url, row)
            if row == "B1" and urlsplit(url).hostname == "js-1.example.test":
                snap["text"] = "A short fixture"
            ev = qualify.visible(row, snap, rng, recipe) | {
                "title": snap["title"],
                "library": "Invented Tiles",
                "heading": snap["heading"],
            }
        return {
            **ev,
            "valid_as_of": DAY.isoformat(),
            "adapter": row == "B6",
            "page_types": ev.get(
                "page_types", ["needs JavaScript" if row == "B1" else "plain HTML"]
            ),
        }


class FixtureModels:
    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()

    def __call__(self, vendor: str, prompt: Prompt, runtime: Path) -> str:
        if not isinstance(prompt, str):
            raise AssertionError("the benchmark 1 fixture has no image tasks")
        if prompt.startswith(MEMORY):
            self.calls[f"{vendor} memory"] += 1
            if "what it says about" in prompt:
                return "I can't access that URL."
            return "I do not know."
        data = json.loads(prompt.splitlines()[-1])
        if prompt.startswith(WRITER):
            action = "writer"
            if data["fixed"]:
                reply = data["fixed"]
            elif data["row"] == "C1":
                reply = {
                    "question": (
                        "Find the official Invented Tiles page about tile finishing. "
                        "Reply with its URL."
                    ),
                    "gold": data["url"],
                }
            else:
                reply = {"question": "Which marker identifies a completed tile?", "gold": "cobalt"}
        elif prompt.startswith(CHECK):
            action = "checker"
            proposed = data["proposed"]["gold"]
            reply = {
                "ok": proposed in data["block"] or proposed == data["url"] or bool(data["fixed"])
            }
        elif prompt.startswith(RECHECK):
            action = "recheck"
            reply = {
                "gold": data["url"]
                if "official" in data["question"]
                else "ochre"
                if "ochre" in data["block"]
                else "cobalt"
            }
        elif prompt.startswith(RUBRIC):
            action = "grader"
            text = final_text(data["answer"])
            correct = text == data["gold"] or text in data["accepted"]
            if text == "The marker is cobalt.":
                correct = vendor == SECOND
            outcome = "CORRECT" if correct else "INCORRECT"
            if text.startswith("NOT READ") and "cause" not in data:
                outcome = "NOT_ATTEMPTED"
            reply = {
                "grade": outcome,
                "cause_correct": correct if "cause" in data else None,
            }
        else:
            raise ValueError("unexpected fixture model request")
        self.calls[f"{vendor} {action}"] += 1
        return json.dumps(reply)


def simulate(task: Task, arm: str, pass_number: int, out: Path) -> Record:
    answer = task.gold
    if task.row == "B5":
        answer = f"\n```python\n{CODE}\n```"
    if task.id == "A1-01" and arm == "cc_hearth" and pass_number == 1:
        answer = "The marker is cobalt."
    if task.row == "B3" and arm == "cc_builtin":
        answer = "vermilion"
    if task.row == "B1" and arm.endswith("_builtin"):
        answer = "NOT READ. The source could not be read."
    budget_hit = task.row == "B4" and arm == "cc_shell"
    if budget_hit:
        answer = ""
    tools = {"cc_shell": "Bash", "cc_builtin": "WebFetch", "cx_builtin": "web_search"}
    tool = tools.get(arm, "mcp__hearth__scrape")
    reply = "The recovery browser supplied this response." if task.row == "B1" else TEXT
    final = "ANSWER: " + answer if answer else ""
    if arm.startswith("cc_"):
        measured = fixture_events.claude(task.url, tool, final, reply, budget_hit)
    else:
        measured = fixture_events.codex(out, task.url, tool, final, reply)
    fields = (
        "answer",
        "model_usage",
        "total_tokens",
        "turns",
        "cost_usd",
        "budget_hit",
        "call_failed",
        "calls",
        "archived_copy",
        "retry_browser",
    )
    return {
        **{k: measured[k] for k in fields},
        "id": task.id,
        "arm": arm,
        "pass": pass_number,
        "row": task.row,
        "seconds": 300.0 if budget_hit else 2.0,
        "valid": True,
    }


def exercise(out: Path) -> Record:
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("fixture output must be a new or empty directory")
    out.mkdir(parents=True, exist_ok=True)
    # Drive the real exclusion reader using only an invented manifest inside this output.
    panel = out / "invented-panel.jsonl"
    write_jsonl(panel, [{"url": "https://shared-1.example.test/guide/a2"}])
    models, source = FixtureModels(), FixtureSource(overlap.exclusions([panel]))
    journal: list[Record] = []
    author = partial(prepare, invoke=models, runtime=out)
    drawn = draw(SEED, PILOT, source, author, journal.append)
    write_jsonl(
        out / "draw.jsonl", [{k: v for k, v in entry.items() if k != "task"} for entry in journal]
    )
    write_jsonl(out / "tasks.jsonl", drawn)
    tasks = read_tasks(out / "tasks.jsonl")
    before = check(tasks, source.fresh, models, out, "before", lambda: START)
    runs = [
        simulate(task, arm, p, out)
        for p in (1, 2, 3)
        for task, arm in plan(list(tasks.values()), p)
    ]
    after = check(
        tasks,
        partial(source.fresh, after=True),
        models,
        out,
        "after",
        lambda: START + timedelta(hours=1),
    )
    verified, changes = reconcile(tasks, before, after, START, START + timedelta(hours=1))
    for name, rows in [
        ("before", before),
        ("after", after),
        ("changes", changes),
        ("verified", verified),
    ]:
        write_jsonl(out / f"{name}.jsonl", rows)
    # The invented run file plays the part of private transcripts and B5 answers.
    write_jsonl(out / "invented-runs.jsonl", runs)
    grades, queue = grade_runs(read_tasks(out / "verified.jsonl"), runs, models, out)
    grades = bind_tasks(grades, out / "verified.jsonl", file_digest(out / "invented-runs.jsonl"))
    votes = []
    for case in queue:
        if final_text(case["answer"]) != "The marker is cobalt.":
            raise ValueError("unexpected fixture adjudication")
        votes.append(
            {
                "review_id": case["review_id"],
                "outcome": "CORRECT",
                "reason": "The invented response gives the verified marker.",
            }
        )
    final = adjudicate(grades, votes)
    for name, rows in [("blind-queue", queue), ("invented-decisions", votes), ("grades", final)]:
        write_jsonl(out / f"{name}.jsonl", rows)
    pin = {"commit": "0" * 40, "codex_model": "invented-model", "codex_effort": "medium"}
    (out / "pin.json").write_text(json.dumps(pin) + "\n", encoding="utf-8")
    write_jsonl(out / "invalid-runs.jsonl", [])
    analyze(
        out / "verified.jsonl",
        out / "invented-runs.jsonl",
        out / "grades.jsonl",
        out / "analysis",
        out / "pin.json",
        [out / "invalid-runs.jsonl"],
        fixture=True,
    )
    summary: Record = {
        "fixture": True,
        "tasks": len(tasks),
        "runs": len(runs),
        "draws": len(journal),
        "simulated_model_calls": dict(models.calls),
        "simulated_adjudications": len(queue),
        "changed_gold": len(changes),
    }
    (out / "fixture.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new or empty fixture directory")
    args = parser.parse_args()
    try:
        print(json.dumps(exercise(args.out), indent=2))
    except (OSError, ValueError) as error:
        parser.exit(2, f"Fixture stopped: {error}\n")


if __name__ == "__main__":
    main()
