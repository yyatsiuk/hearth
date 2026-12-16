"""A video YouTube will not play is rejected; YouTube asking the client to stop pauses the draw.

Every yt-dlp failure used to stop the draw, and the cached watch page made a removed or private
video stop every resume forever. These tests run yt-dlp's own YouTube extractor against invented
replies through the bench's Network, so the messages are the ones yt-dlp 2026.11.23 builds from
YouTube's playability status (yt_dlp/extractor/youtube/_video.py).
"""

import json
import random
import subprocess
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from evals.capability import capture, network
from evals.capability.capture import captions
from evals.capability.capture_video import video_failure
from evals.capability.network import (
    DownloadFailed,
    Network,
    PoolError,
    QuotaError,
    Reject,
    Rules,
)
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from yt_dlp import YoutubeDL
from yt_dlp.networking import Request
from yt_dlp.networking.exceptions import TransportError
from yt_dlp.utils import DownloadError, ExtractorError

VIDEO_ID = "inventedVid"
VIDEO = f"https://www.youtube.com/watch?v={VIDEO_ID}"
TRACK = f"https://www.youtube.com/api/timedtext?v={VIDEO_ID}&lang=en&kind=asr"
CAPTIONS = {
    "playerCaptionsTracklistRenderer": {
        "captionTracks": [{"baseUrl": TRACK, "languageCode": "en", "kind": "asr", "vssId": "a.en"}],
        "translationLanguages": [],
    }
}
GOOD_TRACK = (200, json.dumps({"events": [{"tStartMs": 0, "segs": [{"utf8": "hello"}]}]}))


def player(
    status: str,
    reason: str = "",
    subreason: str = "",
    *,
    video: str = VIDEO_ID,
    screen: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    playability: dict[str, Any] = {"status": status}
    if reason:
        playability["reason"] = reason
        message = {"reason": {"simpleText": reason}}
        if subreason:
            message["subreason"] = {"simpleText": subreason}
        playability["errorScreen"] = {"playerErrorMessageRenderer": message}
    if screen is not None:
        playability["errorScreen"] = screen
    details = {"videoId": video, "title": "Invented talk", "lengthSeconds": "600"}
    return {
        "playabilityStatus": playability,
        "videoDetails": details | extra.pop("details", {}),
        **extra,
    }


class FakeYouTube:
    """Answers curl for the watch page, the player API and one caption track."""

    def __init__(self, reply: dict[str, Any], track: tuple[int, str] = GOOD_TRACK) -> None:
        self.reply = reply
        self.track = track
        self.requests: list[tuple[str, str]] = []
        self.fail_transfer = False

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        url = argv[-1]
        method = "POST" if "--data-binary" in argv else "GET"
        self.requests.append((method, urlsplit(url).path))
        if self.fail_transfer:
            return subprocess.CompletedProcess(argv, 7, stdout="", stderr="")
        status, kind, body = self._answer(method, url)
        Path(argv[argv.index("-o") + 1]).write_bytes(body.encode())
        Path(argv[argv.index("-D") + 1]).write_text(
            f"HTTP/2 {status}\r\ncontent-type: {kind}\r\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(argv, 0, stdout=str(status), stderr="")

    def _answer(self, method: str, url: str) -> tuple[int, str, str]:
        path = urlsplit(url).path
        if method == "POST":
            reply = self.reply if path == "/youtubei/v1/player" else {}
            return 200, "application/json", json.dumps(reply)
        if path == "/watch":
            script = f"var ytInitialPlayerResponse = {json.dumps(self.reply)};"
            return 200, "text/html", f"<html><script>{script}</script></html>"
        if path.startswith("/embed/"):
            config = {"INNERTUBE_CONTEXT": {"client": {"clientName": "WEB_EMBEDDED_PLAYER"}}}
            return 200, "text/html", f"<script>ytcfg.set({json.dumps(config)});</script>"
        if path == "/api/timedtext":
            return self.track[0], "application/json", self.track[1]
        return 404, "text/html", ""

    def watch_pages(self) -> int:
        return self.requests.count(("GET", "/watch"))


@pytest.fixture
def youtube(monkeypatch: pytest.MonkeyPatch) -> Any:
    def serve(reply: dict[str, Any], track: tuple[int, str] = GOOD_TRACK) -> FakeYouTube:
        fake = FakeYouTube(reply, track)
        monkeypatch.setattr(network.subprocess, "run", fake)
        monkeypatch.setattr(network.time, "sleep", lambda _s: None)
        monkeypatch.setattr(
            network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("142.250.0.1", 443))]
        )
        monkeypatch.setattr(network, "reachable", lambda _ip, _port: True)
        return fake

    return serve


def _cached(root: Path) -> list[Path]:
    return sorted((root / "http").glob("*")) if (root / "http").exists() else []


UNAVAILABLE = [
    (
        player("ERROR", "Video unavailable", "This video has been removed by the uploader"),
        "video unavailable",
    ),
    (
        player(
            "ERROR",
            "Video unavailable",
            "This video is no longer available because the YouTube account associated with "
            "this video has been terminated.",
        ),
        "video unavailable",
    ),
    (player("ERROR", "This video isn't available anymore"), "video unavailable"),
    (
        player(
            "LOGIN_REQUIRED", "Private video", "Sign in if you've been granted access to this video"
        ),
        "video private",
    ),
    (
        player(
            "LOGIN_REQUIRED",
            "Sign in to confirm your age",
            "This video may be inappropriate for some users.",
        ),
        "video age-restricted",
    ),
    (
        player(
            "UNPLAYABLE",
            "Join this channel to get access to members-only content like this video, and "
            "other exclusive perks.",
        ),
        "video members only",
    ),
    (
        player(
            "LIVE_STREAM_OFFLINE",
            "This live event will begin in 3 hours.",
            details={"isUpcoming": True, "isLiveContent": True},
        ),
        "video not started",
    ),
    (
        player("LIVE_STREAM_OFFLINE", "Premieres in 2 hours", details={"isUpcoming": True}),
        "video not started",
    ),
    (
        player(
            "UNPLAYABLE",
            "Video unavailable",
            "The uploader has not made this video available in your country",
        ),
        "video geo-restricted",
    ),
    (
        player("OK", streamingData={"licenseInfos": [{"drmFamily": "WIDEVINE"}]}),
        "video DRM-protected",
    ),
]


@pytest.mark.parametrize(("reply", "reason"), UNAVAILABLE)
def test_a_video_youtube_will_not_play_is_rejected_and_replays_from_the_cache(
    tmp_path: Path, youtube: Any, reply: dict[str, Any], reason: str
) -> None:
    fake = youtube(reply)
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(Reject) as caught:
        captions(net, VIDEO)
    assert str(caught.value) == reason
    # A permanent property may be replayed: the resume reads the cached watch page.
    with pytest.raises(Reject, match=reason):
        captions(net, VIDEO)
    assert fake.watch_pages() == 1


PAUSES = [
    player(
        "LOGIN_REQUIRED",
        "Sign in to confirm you\N{RIGHT SINGLE QUOTATION MARK}re not a bot",
        "This helps protect our community. Learn more",
    ),
    player("UNPLAYABLE", "This content isn't available, try again later."),
    player(
        "UNPLAYABLE", "This content isn\N{RIGHT SINGLE QUOTATION MARK}t available, try again later."
    ),
    player(
        "LOGIN_REQUIRED",
        "Please complete the challenge",
        screen={"playerCaptchaViewModel": {"title": "Verify"}},
    ),
    # Player replies for another video: yt-dlp reads them as a blocked address.
    player("OK", video="anotherVid0"),
]


@pytest.mark.parametrize("reply", PAUSES)
def test_youtube_asking_the_client_to_stop_pauses_and_is_never_cached(
    tmp_path: Path, youtube: Any, reply: dict[str, Any]
) -> None:
    fake = youtube(reply)
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(QuotaError, match="pause"):
        captions(net, VIDEO)
    assert _cached(tmp_path) == []
    # The resumed draw asks YouTube again instead of replaying the bot check.
    fake.reply = player("OK", captions=CAPTIONS)
    assert captions(net, VIDEO)["events"] == [(0.0, "hello")]
    assert fake.watch_pages() == 2


def test_an_unrecognized_failure_pauses_without_a_quota_signal(
    tmp_path: Path, youtube: Any
) -> None:
    youtube(player("UNPLAYABLE", "Something new happened to this video"))
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(PoolError, match="retry or inspect privately") as caught:
        captions(net, VIDEO)
    assert not isinstance(caught.value, (QuotaError, Reject))
    assert _cached(tmp_path) == []


def test_a_transfer_failure_still_pauses_the_draw(tmp_path: Path, youtube: Any) -> None:
    fake = youtube(player("OK", captions=CAPTIONS))
    fake.fail_transfer = True
    with pytest.raises(PoolError, match="HTTP transfer failed"):
        captions(Network(tmp_path, Rules((), frozenset())), VIDEO)


def test_a_network_cause_inside_yt_dlp_pauses_the_draw() -> None:
    # yt-dlp keeps the network error an ExtractorError was raised from and hands it to
    # DownloadError, whatever the wording of the message.
    try:
        raise TransportError("Connection reset by peer")
    except TransportError:
        wrapped = ExtractorError("Unable to download webpage: Video unavailable", expected=True)
    error = DownloadError("ERROR: [youtube] inventedVid: Video unavailable", wrapped.exc_info)
    failure = video_failure(error)
    assert isinstance(failure, PoolError) and not isinstance(failure, QuotaError)


@pytest.mark.parametrize("track", [(200, ""), (200, "<transcript/>"), (403, "")])
def test_a_caption_track_that_does_not_arrive_pauses_and_is_never_cached(
    tmp_path: Path, youtube: Any, track: tuple[int, str]
) -> None:
    fake = youtube(player("OK", captions=CAPTIONS), track)
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(PoolError, match="caption track"):
        captions(net, VIDEO)
    assert _cached(tmp_path) == []
    fake.track = GOOD_TRACK
    assert captions(net, VIDEO)["events"] == [(0.0, "hello")]
    assert captions(net, VIDEO)["events"] == [(0.0, "hello")]
    assert fake.requests.count(("GET", "/api/timedtext")) == 2


def test_b7_rejects_a_video_youtube_will_not_play(tmp_path: Path, youtube: Any) -> None:
    youtube(player("LOGIN_REQUIRED", "Private video", "Sign in if you've been granted access"))
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))
    with pytest.raises(Reject, match="video private"):
        source.capture("B7", 1, Candidate(VIDEO, "video"), random.Random(1))


class VisibleText(Exception):
    """Raised where Block A starts reading the page's visible text."""


def _visible_text(url: str, fresh: bool, **_kwargs: Any) -> dict[str, Any]:
    raise VisibleText(url)


@pytest.mark.parametrize("row", ["A1", "A2"])
@pytest.mark.parametrize(
    "reply", [reply for reply, _ in UNAVAILABLE], ids=[reason for _, reason in UNAVAILABLE]
)
def test_block_a_judges_a_video_youtube_will_not_play_by_its_visible_page(
    tmp_path: Path, youtube: Any, monkeypatch: pytest.MonkeyPatch, row: str, reply: dict[str, Any]
) -> None:
    # Block A keeps videos and walls (PROTOCOL.md:33), so the caption step must not reject the
    # page; wall detection, missing-page handling and manual observation decide it instead.
    youtube(reply)
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))
    monkeypatch.setattr(source, "_snap", _visible_text)
    with pytest.raises(VisibleText, match=VIDEO_ID):
        source.capture(row, 1, Candidate(VIDEO, "page"), random.Random(1))


def test_block_a_still_rejects_a_video_request_the_harness_refuses(
    tmp_path: Path, youtube: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A refused request is a harness restriction, not a property of the page.
    youtube(player("OK", captions=CAPTIONS))

    def extract_info(self: Any, *_args: Any, **_kwargs: Any) -> Any:
        return self.urlopen(Request(VIDEO, method="PUT"))

    monkeypatch.setattr(YoutubeDL, "extract_info", extract_info)
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))
    monkeypatch.setattr(source, "_snap", _visible_text)
    with pytest.raises(Reject, match="unsupported video request"):
        source.capture("A1", 1, Candidate(VIDEO, "page"), random.Random(1))


# A German video whose only English captions are YouTube's machine translation (tlang=en).
GERMAN = {
    "playerCaptionsTracklistRenderer": {
        "captionTracks": [
            {
                "baseUrl": f"https://www.youtube.com/api/timedtext?v={VIDEO_ID}&lang=de&kind=asr",
                "languageCode": "de",
                "kind": "asr",
                "vssId": "a.de",
            }
        ],
        "translationLanguages": [{"languageCode": "en", "languageName": {"simpleText": "English"}}],
    }
}


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(capture, "_sleep", slept.append, raising=False)
    return slept


def test_a_translated_caption_track_waits_a_minute_after_the_player_reply(
    tmp_path: Path, youtube: Any, waits: list[float]
) -> None:
    # YouTube answers 429 to a translated track fetched right after extraction and serves it
    # after at least 60 s (yt-dlp issue 13831). A replay reads the cache and does not wait.
    fake = youtube(player("OK", captions=GERMAN))
    net = Network(tmp_path, Rules((), frozenset()))
    assert captions(net, VIDEO)["events"] == [(0.0, "hello")]
    assert len(waits) == 1 and waits[0] >= 60
    assert captions(net, VIDEO)["events"] == [(0.0, "hello")]
    assert len(waits) == 1
    assert fake.requests.count(("GET", "/api/timedtext")) == 1


def test_an_original_english_track_does_not_wait(
    tmp_path: Path, youtube: Any, waits: list[float]
) -> None:
    youtube(player("OK", captions=CAPTIONS))
    assert captions(Network(tmp_path, Rules((), frozenset())), VIDEO)["events"] == [(0.0, "hello")]
    assert waits == []


@pytest.mark.parametrize(("tracks", "kind"), [(GERMAN, "translated"), (CAPTIONS, "original")])
def test_a_caption_track_429_says_which_kind_of_track_and_still_pauses(
    tmp_path: Path, youtube: Any, waits: list[float], tracks: dict[str, Any], kind: str
) -> None:
    youtube(player("OK", captions=tracks), (429, ""))
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(network.TooManyRequests, match=f"{kind} caption track answered HTTP 429"):
        captions(net, VIDEO)
    assert _cached(tmp_path) == []


def test_b7_counts_a_translated_caption_429_against_the_video(
    tmp_path: Path, youtube: Any, waits: list[float]
) -> None:
    # Amendment (PROTOCOL.md item 5): YouTube refuses a machine-translated track while it serves
    # original tracks, so the refusal is the video's own failed download and is bounded.
    youtube(player("OK", captions=GERMAN), (429, ""))
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))
    with pytest.raises(DownloadFailed, match="translated caption track answered HTTP 429"):
        source.capture("B7", 1, Candidate(VIDEO, "video"), random.Random(1))
    assert _cached(tmp_path) == []


def test_b7_still_pauses_uncounted_on_an_original_caption_429(
    tmp_path: Path, youtube: Any, waits: list[float]
) -> None:
    youtube(player("OK", captions=CAPTIONS), (429, ""))
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))
    with pytest.raises(network.TooManyRequests, match="original caption track") as raised:
        source.capture("B7", 1, Candidate(VIDEO, "video"), random.Random(1))
    assert not isinstance(raised.value, DownloadFailed)


def test_an_unavailable_live_stream_recording_rejects_the_video() -> None:
    # The scored draw stopped on this message on 2026-12-12; it is the video's own state.
    cause = ExtractorError("This live stream recording is not available.", expected=True)
    error = DownloadError("ERROR: [youtube] inventedVid: recording", (ExtractorError, cause, None))
    failure = video_failure(error)
    assert isinstance(failure, Reject) and str(failure) == "video unavailable"
