"""The YouTube player reply is cached like the watch page, so a resumed draw replays it.

The player API was asked live on every resume. After an authoring pause the resumed draw could
get a different caption list or duration from YouTube, then a different transcript, recipe or a
new rejection. These tests run yt-dlp 2026.11.23's own extractor against invented replies.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from evals.capability import network
from evals.capability.capture import captions
from evals.capability.network import Network, QuotaError, Rules

from tests.unit.test_capability_stop_replies import Server
from tests.unit.test_capability_video_failures import (
    PAUSES,
    VIDEO,
    VIDEO_ID,
    FakeYouTube,
    player,
)

PLAYER = "https://www.youtube.com/youtubei/v1/player?prettyPrint=false"
CHANGED_TRACK = (200, json.dumps({"events": [{"tStartMs": 0, "segs": [{"utf8": "changed"}]}]}))


def _tracks(signature: str) -> dict[str, Any]:
    url = f"https://www.youtube.com/api/timedtext?v={VIDEO_ID}&lang=en&kind=asr&sig={signature}"
    track = {"baseUrl": url, "languageCode": "en", "kind": "asr", "vssId": "a.en"}
    return {"playerCaptionsTracklistRenderer": {"captionTracks": [track]}}


@pytest.fixture
def youtube(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, Any]], FakeYouTube]:
    def serve(reply: dict[str, Any]) -> FakeYouTube:
        fake = FakeYouTube(reply)
        monkeypatch.setattr(network.subprocess, "run", fake)
        monkeypatch.setattr(network.time, "sleep", lambda _s: None)
        monkeypatch.setattr(
            network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("142.250.0.1", 443))]
        )
        return fake

    return serve


def _player_posts(fake: FakeYouTube) -> int:
    return fake.requests.count(("POST", "/youtubei/v1/player"))


def _later_reply(fake: FakeYouTube) -> None:
    """YouTube now lists another signed caption URL, whose track reads differently."""
    fake.reply = player("OK", captions=_tracks("later"), details={"lengthSeconds": "900"})
    fake.track = CHANGED_TRACK


def test_a_resumed_draw_replays_the_player_reply(
    tmp_path: Path, youtube: Callable[[dict[str, Any]], FakeYouTube]
) -> None:
    fake = youtube(player("OK", captions=_tracks("first")))
    net = Network(tmp_path, Rules((), frozenset()))
    first = captions(net, VIDEO)
    asked = _player_posts(fake)
    assert asked >= 1 and first["events"] == [(0.0, "hello")]
    _later_reply(fake)
    assert captions(net, VIDEO) == first
    assert _player_posts(fake) == asked


def test_a_recheck_asks_youtube_for_a_fresh_player_reply(
    tmp_path: Path, youtube: Callable[[dict[str, Any]], FakeYouTube]
) -> None:
    fake = youtube(player("OK", captions=_tracks("first")))
    net = Network(tmp_path, Rules((), frozenset()))
    captions(net, VIDEO)
    asked = _player_posts(fake)
    _later_reply(fake)
    assert captions(net, VIDEO, refresh=True)["events"] == [(0.0, "changed")]
    assert _player_posts(fake) == 2 * asked


@pytest.mark.parametrize("reply", PAUSES)
def test_a_player_reply_that_pauses_the_draw_is_never_cached(
    tmp_path: Path, youtube: Callable[[dict[str, Any]], FakeYouTube], reply: dict[str, Any]
) -> None:
    fake = youtube(reply)
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(QuotaError):
        captions(net, VIDEO)
    assert not (tmp_path / "player").exists() or not any((tmp_path / "player").iterdir())
    asked = _player_posts(fake)
    fake.reply = player("OK", captions=_tracks("first"))
    assert captions(net, VIDEO)["events"] == [(0.0, "hello")]
    assert _player_posts(fake) > asked


def _body(**changes: Any) -> bytes:
    """The shape of yt-dlp's player request (_video.py _extract_player_response)."""
    client = {
        "clientName": "TVHTML5",
        "clientVersion": "5.20260707",
        "hl": "en",
        "timeZone": "UTC",
        "utcOffsetMinutes": 0,
        "visitorData": changes.pop("visitorData", "CgtWaXNpdG9yT25l"),
        "configInfo": {"appInstallData": changes.pop("appInstallData", "first-session")},
    }
    client |= changes.pop("client", {})
    body: dict[str, Any] = {
        "context": {"client": client},
        "videoId": VIDEO_ID,
        "playbackContext": {
            "contentPlaybackContext": {
                "html5Preference": "HTML5_PREF_WANTS",
                "signatureTimestamp": changes.pop("signatureTimestamp", 20420),
            }
        },
        "contentCheckOk": True,
        "racyCheckOk": True,
    }
    if "poToken" in changes:
        body["serviceIntegrityDimensions"] = {"poToken": changes.pop("poToken")}
    return json.dumps(body | changes).encode()


def test_the_player_cache_key_leaves_out_session_parts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(lambda _url, n: (200, {"content-type": "application/json"}, b"%d" % n))
    monkeypatch.setattr(network.subprocess, "run", server)
    monkeypatch.setattr(network.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("142.250.0.1", 443))]
    )
    net = Network(tmp_path, Rules((), frozenset()))
    first = net.post_player(PLAYER, _body(), {"X-Goog-Visitor-Id": "CgtWaXNpdG9yT25l"})
    # Another session: new visitor id, install data, player build and integrity token.
    later = _body(
        visitorData="CgtWaXNpdG9yVHdv",
        appInstallData="second-session",
        signatureTimestamp=20431,
        poToken="invented-token",
    )
    assert net.post_player(PLAYER, later, {"X-Goog-Visitor-Id": "CgtWaXNpdG9yVHdv"}) == first
    assert len(server.urls) == 1
    # Another video or another client is a different request.
    net.post_player(PLAYER, _body(videoId="otherVideo1"))
    net.post_player(PLAYER, _body(client={"clientName": "VISIONOS", "clientVersion": "1.02"}))
    assert len(server.urls) == 3


def test_a_post_without_a_video_is_never_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server(lambda _url, _n: (200, {}, b"{}"))
    monkeypatch.setattr(network.subprocess, "run", server)
    monkeypatch.setattr(network.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("142.250.0.1", 443))]
    )
    net = Network(tmp_path, Rules((), frozenset()))
    for _ in range(2):
        net.post_player(PLAYER, b"not json")
    assert len(server.urls) == 2
