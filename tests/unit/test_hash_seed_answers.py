"""Selections with multiple matching dates, citations, promotion terms or bundle names."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime

import pytest

from hearth.answers.passages.citation import passage_question
from hearth.offers.cars.contracts import Ref
from hearth.offers.cars.guides.terms import terms
from hearth.offers.products.head import holds_name
from hearth.output.render import render_document
from tests.support.fake_engine import page


def _rows(joiner: str, milestone: str) -> list[str]:
    early, late = "March 12 2023", "August 19 2024"
    source = (
        "# Regional schedule\n\n| Route | Window |\n| --- | --- |\n"
        f"| Freight | Schedule {early} through {late} |\n| Express | Other dates |\n\n"
        "# Inspection log\n\n| Visit | Filed |\n| --- | --- |\n"
        f"| Survey | Record {milestone} |\n| Notice | Undated |\n\n"
        + "Archived administrative notes. "
        * 80
    )
    reply = render_document(
        page("https://example.com/schedule", text=source),
        1400,
        query=f"Compare {early} {joiner} {late}",
    )
    return [line for line in reply.splitlines() if line.startswith("|")]


def _answers() -> dict[str, object]:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    ref = Ref(source="maker", url="https://example.com/offer", read_at=now, locator="offer")
    # The model ends in the first word of the credit tier. Both spans are 16 characters.
    promotion = terms(
        "2% APR. 2030 A Excellent credit.", ref, now.date(), subject="2030 A Excellent"
    )
    return {
        "tables": _rows("versus", "March 12 2023"),
        "adjacent": _rows("and", "August 19 2024"),
        "promotion": [c.field for c in promotion] if promotion is not None else None,
        "question": passage_question(
            "According to Code 72, which limit applies in Memo 31?",
            "**Code:**\n72\n\n**Memo:**\n31\n\n# Limits\n",
        ),
        "bundle": holds_name(
            ("console", "with", "lunar", "relay", "and", "alpine", "rally"),
            frozenset({("lunar", "relay"), ("alpine", "rally")}),
        ),
    }


@pytest.fixture(scope="module")
def seeded_answers() -> list[dict[str, object]]:
    return [
        json.loads(
            subprocess.check_output(
                [sys.executable, "-m", "tests.unit.test_hash_seed_answers"],
                env={**os.environ, "PYTHONHASHSEED": str(seed)},
                text=True,
                encoding="utf-8",
            )
        )
        for seed in (1, 6)
    ]


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        pytest.param("promotion", ["apr_pct", "credit_tier"], marks=pytest.mark.slow),
        ("question", "which limit applies in Memo 31"),
        ("bundle", "lunar relay"),
    ],
)
def test_ambiguous_matches_have_stable_answers(
    seeded_answers: list[dict[str, object]], key: str, expected: object
) -> None:
    assert [answers[key] for answers in seeded_answers] == [expected] * len(seeded_answers)


@pytest.mark.parametrize("key", ["tables", "adjacent"])
def test_comparison_keeps_range_and_single_date_rows(
    seeded_answers: list[dict[str, object]], key: str
) -> None:
    result = [answers[key] for answers in seeded_answers]
    assert all(rows == result[0] for rows in result)
    assert isinstance(result[0], list)
    assert [row.split("|")[1].strip() for row in result[0] if "---" not in row] == [
        "Route",
        "Freight",
        "Visit",
        "Survey",
    ]


@pytest.mark.parametrize("prefix", ["According to Code 72, ", "Code 72: "])
@pytest.mark.parametrize(
    "subject", ["in Memo 31", "under Memo 31", "per Memo 31", "according to Memo 31", "(Memo 31)"]
)
def test_leading_citation_wins_when_the_subject_is_printed_first(prefix: str, subject: str) -> None:
    front = "**Memo:**\n31\n\n**Code:**\n72\n\n# Limits"
    question = f"which limit applies {subject}"
    assert passage_question(f"{prefix}{question}?", front) == question


def test_longer_identifier_still_wins_across_citation_positions() -> None:
    front = "**Code:**\n72\n\n**Memorandum:**\n31\n\n# Limits"
    question = "According to Code 72, which limit applies"
    assert passage_question(f"{question} in Memorandum 31?", front) == question


def test_bundle_prefers_the_full_name_at_the_same_position() -> None:
    title = ("console", "with", "lunar", "relay", "deluxe")
    names = frozenset({("lunar", "relay"), ("lunar", "relay", "deluxe")})
    assert holds_name(title, names) == "lunar relay deluxe"


if __name__ == "__main__":
    print(json.dumps(_answers()))
