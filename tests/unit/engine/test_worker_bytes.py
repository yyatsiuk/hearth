"""Workers speak UTF-8 bytes over their pipes: Windows would use the ANSI code page for text."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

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


def test_video_worker_replies_in_utf8_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A stand-in yt-dlp: the address read from stdin comes back beside a title beyond ASCII.
    (tmp_path / "yt_dlp.py").write_text(
        "from contextlib import contextmanager\n"
        "from types import SimpleNamespace\n\n"
        "@contextmanager\n"
        "def YoutubeDL(params):\n"
        "    yield SimpleNamespace(\n"
        "        extract_info=lambda url, download: {'title': 'Львів', 'webpage_url': url}\n"
        "    )\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
    reply = _run("hearth.engine.video.worker", payload=["http://127.0.0.1:1/é", 5, 1000])
    meta = json.loads(reply.decode("utf-8"))["meta"]
    assert (meta["url"], meta["title"]) == ("http://127.0.0.1:1/é", "Львів")


def test_table_worker_replies_in_utf8_bytes(tmp_path: Path) -> None:
    table = tmp_path / "input"
    table.write_text("name,city\nAnna,Львів\n", encoding="utf-8")
    reply = _run(
        "hearth.engine.table.scan", str(table), payload=["Anna", 2000, "utf-8", 10, 0, None, False]
    )
    assert "Львів" in reply.decode("utf-8")
