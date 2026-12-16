import json
from pathlib import Path

import pytest
from evals.capability import grok
from evals.capability.invalid import InvalidRun
from evals.capability.runtime import no_tools

from tests.support.platform import posix_shell


def stream(*events: dict[str, object]) -> str:
    return "\n".join(json.dumps(e) for e in events) + "\n"


INIT = {"type": "system", "subtype": "init", "model": grok.MODEL_LABEL}
DONE = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": '{"gold": "birch"}',
    "usage": {"inputTokens": 10, "outputTokens": 3},
}


@pytest.mark.parametrize("failure", [{"api_error_status": 429}, {"result": "Session limit"}])
def test_grok_preflight_recognizes_limits_in_json_without_stderr(
    failure: dict[str, object],
) -> None:
    raw = stream(INIT, {"type": "result", "is_error": True, **failure})
    with pytest.raises(InvalidRun, match="rate limit") as caught:
        grok.answer(raw, 1, "")
    assert caught.value.cause == "vendor"


def test_a_clean_stream_returns_the_final_reply_and_its_usage() -> None:
    text, usage = grok.answer(stream(INIT, {"type": "assistant"}, DONE), 0, "")
    assert text == '{"gold": "birch"}' and usage == {"inputTokens": 10, "outputTokens": 3}


@pytest.mark.parametrize(
    ("raw", "code", "err", "step", "cause"),
    [
        (
            stream(INIT, {"type": "tool_call", "subtype": "started"}, DONE),
            0,
            "",
            "isolation",
            "harness",
        ),
        (stream({**INIT, "model": "Grok 4.7 256K High"}, DONE), 0, "", "model", "harness"),
        (stream(INIT, {**DONE, "result": " "}), 0, "", "no-tools", "harness"),
        ("", 1, "Error: usage limit reached for this plan", "vendor", "vendor"),
        ("", 1, "Error: Authentication required", "no-tools", "harness"),
        (stream(INIT, {**DONE, "is_error": True}), 0, "", "no-tools", "harness"),
    ],
)
def test_a_reply_counts_only_from_the_pinned_model_with_no_tool_call(
    raw: str, code: int, err: str, step: str, cause: str
) -> None:
    with pytest.raises(InvalidRun) as caught:
        grok.answer(raw, code, err)
    assert caught.value.step == step and caught.value.cause == cause


@posix_shell
def test_no_tools_runs_grok_in_ask_mode_in_an_empty_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen.json"
    fake = tmp_path / "grok-build"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "prompt = sys.stdin.read()\n"
        f"json.dump({{'argv': sys.argv[1:], 'prompt': prompt, 'cwd': os.listdir('.'),"
        f" 'home': os.environ['HOME']}}, open({str(seen)!r}, 'w'))\n"
        f"print({json.dumps(json.dumps(INIT))})\n"
        f"print({json.dumps(json.dumps(DONE))})\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setattr(grok, "GROK", fake)
    assert no_tools("grok", "Which tree?", tmp_path) == '{"gold": "birch"}'
    call = json.loads(seen.read_text(encoding="utf-8"))
    assert call["argv"][:5] == ["agent", "--print", "--output-format", "stream-json", "--mode"]
    assert call["argv"][5] == "ask" and call["argv"][-2:] == ["--model", grok.MODEL]
    assert call["prompt"] == grok.PREFIX + "Which tree?" and call["cwd"] == []
    assert call["home"] != str(Path.home()) and call["home"].endswith("/home")
    usage = [
        json.loads(line)
        for line in (tmp_path / "no-tool-usage.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert usage[-1]["vendor"] == "grok" and usage[-1]["disposition"] == "accepted"
