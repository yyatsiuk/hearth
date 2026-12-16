"""Exercise the two-phase run with a local stand-in for Claude Code and invented questions."""

import json
import sys
import time
from pathlib import Path

import pytest
from evals.neutral import neutral_eval, sample
from evals.neutral.arms import Runtime
from evals.neutral.fetch_questions import write_questions
from evals.neutral.model import events
from evals.neutral.outcomes import read_csv

from tests.support.platform import posix_shell


@posix_shell
def test_resume_grades_blindly_and_exports_only_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "questions.jsonl"
    items = [
        sample.Question(
            set="frames",
            question=text,
            gold="lilac",
            core=core,
            id=sample.question_id("frames", text),
        )
        for text, core in [
            ("Tint of the second paper clock?", False),
            ("Tint of the first paper clock?", True),
        ]
    ]
    monkeypatch.setattr(sample, "FROZEN_SHA256", write_questions(path, items))
    monkeypatch.setattr(time, "sleep", lambda _: None)
    # The stand-in checks the same argv, stdin and output formats that the CLI receives.
    cli = tmp_path / "stand-in"
    cli.write_text(
        f"#!{sys.executable}\n"
        + """import json, sys
from pathlib import Path
args = sys.argv[1:]
prompt = sys.stdin.read()
assert "--strict-mcp-config" in args
if args[args.index("--output-format") + 1] == "stream-json":
    assert json.loads(Path(args[args.index("--mcp-config") + 1]).read_text()) == {"mcpServers": {}}
    assert args[args.index("--max-turns") + 1] == "8"
    arm = args[args.index("--tools") + 1]
    with Path(__file__).with_suffix(".calls").open("a") as log:
        log.write(("core" if "first" in prompt else "extra") + "/" + (arm or "none") + "\\n")
    print(json.dumps({"type":"result","result":"lilac" if arm else "NOT FOUND","usage":{
        "input_tokens":10,"cache_read_input_tokens":20,"cache_creation_input_tokens":3}}))
else:
    assert args[args.index("--tools") + 1] == ""
    assert "builtin" not in prompt and "=== case 1 ===" in prompt and "=== case 2 ===" not in prompt
    assert "Gold answer: lilac" in prompt and "Predicted answer: lilac" in prompt
    print(json.dumps({"result":json.dumps({"cases":[{"id":1,"grade":"CORRECT"}]})}))
""",
        encoding="utf-8",
    )
    cli.chmod(0o700)
    output = tmp_path / "trial.csv"
    args = neutral_eval.arguments().parse_args(
        [
            "--claude",
            str(cli),
            "--arms",
            "none",
            "builtin",
            "--questions",
            str(path),
            "--out",
            str(output),
            "--core",
        ]
    )
    runtime = Runtime.from_args(args)
    neutral_eval.execute(args, runtime, {})
    args.core = False
    neutral_eval.execute(args, runtime, {})
    assert cli.with_suffix(".calls").read_text(encoding="utf-8").splitlines() == [
        "core/none",
        "core/WebSearch,WebFetch",
        "extra/WebSearch,WebFetch",
        "extra/none",
    ]
    rows = read_csv(output)
    assert [r.verdict for r in rows] == ["NOT_ATTEMPTED", "CORRECT", "CORRECT", "NOT_ATTEMPTED"]
    assert all(r.input_tokens == 33 for r in rows)
    public = output.read_text(encoding="utf-8") + capsys.readouterr().out
    assert "paper clock" not in public and "lilac" not in public


def test_idle_turn_requires_an_attached_tool_list() -> None:
    init = {
        "type": "system",
        "subtype": "init",
        "tools": ["mcp__hearth__invented"],
        "mcp_servers": [{"name": "hearth", "status": "connected"}],
    }
    assert events(json.dumps(init)).has_list("hearth")
    assert not events(json.dumps({**init, "tools": []})).has_list("hearth")
    assert not events(json.dumps(init)).has_list(None)
