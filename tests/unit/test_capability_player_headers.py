"""The caption capture forwards yt-dlp's client headers on the player request, never cookies.

Without the client identity and visitor id, YouTube's player API answered "Sign in to confirm
you're not a bot" to every logged-out request from the capture (2026-12-07). The same request
with yt-dlp's own headers, and still no cookies, returned the captions.
"""

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yt_dlp
from evals.capability import network
from evals.capability.capture import captions, player_headers
from evals.capability.network import Network, Reject, Rules
from yt_dlp.networking import Request

PLAYER = "https://www.youtube.com/youtubei/v1/player?prettyPrint=false"
CLIENT = {
    "Content-Type": "application/json",
    "Origin": "https://www.youtube.com",
    "User-Agent": "Mozilla/5.0 (invented client)",
    "X-Goog-Visitor-Id": "invented-visitor",
    "X-Youtube-Client-Name": "101",
    "X-Youtube-Client-Version": "1.0",
}


def test_client_identity_is_kept_and_credentials_are_dropped() -> None:
    sent = CLIENT | {"Cookie": "SID=1", "Authorization": "Bearer x", "X-Other": "y"}
    assert player_headers(sent) == CLIENT


def test_header_names_are_matched_without_case() -> None:
    sent = {"x-goog-visitor-id": "v", "cookie": "SID=1", "AUTHORIZATION": "x"}
    assert player_headers(sent) == {"x-goog-visitor-id": "v"}


def _curl(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        out = Path(argv[argv.index("-o") + 1])
        out.write_bytes(b"{}")
        Path(argv[argv.index("-D") + 1]).write_text("HTTP/2 200\r\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout="200", stderr="")

    monkeypatch.setattr(network.subprocess, "run", run)
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("142.250.0.1", 443))]
    )
    return calls


def test_the_player_post_carries_the_forwarded_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _curl(monkeypatch)
    net = Network(tmp_path, Rules.read(frozenset()))
    net.post_player(PLAYER, b"{}", player_headers(CLIENT | {"Cookie": "SID=1"}))
    argv = calls[0]
    sent = [argv[i + 1] for i, a in enumerate(argv) if a == "-H"]
    for name, value in CLIENT.items():
        assert f"{name}: {value}" in sent
    assert not any(h.lower().startswith("cookie") for h in sent)
    assert sum(h.lower().startswith("content-type") for h in sent) == 1


def test_captions_send_only_the_client_identity_on_the_player_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guards the wire-up in captions(): the yt-dlp request's own headers never reach curl."""
    calls = _curl(monkeypatch)
    monkeypatch.setattr(network.time, "sleep", lambda _s: None)
    extra = {"Cookie": "SID=1", "Authorization": "SAPISIDHASH invented", "X-Other": "y"}

    def extract_info(self: Any, url: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        # The player lookup as yt-dlp's extractor sends it, plus what a cookie jar would add.
        self.urlopen(Request(PLAYER, data=b"{}", headers=CLIENT | extra))
        return {"id": "inventedVid", "subtitles": {}, "automatic_captions": {}}

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", extract_info)
    with pytest.raises(Reject, match="no English captions"):
        captions(Network(tmp_path, Rules.read(frozenset())), "https://youtu.be/inventedVid")
    (post,) = [argv for argv in calls if "--data-binary" in argv]
    sent = {
        name.casefold(): value.strip()
        for i, a in enumerate(post)
        if a == "-H"
        for name, _, value in [post[i + 1].partition(":")]
    }
    assert sent == {name.casefold(): value for name, value in CLIENT.items()}
