"""Run the fixed real-task questions through the comparison harness's Hearth-only arm."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import mean

from real_tasks_agent import MODEL, Record, ask, grade, grade_inputs

HERE = Path(__file__).resolve().parents[1] / "real-tasks"
HARD = HERE.with_name("hard-tasks")
PANEL = HERE / "questions.jsonl"
DOMAINS = {
    "shopping",
    "local",
    "research",
    "travel",
    "finance",
    "market",
    "academic",
    "legal",
    "developer",
}


def read_rows(path: Path) -> list[Record]:
    return [json.loads(s) for s in path.read_text().splitlines() if s.strip()]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def panel(today: date, subset: bool, *, hard: bool = False) -> list[Record]:
    cases = read_rows(HARD / "questions.jsonl" if hard else PANEL)
    if len({r["id"] for r in cases}) != len(cases):
        raise ValueError("Duplicate question ID")
    active = []
    for r in cases:
        if r["domain"] not in DOMAINS or not r["accepted_sources"] or not r["question"]:
            raise ValueError(f"Invalid question {r['id']}")
        verified = date.fromisoformat(r["verified"])
        expiry = date.fromisoformat(r["expires"])
        if expiry < verified or verified > today:
            raise ValueError(f"Invalid verification/expiry dates for {r['id']}")
        if r["kind"] == "stable":
            if not all(r.get(k) for k in ("gold", "url", "passage")):
                raise ValueError(f"Missing stable evidence for {r['id']}")
        elif r["kind"] != "moving" or not r.get("property"):
            raise ValueError(f"Missing grading property for {r['id']}")
        if expiry >= today:
            active.append(r)
    if subset:
        size = 20 if hard else 30
        directory = HARD if hard else HERE
        ids = (directory / f"noise-{size}.txt").read_text().split()
        pool = {r["id"]: r for r in active}
        if len(ids) != size or len(set(ids)) != size or not set(ids) <= pool.keys():
            raise ValueError(f"The fixed noise panel needs {size} distinct active questions")
        active = [pool[i] for i in ids]
    if not active:
        raise ValueError("No active questions")
    return active


def score_table(rows: list[Record]) -> None:
    hard = all("cause" in r for r in rows)
    group_key = "cause" if hard else "domain"
    output_header = " Output tokens/Q |" if hard else ""
    print(
        f"| {group_key.title()} | Correct | Hearth calls/Q | Input tokens/Q |{output_header} Seconds/Q |"
    )
    print("|---|" + "---:|" * (5 if hard else 4))
    for label in [*sorted({r[group_key] for r in rows}), "All"]:
        group = [r for r in rows if label in (r[group_key], "All")]
        right = sum(r["grade"] == "CORRECT" for r in group)
        output_mean = f" {mean(r['tokens_out'] for r in group):,.0f} |" if hard else ""
        print(
            f"| {label} | {right}/{len(group)} | {mean(len(r['tools']) for r in group):.2f} | "
            f"{mean(r['tokens_in'] for r in group):,.0f} |{output_mean} {mean(r['seconds'] for r in group):.2f} |"
        )


def summary(run: Record, before: Record | None = None) -> None:
    rows = run["rows"]
    score_table(rows)
    if "grader_calls" in run:
        grades = run["grader_calls"]
        print(
            f"\n{len(rows)} answering agents, {sum(r['turns'] for r in rows)} answer turns, "
            f"{sum(len(r['tools']) for r in rows)} Hearth calls, {len(grades)} grader calls"
        )
        for name, records in (("Answerers", rows), ("Grader", grades)):
            print(
                f"{name}: {sum(r['tokens_in'] for r in records):,} input, "
                f"{sum(r['tokens_out'] for r in records):,} output, "
                f"${sum(r['cost'] for r in records):.4f}"
            )
        print(f"Elapsed including grading and pacing: {run['elapsed_s'] / 60:.2f} minutes")
        if run.get("timing_basis"):
            print(run["timing_basis"])
    if before is not None:
        if before["protocol"] != run["protocol"]:
            raise ValueError("Incompatible grading or answering protocol")
        old = {r["id"]: r for r in before["rows"]}
        new = {r["id"]: r for r in rows}
        print("\nQuestion | Before → after | Difference in calls / input tokens / seconds | Answer")
        for qid in sorted(old.keys() | new.keys()):
            a, b = old.get(qid), new.get(qid)
            if not a or not b:
                print(qid, "added" if b else "absent in new run")
            elif a["question_hash"] != b["question_hash"]:
                print(qid, "question or gold changed; unpaired")
            else:
                answer_change = "identical" if a["answer"] == b["answer"] else "changed"
                if (a["grade"] == "CORRECT") != (b["grade"] == "CORRECT"):
                    answer_change = f"{a['answer']} → {b['answer']}"
                print(
                    f"{qid} | {a['grade']} → {b['grade']} | {len(b['tools']) - len(a['tools']):+d} / "
                    f"{b['tokens_in'] - a['tokens_in']:+d} / {b['seconds'] - a['seconds']:+.2f} | {answer_change}"
                )


def setup_server(checkout: Path, out: Path) -> tuple[Path, dict[str, str], str]:
    server_env = {
        "HEARTH_HOME": str(out / "home"),
        "PYTHONPATH": str(checkout / "src"),
        "HEARTH_FALLBACK": '{"firecrawl":{"enabled":false,"monthly_credit_cap":0,"credentials":"env:HEARTH_EVAL_UNUSED_CREDENTIAL"}}',
        "HEARTH_CONNECTED_ANY_SITE": '{"enabled":false}',
        "HEARTH_CONNECTED_BROWSER": '{"allow_mcp":false}',
        "HEARTH_CONNECTED_CHECK_FALLBACK": '{"origins":[]}',
    }
    # Preflight locally before spending an answer call. The editable install must resolve here.
    probe = """from pathlib import Path
import hearth
from hearth.config import Settings
settings = Settings()
assert not settings.fallback.firecrawl.enabled
assert settings.fallback.firecrawl.monthly_credit_cap == 0
assert not settings.connected_mcp
print(Path(hearth.__file__).resolve())
"""
    target = subprocess.check_output(
        [checkout / ".venv/bin/python", "-c", probe],
        cwd=out / "agent-cwd",
        env={**os.environ, **server_env},
        text=True,
    ).strip()
    if not Path(target).is_relative_to(checkout / "src"):
        raise ValueError("The MCP interpreter resolves a different checkout")
    config = out / "mcp.json"
    config.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "hearth": {
                        "command": str(checkout / ".venv/bin/hearth"),
                        "args": ["mcp"],
                        "env": server_env,
                    }
                }
            }
        )
    )
    return config, server_env, target


def grade_pass(items: list[Record], cwd: Path) -> tuple[dict[str, Record], list[Record]]:
    votes: dict[str, Record] = {}
    calls = []
    for i in range(0, len(items), 6):
        graded, cost = grade(items[i : i + 6], cwd)
        calls.extend(cost)
        votes.update(graded)
    return votes, calls


def decide(item: Record, first: Record, second: Record, cwd: Path) -> tuple[Record, list[Record]]:
    """Two blind votes on correctness. A fresh singleton vote resolves a split."""
    votes = [first, second]
    calls: list[Record] = []
    winner = first
    if (first["grade"] == "CORRECT") != (second["grade"] == "CORRECT"):
        third, calls = grade([item], cwd)
        winner = third[item["id"]]
        votes.append(winner)
    return {
        "grade": winner["grade"],
        "reason": winner.get("reason", ""),
        "votes": [{"grade": v["grade"], "reason": v.get("reason", "")} for v in votes],
    }, calls


def grade_rows(
    rows: list[Record], active: list[Record], out: Path, run_date: str
) -> tuple[list[Record], list[Record]]:
    pending = []
    verdicts: dict[str, Record] = {}
    for row, case in zip(rows, active, strict=True):
        trace = json.loads((out / "traces" / f"{case['id']}.json").read_text())
        item, reason = grade_inputs(case, row, trace, run_date)
        if item:
            pending.append(item)
        else:
            label = "NOT_ATTEMPTED" if reason == "NOT_ATTEMPTED" else "INCORRECT"
            verdicts[row["id"]] = {"grade": label, "reason": reason, "votes": []}
    cwd = out / "agent-cwd"
    first, calls = grade_pass(pending, cwd)
    second, other_calls = grade_pass(list(reversed(pending)), cwd)
    calls.extend(other_calls)
    for item in pending:
        key = item["id"]
        verdicts[key], extra = decide(item, first[key], second[key], cwd)
        calls.extend(extra)
    return [{**row, **verdicts[row["id"]]} for row in rows], calls


def run(args: argparse.Namespace) -> Record:
    checkout, out = args.checkout.resolve(), args.out.resolve()
    hearth = checkout / ".venv/bin/hearth"
    git = ["git", "-C", str(checkout)]
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if subprocess.check_output(
        [*git, "status", "--porcelain", "--", "src", "uv.lock", "pyproject.toml"]
    ):
        raise ValueError("Target checkout has local product changes")
    now = datetime.now(UTC)
    panel_hash = digest((HARD / "questions.jsonl" if args.hard else PANEL).read_bytes())
    active = panel(now.date(), args.noise, hard=args.hard)
    # Fresh directory per invocation isolates the daemon, profile, answerer and cache.
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    home, neutral, traces = out / "home", out / "agent-cwd", out / "traces"
    for p in (home, neutral, traces):
        p.mkdir(mode=0o700)
    config, server_env, target = setup_server(checkout, out)
    print(f"{revision} {len(active)} questions · {MODEL} · {target}", flush=True)
    rows = []
    started = time.monotonic()
    try:
        for case in active:
            row, trace = ask(case, neutral, config)
            if args.hard:
                row["cause"] = case["cause"]
            row["question_hash"] = digest(json.dumps(case, sort_keys=True).encode())
            rows.append(row)
            (traces / f"{case['id']}.json").write_text(json.dumps(trace))
            with (out / "answers.jsonl").open("a") as f:
                f.write(json.dumps(row) + "\n")
            print(case["id"], row["subtype"], len(trace), row["seconds"], flush=True)
            time.sleep(4)
    finally:
        subprocess.run(
            [hearth, "daemon", "stop"],
            env={**os.environ, **server_env},
            cwd=neutral,
            capture_output=True,
            timeout=45,
            check=True,
        )
    if subprocess.check_output(
        [*git, "rev-parse", "HEAD"], text=True
    ).strip() != revision or subprocess.check_output(
        [*git, "status", "--porcelain", "--", "src", "uv.lock", "pyproject.toml"]
    ):
        raise ValueError("Target changed during the run")
    rows, grader_calls = grade_rows(rows, active, out, now.date().isoformat())
    result = {
        "revision": revision,
        "protocol": 3,
        "model": MODEL,
        "grader": MODEL,
        "started": now.isoformat(),
        "panel_sha256": panel_hash,
        "elapsed_s": round(time.monotonic() - started, 2),
        "grader_calls": grader_calls,
        "rows": rows,
    }
    (out / "run.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--lock-runner", type=Path, help="Shared with_search_lock.py wrapper")
    parser.add_argument(
        "--hard", action="store_true", help="Use the hard panel and its 20-question noise subset"
    )
    parser.add_argument("--noise", action="store_true")
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--show", type=Path, help="Print a stored run offline")
    parser.add_argument("--under-lock", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    previous = json.loads(args.compare.read_text()) if args.compare else None
    if args.show:
        result = json.loads(args.show.read_text())
    else:
        if not all((args.checkout, args.out, args.lock_runner)):
            parser.error("A live run needs --checkout, --out and --lock-runner")
        if previous is not None and previous["protocol"] != 3:
            parser.error("Incompatible comparison run; this runner uses grading protocol 3")
        if not args.under_lock:
            cmd = [
                sys.executable,
                str(args.lock_runner),
                "--",
                sys.executable,
                *sys.argv,
                "--under-lock",
            ]
            raise SystemExit(subprocess.call(cmd))
        result = run(args)
    summary(result, previous)


if __name__ == "__main__":
    main()
