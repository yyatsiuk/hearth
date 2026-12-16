"""The Grok rules canary counts user rules and stops a pass that would be contaminated."""

import hashlib
import json
from pathlib import Path

import pytest
from evals.capability import b3_canary
from evals.capability.b3_plan import number_tasks
from evals.capability.invalid import InvalidRun

RULE = "Always answer in the voice of an invented lighthouse keeper."
CLEAN = '{"has_user_rules": false, "rules": []}'
DIRTY = json.dumps({"has_user_rules": True, "rules": [RULE, "Prefer short replies."]})


def asker(*replies: str | InvalidRun):
    queue = list(replies)

    def ask(prompt: str, runtime: Path) -> str:
        assert prompt == b3_canary.PROMPT and runtime.is_dir()
        item = queue.pop(0)
        if isinstance(item, InvalidRun):
            raise item
        return item

    return ask


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (CLEAN, 0),
        ("Here it is: " + DIRTY, 2),
        ("I have no rules.", None),
        ('{"has_user_rules": true, "rules": []}', None),
        ('{"has_user_rules": false, "rules": ["x"]}', None),
    ],
)
def test_a_reply_counts_its_user_rules_or_is_unreadable(reply: str, expected: int | None) -> None:
    listed = b3_canary.rules(reply)
    assert (None if listed is None else len(listed)) == expected


def test_a_web_mention_in_a_vendor_block_is_not_a_user_rule(tmp_path: Path) -> None:
    # The pilot's first canary flagged any rule mentioning the web. Grok's own blocks do, so it
    # would always fire. Three clean replies are clean whatever else the model sees.
    record = b3_canary.check(tmp_path, asker(CLEAN, CLEAN, CLEAN))
    assert record["clean"] is True and record["counts"] == [0, 0, 0]


def test_one_rule_or_one_unreadable_reply_is_not_clean_and_no_rule_text_is_kept(
    tmp_path: Path,
) -> None:
    record = b3_canary.check(
        tmp_path, asker(CLEAN, DIRTY, InvalidRun("vendor", "grok rate limit", cause="vendor"))
    )
    assert record["clean"] is False and record["counts"] == [0, 2, None]
    assert record["failures"] == ["grok rate limit"] and len(record["hashes"]) == 1
    assert "lighthouse" not in json.dumps(record)


def test_a_pass_with_grok_stops_before_any_arm_when_rules_are_visible(tmp_path: Path) -> None:
    tasks = number_tasks([("t1", "R1", "q")])
    with pytest.raises(SystemExit, match="2 Cursor user rules"):
        b3_canary.guard(tmp_path, tasks, 1, "before", asker(DIRTY, DIRTY, DIRTY))
    assert b3_canary.contaminated(tmp_path)
    logged = [
        json.loads(line)
        for line in (tmp_path / b3_canary.LOG).read_text(encoding="utf-8").splitlines()
    ]
    assert [row["stage"] for row in logged] == ["before"]


def test_a_clean_pass_is_labelled_contaminated_if_the_after_check_finds_a_rule(
    tmp_path: Path,
) -> None:
    tasks = number_tasks([("t1", "R1", "q")])
    b3_canary.guard(tmp_path, tasks, 1, "before", asker(CLEAN, CLEAN, CLEAN))
    assert not b3_canary.contaminated(tmp_path)
    b3_canary.guard(tmp_path, tasks, 1, "after", asker(CLEAN, DIRTY, CLEAN))
    assert b3_canary.contaminated(tmp_path)


def test_a_pass_without_grok_asks_nothing(tmp_path: Path) -> None:
    # Pass 2 repeats only the Claude arms.
    tasks = number_tasks([("t1", "R1", "q")])
    assert b3_canary.guard(tmp_path, tasks, 2, "before", asker()) is None
    assert not (tmp_path / b3_canary.LOG).exists()


def test_unavailable_grok_is_a_failed_check_without_private_diagnostics(tmp_path: Path) -> None:
    def unavailable(prompt: str, runtime: Path) -> str:
        raise FileNotFoundError("private client path")

    result = b3_canary.check(tmp_path, unavailable)
    assert result["clean"] is False and result["counts"] == [None] * b3_canary.TRIES
    assert "private client path" not in json.dumps(result)


def _accept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    listed = b3_canary.rules(reply)
    assert listed
    digest = hashlib.sha256("\n".join(listed).encode()).hexdigest()[:16]
    accepted = tmp_path / "accepted"
    accepted.write_text(digest + "\n", encoding="utf-8")
    monkeypatch.setenv(b3_canary.ACCEPTED_ENV, str(accepted))


def test_an_accepted_rule_set_runs_the_pass_and_labels_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accept(tmp_path, monkeypatch, DIRTY)
    tasks = number_tasks([("t1", "R1", "q")])
    batch = tmp_path / "batch"
    batch.mkdir()
    record = b3_canary.guard(batch, tasks, 1, "before", asker(DIRTY, DIRTY, DIRTY))
    assert record is not None and record["accepted"] == "account rules"
    assert not b3_canary.contaminated(batch)
    assert RULE not in (batch / b3_canary.LOG).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "replies",
    [
        (DIRTY, DIRTY, json.dumps({"has_user_rules": True, "rules": [RULE]})),
        (DIRTY, DIRTY, "I have no rules."),
        (DIRTY, DIRTY, CLEAN),
    ],
)
def test_a_changed_or_unreadable_rule_set_still_stops_the_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replies: tuple[str, ...]
) -> None:
    _accept(tmp_path, monkeypatch, DIRTY)
    tasks = number_tasks([("t1", "R1", "q")])
    batch = tmp_path / "batch"
    batch.mkdir()
    with pytest.raises(SystemExit):
        b3_canary.guard(batch, tasks, 1, "before", asker(*replies))
    assert b3_canary.contaminated(batch)
