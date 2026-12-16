"""Workers speak UTF-8 bytes over their pipes: Windows would use the ANSI code page for text."""

import json
import os
import subprocess
import sys
from pathlib import Path

from hearth.models import Document

# Windows encodes a pipe as cp1252 or cp1251; ASCII makes a text write of "é" fail alike.
_ANSI = {"PYTHONIOENCODING": "ascii"}


def _run(module: str, *args: str, payload: object) -> bytes:
    run = subprocess.run(
        [sys.executable, "-P", "-m", module, *args],
        input=json.dumps(payload).encode(),
        capture_output=True,
        env={**os.environ, **_ANSI},
        timeout=90,
        check=False,
    )
    assert run.returncode == 0, run.stderr.decode(errors="replace")
    return run.stdout


def test_video_worker_replies_in_utf8_bytes() -> None:
    reply = _run("hearth.engine.video.reader", payload=["http://127.0.0.1:1/é", 5])
    assert Document.model_validate_json(reply).url == "http://127.0.0.1:1/é"


def test_table_worker_replies_in_utf8_bytes(tmp_path: Path) -> None:
    table = tmp_path / "input"
    table.write_text("name,city\nAnna,Львів\n", encoding="utf-8")
    reply = _run(
        "hearth.engine.table.scan", str(table), payload=["Anna", 2000, "utf-8", 10, 0, None, False]
    )
    assert "Львів" in reply.decode("utf-8")
