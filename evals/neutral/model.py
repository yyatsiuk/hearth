"""The original answer prompts, event accounting and blind grading rubric."""

import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any

from evals.neutral.arms import Runtime, clean_env, tool_flags
from evals.neutral.outcomes import VERDICTS, Outcome
from evals.neutral.sample import Question

WITH_TOOLS = (
    "Answer the user's question using the web tools you have. Use as few tool calls as you "
    "need. Reply with the short answer on one line and nothing else. If the tools do not "
    "give you the answer, reply NOT FOUND. Do not answer from memory."
)
FROM_MEMORY = (
    "Answer the user's question from what you know. Reply with the short answer on one line "
    "and nothing else. If you do not know, reply NOT FOUND."
)
GRADE = """You grade predicted answers against a gold answer.
Reply with JSON only: {"cases": [{"id": 1, "grade": "CORRECT"}, ...]}
- CORRECT: the prediction states the gold answer's fact and contradicts none of it. Extra
  detail is fine; a last name alone for a person, or the number without its unit when the
  question names the unit, is fine; a number must match to the last significant figure of
  the gold answer.
- INCORRECT: the prediction states something that contradicts the gold answer.
- NOT_ATTEMPTED: the prediction gives no answer or does not commit to one."""
ISOLATION = ["--setting-sources", "", "--disable-slash-commands", "--no-session-persistence"]
INPUT = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
FAILED = "CALL FAILED"


@dataclass(frozen=True)
class Answer:
    id: str
    arm: str
    answer: str
    seconds: float
    tool_calls: int = 0
    input_tokens: int = 0
    cost: float = 0.0
    is_error: bool = False
    grade: str | None = None

    @property
    def needs_grade(self) -> bool:
        return (
            self.grade is None
            and "NOT FOUND" not in self.answer.upper()
            and self.answer != FAILED
            and not self.is_error
        )

    def outcome(self, dataset: str) -> Outcome:
        ok = self.answer != FAILED
        return Outcome(
            self.id,
            dataset,
            self.arm,
            self.grade if self.grade in VERDICTS and self.grade else "NOT_ATTEMPTED",
            self.tool_calls if ok else None,
            self.input_tokens if ok else None,
            self.seconds if ok else None,
        )


@dataclass(frozen=True)
class Turn:
    calls: int
    result: dict[str, Any]
    initialization: dict[str, Any]

    def has_list(self, server: str | None) -> bool:
        if not self.initialization:
            return False
        servers = self.initialization.get("mcp_servers", [])
        tools = self.initialization.get("tools", [])
        if server is None:
            return not servers and not tools
        return any(
            s.get("name") == server and s.get("status") == "connected" for s in servers
        ) and any(t.startswith(f"mcp__{server}__") for t in tools)


def events(stdout: str) -> Turn:
    calls = 0
    result = {}
    initialization = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "assistant":
            calls += sum(
                isinstance(b, dict) and b.get("type") == "tool_use"
                for b in (event.get("message") or {}).get("content") or []
            )
        elif event.get("type") == "system" and event.get("subtype") == "init":
            initialization = event
        elif event.get("type") == "result":
            result = event
    return Turn(calls, result, initialization)


def model_turn(
    runtime: Runtime, arm: str, config: str, system: str, prompt: str, turns: int, timeout: int
) -> Turn:
    done = subprocess.run(  # noqa: S603
        [
            runtime.claude,
            "-p",
            "--model",
            runtime.model,
            "--system-prompt",
            system,
            "--mcp-config",
            config,
            "--strict-mcp-config",
            *tool_flags(arm),
            *ISOLATION,
            "--output-format",
            "stream-json",
            "--verbose",
            "--max-turns",
            str(turns),
        ],
        input=prompt,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=clean_env(),
    )
    return events(done.stdout)


def input_tokens(result: dict[str, Any]) -> int:
    usage = result.get("usage") or {}
    return sum(int(usage.get(k) or 0) for k in INPUT)


def answer(runtime: Runtime, arm: str, config: str, q: Question) -> Answer:
    start = time.perf_counter()
    try:
        turn = model_turn(
            runtime,
            arm,
            config,
            FROM_MEMORY if arm == "none" else WITH_TOOLS,
            q["question"],
            8,
            600,
        )
    except subprocess.TimeoutExpired:
        return Answer(q["id"], arm, FAILED, 600.0)
    seconds = round(time.perf_counter() - start, 1)
    result = turn.result
    if not result:
        return Answer(q["id"], arm, FAILED, seconds)
    return Answer(
        q["id"],
        arm,
        str(result.get("result", "")).strip()[:300],
        seconds,
        turn.calls,
        input_tokens(result),
        float(result.get("total_cost_usd") or 0),
        bool(result.get("is_error")),
    )


def grade_batch(
    runtime: Runtime, rows: list[Answer], questions: dict[str, Question]
) -> dict[int, str]:
    prompt = "\n\n".join(
        f"=== case {i} ===\nQuestion: {questions[r.id]['question']}\n"
        f"Gold answer: {questions[r.id]['gold']}\nPredicted answer: {r.answer}"
        for i, r in enumerate(rows, 1)
    )
    for attempt in range(3):
        try:
            done = subprocess.run(  # noqa: S603
                [
                    runtime.claude,
                    "-p",
                    "--model",
                    runtime.model,
                    "--system-prompt",
                    GRADE,
                    "--tools",
                    "",
                    "--strict-mcp-config",
                    *ISOLATION,
                    "--output-format",
                    "json",
                ],
                input=prompt,
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
                env=clean_env(),
            )
            reply = json.loads(done.stdout)
            if reply.get("is_error"):
                raise ValueError("grader returned an error")
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(reply["result"]).strip())
            return {int(c["id"]): str(c.get("grade", FAILED)) for c in json.loads(raw)["cases"]}
        except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            if attempt == 2:
                print(f"grade call failed: {type(exc).__name__}", file=sys.stderr)
    return {}
