"""Run a panel's fixed questions through interleaved web-tool arms."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import mean

from real_tasks_agent import MODEL, Record, ask, grade, grade_inputs
from real_tasks_providers import ALLOWED, HEARTH_ARMS, rival_config, tavily_meter

from hearth.config import paths
from hearth.tools.sets import TOOL_SETS

# A panel is a directory outside the tree: questions.jsonl, at most one noise-<N>.txt and
# its saved runs. The example panel in the tree shows the format.
EXAMPLE = Path(__file__).resolve().parents[1] / "example-panel"
QUESTIONS = "questions.jsonl"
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


def default_panel(hard: bool) -> Path:
    """`$HEARTH_EVALS_DIR/panels/real-tasks` or `.../hard-tasks`."""
    return paths().evals / "panels" / ("hard-tasks" if hard else "real-tasks")


def require_panel(directory: Path) -> Path:
    """The panel's question file, or a stop that says where a panel goes."""
    path = directory / QUESTIONS
    if not path.is_file():
        raise SystemExit(
            f"No panel at {directory}: a panel is a directory holding {QUESTIONS} (and, for "
            "--noise, one noise-<N>.txt). Put one there, set HEARTH_EVALS_DIR to the folder "
            f"whose panels/ holds it, or pass --panel {EXAMPLE} to run the example panel."
        )
    return path


def locate(path: Path, directory: Path) -> Path:
    """A saved run named as given, or else by its name inside the panel directory."""
    return path if path.exists() or path.is_absolute() else directory / path


def noise_ids(directory: Path) -> list[str]:
    files = sorted(directory.glob("noise-*.txt"))
    if len(files) != 1 or not files[0].stem.removeprefix("noise-").isdigit():
        raise ValueError(f"The fixed noise panel needs exactly one noise-<N>.txt in {directory}")
    size = int(files[0].stem.removeprefix("noise-"))
    ids = files[0].read_text().split()
    if len(ids) != size or len(set(ids)) != size:
        raise ValueError(f"The fixed noise panel needs {size} distinct active questions")
    return ids


def panel(directory: Path, today: date, subset: bool) -> list[Record]:
    cases = read_rows(require_panel(directory))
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
        ids = noise_ids(directory)
        pool = {r["id"]: r for r in active}
        if not set(ids) <= pool.keys():
            raise ValueError(f"The fixed noise panel needs {len(ids)} distinct active questions")
        active = [pool[i] for i in ids]
    if not active:
        raise ValueError("No active questions")
    return active


def score_table(rows: list[Record]) -> None:
    hard = all("cause" in r for r in rows)
    group_key = "cause" if hard else "domain"
    output_header = " Output tokens/Q |" if hard else ""
    print(
        f"| {group_key.title()} | Correct | Tool calls/Q | Input tokens/Q |{output_header} Seconds/Q |"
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
            f"{sum(len(r['tools']) for r in rows)} tool calls, {len(grades)} grader calls"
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


def setup_server(checkout: Path, out: Path, tools: str) -> tuple[Path, dict[str, str], str]:
    server_env = {
        "HEARTH_HOME": str(out / "home"),
        "PYTHONPATH": str(checkout / "src"),
        "HEARTH_MCP__TOOLS": tools,
        "HEARTH_FALLBACK": '{"firecrawl":{"enabled":false,"monthly_credit_cap":0,"credentials":"env:HEARTH_EVAL_UNUSED_CREDENTIAL"}}',
        "HEARTH_CONNECTED_STARTUP": '{"enabled":false}',
        "HEARTH_CONNECTED_KEEPALIVE": '{"enabled":false}',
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
assert not settings.connected_mcp and not settings.connected_startup.enabled
assert not settings.connected_any_site.enabled and not settings.connected_keepalive.enabled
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
                        "args": ["mcp"] if tools == "all" else ["mcp", "--tools", tools],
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


def resume_prefix(
    source: Path, dirs: dict[str, Path], active: list[Record], manifest: Record
) -> dict[str, list[Record]]:
    """Keep only groups with one saved answer and trace per arm. Preserve the original files."""
    old = json.loads((source / "manifest.json").read_text())
    if {**old, "started": None} != {**manifest, "started": None}:
        raise ValueError("Resume source has a different panel, revision, protocol or arm order")
    prior = {a: source / a if len(dirs) > 1 else source for a in dirs}
    logs = {
        a: read_rows(p / "answers.jsonl") if (p / "answers.jsonl").exists() else []
        for a, p in prior.items()
    }
    n = min(len(log) for log in logs.values())
    result = {}
    for arm, log in logs.items():
        if len(log) > len(active):
            raise ValueError("Unexpected extra checkpoint rows")
        for row, case in zip(log, active[: len(log)], strict=True):
            if (
                row["arm"] != arm
                or row["id"] != case["id"]
                or row["question_hash"] != digest(json.dumps(case, sort_keys=True).encode())
            ):
                raise ValueError("Checkpoint contains an unpaired question")
        result[arm] = log[:n]
        for row in result[arm]:
            filename = Path("traces") / (row["id"] + ".json")
            shutil.copyfile(prior[arm] / filename, dirs[arm] / filename)
        (dirs[arm] / "answers.jsonl").write_text("".join(json.dumps(r) + "\n" for r in result[arm]))
    for group in zip(*result.values(), strict=True):
        if len({r["started_question"] for r in group}) != 1:
            raise ValueError("Arms did not share a question timestamp")
    print(f"Recovered {n} complete groups from {source}", flush=True)
    return result


def run(args: argparse.Namespace) -> list[Record]:
    checkout, out = args.checkout.resolve(), args.out.resolve()
    hearth = checkout / ".venv/bin/hearth"
    git = ["git", "-C", str(checkout)]
    revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if subprocess.check_output(
        [*git, "status", "--porcelain", "--", "src", "uv.lock", "pyproject.toml"]
    ):
        raise ValueError("Target checkout has local product changes")
    now = datetime.now(UTC)
    panel_hash = digest(require_panel(args.panel).read_bytes())
    active = panel(args.panel, now.date(), args.noise)
    # Fresh directory per invocation isolates the daemon, profile, answerer and cache.
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    arms: list[str] = args.arms
    dirs = {a: out / a if len(arms) > 1 else out for a in arms}
    configs = {}
    server_envs: dict[str, dict[str, str]] = {}
    key_file = args.tavily_key_file.expanduser().resolve()
    for arm, directory in dirs.items():
        directory.mkdir(exist_ok=True, mode=0o700)
        for name in ("agent-cwd", "traces"):
            (directory / name).mkdir(mode=0o700)
        if arm in HEARTH_ARMS:
            (directory / "home").mkdir(mode=0o700)
            configs[arm], server_envs[arm], target = setup_server(
                checkout, directory, args.hearth_tools if arm == "hearth" else HEARTH_ARMS[arm]
            )
            print(f"{arm} from {target}", flush=True)
        else:
            configs[arm] = rival_config(arm, key_file, directory)
    print(f"{revision} · {len(active)} questions · {MODEL} · {arms}", flush=True)
    manifest = {
        "revision": revision,
        "panel_sha256": panel_hash,
        "protocol": 3,
        "model": MODEL,
        "arms": arms,
        "repeat": args.noise,
        "started": now.isoformat(),
    }
    if "hearth" in arms and args.hearth_tools != HEARTH_ARMS["hearth"]:
        manifest["hearth_tools"] = args.hearth_tools
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    by_arm: dict[str, list[Record]] = {a: [] for a in arms}
    if args.resume_from:
        by_arm = resume_prefix(args.resume_from, dirs, active, manifest)
    offset = len(by_arm[arms[0]])
    billing: list[Record] = []
    started = time.monotonic()
    if "tavily" in arms:
        if args.resume_from:
            prior = args.resume_from / "tavily" if len(arms) > 1 else args.resume_from
            billing.append(json.loads((prior / "billing.json").read_text())[0])
        else:
            billing.append(tavily_meter(key_file))
        (dirs["tavily"] / "billing.json").write_text(json.dumps(billing, indent=2))
    try:
        for i, case in enumerate(active[offset:], offset):
            utc = datetime.now(UTC)
            # Rotate the first provider, including a different starting arm on the repeat.
            k = (i + int(args.noise)) % len(arms)
            for arm in arms[k:] + arms[:k]:
                directory = dirs[arm]
                row, trace = ask(case, directory / "agent-cwd", configs[arm], arm, utc=utc)
                row.update(
                    started_question=utc.isoformat(),
                    question_hash=digest(json.dumps(case, sort_keys=True).encode()),
                )
                if args.hard:
                    row["cause"] = case["cause"]
                (directory / "traces" / f"{case['id']}.json").write_text(json.dumps(trace))
                by_arm[arm].append(row)
                with (directory / "answers.jsonl").open("a") as f:
                    f.write(json.dumps(row) + "\n")
                print(
                    case["id"], arm, row["subtype"], len(row["tools"]), row["seconds"], flush=True
                )
                time.sleep(4 if arm in HEARTH_ARMS else 1)
    finally:
        for arm, server_env in server_envs.items():
            subprocess.run(
                [hearth, "daemon", "stop"],
                env={**os.environ, **server_env},
                cwd=dirs[arm] / "agent-cwd",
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
    if "tavily" in arms:
        billing.append(tavily_meter(key_file))
        (dirs["tavily"] / "billing.json").write_text(json.dumps(billing, indent=2))
    results: list[Record] = []
    for arm, directory in dirs.items():
        rows, grader_calls = grade_rows(by_arm[arm], active, directory, now.date().isoformat())
        result: Record = {
            "arm": arm,
            "revision": revision,
            "protocol": 3,
            "model": MODEL,
            "grader": MODEL,
            "started": now.isoformat(),
            "panel_sha256": panel_hash,
            "grader_calls": grader_calls,
            "rows": rows,
            "resumed_groups": offset,
        }
        if arm in HEARTH_ARMS:
            result["hearth_tools"] = args.hearth_tools if arm == "hearth" else HEARTH_ARMS[arm]
        results.append(result)
    elapsed = round(time.monotonic() - started, 2)
    for result in results:
        result["elapsed_s"] = elapsed
        result["timing_basis"] = (
            "Wall time of this invocation, shared by all arms, including pacing and grading."
            + (f" Excludes the earlier collection of {offset} retained groups." if offset else "")
        )
        (dirs[result["arm"]] / "run.json").write_text(json.dumps(result, indent=2) + "\n")
    return results


def dry_run(args: argparse.Namespace, previous: Record | None) -> None:
    """Check the panel, its noise list and the comparison run; ask nothing."""
    path = require_panel(args.panel)
    try:
        active = panel(args.panel, datetime.now(UTC).date(), args.noise)
    except ValueError as error:
        raise SystemExit(f"Panel {args.panel} would not start: {error}") from error
    print(f"Panel {args.panel}: {len(active)} active of {len(read_rows(path))} questions")
    print(f"Panel sha256 {digest(path.read_bytes())}; arms {args.arms}; dry run, nothing asked")
    if args.hard and not all("cause" in r for r in active):
        raise SystemExit("--hard needs a cause on every question")
    if previous is not None:
        if previous["protocol"] != 3:
            raise SystemExit("Incompatible comparison run; this runner uses grading protocol 3")
        print(f"Compare with a protocol 3 run of {len(previous['rows'])} questions")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--lock-runner",
        type=Path,
        help="Optional Python wrapper that acquires a lock and runs the command after --",
    )
    parser.add_argument(
        "--panel",
        type=Path,
        help="Panel directory (default: $HEARTH_EVALS_DIR/panels/real-tasks, or hard-tasks)",
    )
    parser.add_argument(
        "--hard", action="store_true", help="A panel whose rows carry a cause (the hard panel)"
    )
    parser.add_argument("--noise", action="store_true", help="Only the IDs in noise-<N>.txt")
    parser.add_argument(
        "--dry-run", action="store_true", help="Check the panel and stop before any answer"
    )
    parser.add_argument(
        "--resume-from",
        type=Path,
        help="Recover completed question groups from an interrupted run into a fresh output directory",
    )
    parser.add_argument("--arms", nargs="+", choices=tuple(ALLOWED), default=["hearth"])
    parser.add_argument(
        "--hearth-tools",
        choices=TOOL_SETS,
        default=HEARTH_ARMS["hearth"],
        help="Tool set for the hearth arm (historical runs used all)",
    )
    parser.add_argument(
        "--tavily-key-file", type=Path, default=Path.home() / ".hearth/evals/answers/tavily.key"
    )
    parser.add_argument("--compare", type=Path)
    parser.add_argument("--show", type=Path, help="Print a stored run offline")
    parser.add_argument("--under-lock", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if len(set(args.arms)) != len(args.arms):
        parser.error("Each arm must occur once")
    args.panel = (args.panel or default_panel(args.hard)).expanduser().resolve()
    previous = json.loads(locate(args.compare, args.panel).read_text()) if args.compare else None
    if args.show:
        results = [json.loads(locate(args.show, args.panel).read_text())]
    elif args.dry_run:
        dry_run(args, previous)
        return
    else:
        if not args.checkout or not args.out:
            parser.error("A live run needs --checkout and --out")
        if previous is not None and previous["protocol"] != 3:
            parser.error("Incompatible comparison run; this runner uses grading protocol 3")
        if args.lock_runner and not args.under_lock:
            cmd = [
                sys.executable,
                str(args.lock_runner),
                "--",
                sys.executable,
                *sys.argv,
                "--under-lock",
            ]
            raise SystemExit(subprocess.call(cmd))
        results = run(args)
    for result in results:
        print(result.get("arm", "hearth"))
        summary(result, previous)


if __name__ == "__main__":
    main()
