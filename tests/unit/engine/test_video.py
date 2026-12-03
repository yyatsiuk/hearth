import asyncio
import io
import os
import re
import runpy
import signal
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from hearth.engine import video
from hearth.engine.transcript import Chapter, Cue, VideoMeta, from_json3, from_vtt, render
from hearth.engine.video import choose_track, failure, handles
from tests.support.engine_defaults import SchemeGate


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.youtube.com/watch?v=aircAruvnKk", True),
        ("https://youtu.be/aircAruvnKk", True),
        ("https://www.youtube.com/shorts/abc123", True),
        ("https://www.ted.com/talks/sir_ken_robinson_do_schools_kill_creativity", True),
        ("https://vimeo.com/76979871", True),
        ("https://www.youtube.com/watch", False),  # no video id
        ("https://www.youtube.com/", False),
        ("https://vimeo.com/about", False),
        ("https://www.bbc.com/news/articles/with-a-video", False),  # articles keep their text
    ],
)
def test_only_video_first_pages_use_the_video_tier(url: str, expected: bool) -> None:
    assert handles(url) is expected


def _track(ext: str = "json3") -> list[dict[str, str]]:
    return [{"ext": "srv3", "url": "srv3"}, {"ext": ext, "url": f"https://captions/{ext}"}]


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        # Creator captions in English win over automatic captions in English.
        ({"subtitles": {"en": _track()}, "automatic_captions": {"en": _track()}}, ("en", "manual")),
        # A Spanish talk: the creator's Spanish beats an automatic English translation.
        (
            {
                "language": "es",
                "subtitles": {"es": _track("vtt")},
                "automatic_captions": {"en": _track()},
            },
            ("es", "manual"),
        ),
        # Without creator captions, the original-language speech recognition is used.
        (
            {"language": "de", "automatic_captions": {"de-orig": _track(), "en": _track()}},
            ("de", "auto"),
        ),
        ({"subtitles": {"live_chat": _track()}}, None),
    ],
)
def test_caption_choice_prefers_faithful_tracks(
    info: dict[str, Any], expected: tuple[str, str] | None
) -> None:
    track = choose_track(info)
    assert ((track.language, track.source) if track else None) == expected


def test_captions_parse_without_markup_or_rolling_repeats() -> None:
    vtt = """WEBVTT

00:00:01.000 --> 00:00:02.000
<c>Hello</c> &amp; welcome

00:00:02.000 --> 00:00:04.000
Hello &amp; welcome
to the talk

1:02:03.500 --> 1:02:05.000
Late line
"""
    assert from_vtt(vtt) == (
        Cue(1.0, "Hello & welcome"),
        Cue(2.0, "to the talk"),
        Cue(3723.5, "Late line"),
    )
    json3 = {"events": [{"tStartMs": 4220, "segs": [{"utf8": "This is "}, {"utf8": "a 3."}]}]}
    assert from_json3({**json3, "events": [*json3["events"], {"segs": [{"utf8": "\n"}]}]}) == (
        Cue(4.22, "This is a 3."),
    )


def test_caption_byte_limit_is_shared_by_playlist_and_segments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    playlist = b"#EXTM3U\na\nb"
    bodies = {"track": playlist, "a": b"first", "b": b"second"}
    reader = SimpleNamespace(urlopen=lambda url: io.BytesIO(bodies[url.rsplit("/", 1)[-1]]))
    track = video.Track("en", "manual", "https://example.test/track", "vtt")
    size = sum(map(len, bodies.values()))
    monkeypatch.setattr(video, "TEXT_CAP", size, raising=False)
    assert video._read_captions(reader, track) == "first\n\nsecond"
    monkeypatch.setattr(video, "TEXT_CAP", size - 1, raising=False)
    with pytest.raises(ValueError, match="size limit"):
        video._read_captions(reader, track)


async def test_video_cleanup_signals_helpers_after_the_worker_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, pipe_closed = asyncio.Event(), asyncio.Event()

    async def communicate(_input: bytes) -> tuple[bytes, None]:
        started.set()
        await pipe_closed.wait()
        return b"", None

    # The leader is reaped but one of its helpers still holds the output pipe.
    child = Mock(returncode=0, pid=17, communicate=communicate, wait=AsyncMock())
    signal_group = Mock(side_effect=lambda *_: pipe_closed.set())
    monkeypatch.setattr(os, "killpg", signal_group)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=child))
    task = asyncio.create_task(video._extract_document("https://example.test/video", 60))
    await started.wait()
    task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
        signal_group.assert_called_once_with(child.pid, signal.SIGKILL)
    finally:
        pipe_closed.set()


@pytest.mark.parametrize("finish", ["timeout", "cancel", "complete", "socket_timeout"])
async def test_unfinished_extractor_stops_before_video_read_returns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, finish: str
) -> None:
    # This extractor holds its fixture connection open until the test or the worker closes it.
    extractor = tmp_path / "yt_dlp.py"
    extractor.write_text(
        "from contextlib import contextmanager\n"
        "from socket import create_connection\n"
        "from types import SimpleNamespace\n"
        "from urllib.parse import urlsplit\n\n"
        "def extract(url, download):\n"
        "    with create_connection(('127.0.0.1', urlsplit(url).port)) as conn:\n"
        "        if conn.recv(1) == b't':\n"
        "            raise TimeoutError('socket read timed out')\n"
        "    return {'title': 'Fixture'}\n\n"
        "@contextmanager\n"
        "def YoutubeDL(params):\n"
        "    yield SimpleNamespace(extract_info=extract)\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(**runpy.run_path(str(extractor))))
    loop = asyncio.get_running_loop()
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.setblocking(False)
        url = f"http://127.0.0.1:{server.getsockname()[1]}/video"
        read = asyncio.create_task(video.read(url, SchemeGate(), loop.time() + 60))
        async with asyncio.timeout(10):
            peer, _ = await loop.sock_accept(server)
        with peer:
            peer.setblocking(False)
            if finish == "complete":
                await loop.sock_sendall(peer, b"x")
                result = await read
                assert result.ok and result.title == "Fixture"
            elif finish == "socket_timeout":
                await loop.sock_sendall(peer, b"t")
                assert (await read).error == "Video read timed out"
            elif finish == "cancel":
                read.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await read
            else:
                # Move the event loop's timer past the deadline only after extraction starts.
                now = loop.time
                monkeypatch.setattr(loop, "time", lambda: now() + 70)
                assert (await read).error == "Video read timed out"
            assert peer.recv(1) == b"", "the extractor kept the fixture connection open"


def test_transcript_follows_chapters_with_linked_moments() -> None:
    meta = VideoMeta(
        url="https://www.youtube.com/watch?v=abc",
        title="Talk",
        channel="Channel",
        uploaded="2026-01-02",
        duration=125,
        chapters=(Chapter(0, "Intro"), Chapter(60, "Main")),
        platform="Youtube",
        video_id="abc",
    )
    cues = [Cue(float(second), f"Line {second}.") for second in range(0, 120, 10)]
    markdown = render(meta, cues, "auto", "en")
    assert "Channel · 2026-01-02 · 02:05 · Transcript: automatic captions (en)" in markdown
    assert "- [01:00](https://www.youtube.com/watch?v=abc&t=60s) Main" in markdown
    intro, main = markdown.split("### Intro")[1].split("### Main")
    assert "Line 50." in intro and "Line 60." not in intro and "Line 60." in main
    # A paragraph closes at the first sentence end after 30 s.
    assert "[00:00](https://www.youtube.com/watch?v=abc&t=0s) Line 0." in intro
    assert render(meta, [], None, None).rstrip().endswith("are available for this video.")


def test_every_quote_sits_within_ten_seconds_of_a_timestamp() -> None:
    # Automatic captions have no punctuation, so paragraphs run to their length cap.
    meta = VideoMeta(
        url="https://www.youtube.com/watch?v=abc", title="Talk", platform="Youtube", video_id="abc"
    )
    cues = [Cue(second * 3.0, f"word{second}") for second in range(60)]
    markdown = render(meta, cues, "auto", "en")
    assert "link one as https://www.youtube.com/watch?v=abc&t=<seconds>s" in markdown
    transcript = markdown.split("## Transcript")[1]
    marked = 0.0
    for token in transcript.split():
        moment = re.match(r"\[(\d\d):(\d\d)\]", token)
        if moment:
            marked = int(moment[1]) * 60 + int(moment[2])
        elif re.fullmatch(r"word\d+", token):
            assert int(token[4:]) * 3.0 - marked <= 10, token


@pytest.mark.parametrize(
    ("message", "status", "kind"),
    [
        ("ERROR: [youtube] x: Sign in to confirm you're not a bot", "blocked", "bot_check"),
        ("ERROR: HTTP Error 429: Too Many Requests", "blocked", "rate_limited"),
        (
            "ERROR: [vimeo] 1: The web client only works when logged-in.",
            "login_wall",
            "login_required",
        ),
        ("ERROR: [youtube] x: Video unavailable", "not_found", "not_found"),
        ("ERROR: something new", "error", "video_error"),
    ],
)
def test_platform_failures_are_classified(message: str, status: str, kind: str) -> None:
    document = failure("https://youtu.be/abc123", message)
    assert document.status == status and document.block and document.block.kind == kind
    assert document.tier == "video" and not document.error.startswith("ERROR")  # type: ignore[union-attr]


async def test_engine_reads_video_pages_through_admission_and_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from hearth.config import PolicySettings, Settings  # noqa: PLC0415
    from hearth.engine import Engine  # noqa: PLC0415
    from hearth.policy import PolicyGate  # noqa: PLC0415

    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    calls: list[str] = []
    meta = VideoMeta(url="https://www.youtube.com/watch?v=abc", title="Talk", video_id="abc")

    async def extract(url: str, _timeout: float) -> Any:
        calls.append(url)
        return video.document(
            url, meta, (Cue(0, "Hello."),), video.Track("en", "manual", "u", "json3")
        )

    monkeypatch.setattr(video, "_extract_document", extract)
    settings = Settings(
        policy_defaults=PolicySettings(
            allow_private_hosts=True, default_min_interval_s=0, default_jitter_s=0
        )
    )
    async with Engine(settings, gate=PolicyGate(settings)) as engine:
        first = await engine.scrape("https://youtu.be/aircAruvnKk")
        second = await engine.scrape("https://youtu.be/aircAruvnKk")
    assert first.status == "ok" and first.tier == "video" and "Hello." in first.markdown
    assert second.tier == "cache" and calls == ["https://youtu.be/aircAruvnKk"]
