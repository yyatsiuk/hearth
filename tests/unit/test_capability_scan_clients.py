"""Exercise image attachment at the no-tool process boundary, without a login or a model."""

import base64
import json
import subprocess
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from evals.capability import grok, runtime, tasks
from evals.capability.commands import Pins
from evals.capability.held_readers import ReplyBook
from evals.capability.isolation import SONNET, Session

PNG = b"\x89PNG\r\n\x1a\nfixture"


def test_claude_receives_an_image_block_on_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = Session(tmp_path, tmp_path, tmp_path, {})
    monkeypatch.setattr(runtime, "session", lambda vendor: nullcontext(session))
    monkeypatch.setattr(runtime, "load_pins", lambda path: Pins("test", "low", "fixture"))
    catalog = json.loads(runtime.MANIFEST.read_bytes())["cc_builtin"]
    init = {
        "type": "system",
        "subtype": "init",
        "model": SONNET,
        "tools": [],
        "skills": catalog["skills"],
        "plugins": [{"name": p, "path": "builtin"} for p in catalog["plugins"]],
        "agents": catalog["agents"],
        "mcp_servers": [],
    }
    result = {"type": "result", "result": "{}", "is_error": False}
    run = Mock(return_value=(json.dumps(init) + "\n" + json.dumps(result), "", 0, False, 0))
    monkeypatch.setattr(runtime, "invoke", run)
    assert runtime.no_tools("claude", tasks.ImagePrompt("fixture", PNG), tmp_path) == "{}"
    args = run.call_args.args[0]
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--input-format") + 1] == "stream-json"
    packet = json.loads(run.call_args.kwargs["prompt_input"])
    assert packet["type"] == "user" and packet["message"]["role"] == "user"
    image, text = packet["message"]["content"]
    assert image == {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.b64encode(PNG).decode(),
        },
    }
    assert text == {"type": "text", "text": runtime.NO_TOOLS_PREFIX + "fixture"}


def test_grok_attaches_a_temporary_png_outside_the_empty_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grok, "OWNER", tmp_path)
    paths = []

    def run(
        args: list[str], *, input: bytes, cwd: Path, **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        path = Path(args[args.index("--image") + 1])
        paths.append(path)
        assert path.read_bytes() == PNG and not list(cwd.iterdir())
        assert args[args.index("--mode") + 1] == "ask"
        assert input == (grok.PREFIX + "fixture").encode()
        init = {"type": "system", "model": grok.MODEL_LABEL}
        result = {"type": "result", "subtype": "success", "result": "{}"}
        return subprocess.CompletedProcess(
            args, 0, (json.dumps(init) + "\n" + json.dumps(result)).encode(), b""
        )

    monkeypatch.setattr(grok.subprocess, "run", run)
    assert runtime.no_tools("grok", tasks.ImagePrompt("fixture", PNG), tmp_path) == "{}"
    assert len(paths) == 1 and not paths[0].exists()


def test_saved_reading_is_bound_to_the_exact_image(tmp_path: Path) -> None:
    book = ReplyBook(tmp_path / "replies.jsonl", "pin")
    book.put("claude", tasks.ImagePrompt("same", PNG), "{}")
    assert book.get("claude", tasks.ImagePrompt("same", PNG)) == "{}"
    assert book.get("claude", tasks.ImagePrompt("same", PNG + b"different")) is None
