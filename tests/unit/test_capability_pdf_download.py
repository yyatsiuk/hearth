"""A B2 PDF that does not download is a rejected candidate, not a stopped draw.

PDF replies other than 200 are never cached, so a refused PDF raised PoolError again on every
resume and the draw could not move past it. PROTOCOL B2 asks for PDFs as drawn, so a PDF that
cannot be downloaded fails the row's qualification, as a B3 data file does.
"""

import subprocess
from pathlib import Path
from typing import Any

import pytest
from evals.capability import network
from evals.capability.network import Network, PoolError, Reject, Rules

URL = "https://reports.example/purl/1.pdf"


def _serve(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        Path(argv[argv.index("-o") + 1]).write_bytes(b"%PDF-1.7\n")
        Path(argv[argv.index("-D") + 1]).write_text(f"HTTP/2 {status}\r\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout=str(status), stderr="")

    monkeypatch.setattr(network.subprocess, "run", run)
    monkeypatch.setattr(network.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.215.14", 443))]
    )


@pytest.mark.parametrize("status", [202, 401, 403])
def test_a_refused_pdf_is_rejected_with_its_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    _serve(monkeypatch, status)
    net = Network(tmp_path, Rules.read(frozenset()))
    with pytest.raises(Reject, match="PDF not downloadable") as caught:
        net.pdf(URL, fresh=False)
    assert caught.value.plain_status == status


def test_a_missing_pdf_is_gone_and_a_downloaded_one_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, 404)
    with pytest.raises(Reject, match="gone"):
        Network(tmp_path, Rules.read(frozenset())).pdf(URL, fresh=False)
    _serve(monkeypatch, 200)
    assert Network(tmp_path, Rules.read(frozenset())).pdf(URL, fresh=False).read_bytes() == (
        b"%PDF-1.7\n"
    )


def test_a_server_error_still_pauses_the_draw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, 503)
    with pytest.raises(PoolError, match="retry with the same seed"):
        Network(tmp_path, Rules.read(frozenset())).pdf(URL, fresh=False)
