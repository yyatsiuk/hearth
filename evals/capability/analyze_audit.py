"""Audit tables for decisions, invalid attempts and the sensitivity of the primary result."""

from collections import Counter
from statistics import mean

from evals.capability.analyze_data import ARMS, InvalidAttempt, Trial
from evals.capability.analyze_stats import Pair, pairs

type Table = list[dict[str, object]]


def adjudicated(t: Trial) -> bool:
    return t.grade.model_decision is not None or t.grade.human_decision is not None


def adjudication_sensitivity(trials: list[Trial], arms: tuple[str, str]) -> Table:
    matched = pairs(trials, *arms)
    result: Table = []
    for left, right in ((True, True), (False, False), (True, False), (False, True)):
        counts = Counter(
            (left if adjudicated(a) else a.correct, right if adjudicated(b) else b.correct)
            for a, b in matched
        )
        p = Pair(counts[True, True], counts[True, False], counts[False, True], counts[False, False])
        result.append(
            {
                "adjudicated_hearth": "correct" if left else "incorrect",
                "adjudicated_builtin": "correct" if right else "incorrect",
                "pairs": p.n,
                "hearth_correct": p.both + p.left,
                "builtin_correct": p.both + p.right,
                "hearth_only": p.left,
                "builtin_only": p.right,
                "two_sided_p": p.p,
            }
        )
    return result


def failure_accounting(trials: list[Trial], invalid: list[InvalidAttempt]) -> dict[str, Table]:
    runner = Counter((row.arm, row.counted_cause) for row in invalid if row.role is None)
    roles = Counter((row.role, row.counted_cause) for row in invalid if row.role is not None)
    no_answer = Counter(
        (t.run.arm, t.grade.failure_tag or "unclassified")
        for t in trials
        if t.grade.outcome == "NO ANSWER"
    )
    return {
        "Runner INVALID attempts by arm and cause (all passes)": [
            {
                "arm": arm,
                "vendor": runner[arm, "vendor"],
                "harness": runner[arm, "harness"],
                "unclassified": runner[arm, "unclassified"],
                "legacy_unknown": runner[arm, "unknown"],
            }
            for arm in ARMS
        ],
        "Role INVALID attempts by role and cause": [
            {"role": role, "cause": cause, "invalid_attempts": count}
            for (role, cause), count in sorted(roles.items())
        ],
        "NO ANSWER by arm and tag (all passes)": [
            {"arm": arm, "tag": tag, "no_answers": count}
            for (arm, tag), count in sorted(no_answer.items())
        ],
        "Pairs that exhausted INVALID retries": [
            {
                "id": t.task.id,
                "arm": t.run.arm,
                "pass": t.run.pass_number,
                "last_reason": t.run.failure_tag,
            }
            for t in trials
            if t.run.failure_cause == "invalid_exhausted"
        ],
    }


def accounting(trials: list[Trial], invalid: list[InvalidAttempt]) -> dict[str, Table]:
    paired = [t.grade.votes for t in trials if len(t.grade.votes) == 2]
    agreed = sum(v[0].agrees(v[1]) for v in paired)
    usage: Table = []
    attempts = Counter(row.arm for row in invalid if row.role is None)
    for arm in ARMS:
        mine = [t for t in trials if t.run.arm == arm]
        steps = [t.run.turns for t in mine if t.run.turns is not None]
        tokens = [t.run.total_tokens for t in mine if t.run.total_tokens is not None]
        dollars = [t.run.cost_usd for t in mine if t.run.cost_usd is not None]
        usage.append(
            {
                "arm": arm,
                "runs": len(mine),
                "invalid_attempts": attempts[arm],
                "adjudications": sum(adjudicated(t) for t in mine),
                "budget_hits": sum(t.run.budget_hit for t in mine),
                "failed_heading_captures": sum(t.grade.heading_capture == "failed" for t in mine),
                "steps_reported": len(steps),
                "total_steps": sum(steps) if steps else None,
                "mean_steps": mean(steps) if steps else None,
                "tokens_reported": len(tokens),
                "observed_total_tokens": sum(tokens) if tokens else None,
                "usd_reported": len(dollars),
                "observed_usd": sum(dollars) if dollars else None,
            }
        )
    return {
        "Grader agreement across all passes": [
            {
                "model_pairs": len(paired),
                "agreed": agreed,
                "agreement_rate": agreed / len(paired) if paired else None,
                "human_decisions": sum(t.grade.human_decision is not None for t in trials),
                "model_decisions": sum(t.grade.model_decision is not None for t in trials),
            }
        ],
        "Human adjudications": [
            {
                "id": t.task.id,
                "arm": t.run.arm,
                "pass": t.run.pass_number,
                "outcome": t.grade.outcome,
                "reason": t.grade.human_decision.reason,
            }
            for t in trials
            if t.grade.human_decision
        ],
        "Blind model adjudications": [
            {
                "id": t.task.id,
                "arm": t.run.arm,
                "pass": t.run.pass_number,
                "vendor": t.grade.model_decision.vendor,
                "model": t.grade.model_decision.model,
                "outcome": t.grade.outcome,
                "reason": t.grade.model_decision.reason,
            }
            for t in trials
            if t.grade.model_decision
        ],
        "Script disagreements with agreeing graders": [
            {
                "id": t.task.id,
                "arm": t.run.arm,
                "pass": t.run.pass_number,
                "script": t.grade.script,
                "agreed_grade": t.grade.outcome,
            }
            for t in trials
            if len(t.grade.votes) == 2
            and t.grade.votes[0].agrees(t.grade.votes[1])
            and t.grade.script is not None
            and t.grade.script != t.grade.outcome
            and not adjudicated(t)
        ],
        "Invalid attempts by arm or role and step": [
            {"arm_or_role": arm, "step": step, "invalid_attempts": count}
            for (arm, step), count in sorted(
                Counter((row.role or row.arm, row.step) for row in invalid).items()
            )
        ],
        "Recorded usage across all passes": usage,
    }
