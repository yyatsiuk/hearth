import asyncio
import io
import logging
import os
import re
import runpy
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import psutil
import pytest

from hearth.engine.video import reader as video
from hearth.engine.video.reader import choose_track, failure, handles
from hearth.engine.video.transcript import Chapter, Cue, VideoMeta, from_json3, from_vtt, render
from hearth.worker_process import worker_output
from tests.support.engine_defaults import SchemeGate


def test_downloader_console_keeps_levels_and_counts(caplog: pytest.LogCaptureFixture) -> None:
    console = video._Log()
    with caplog.at_level(logging.DEBUG, logger=video.__name__):
        for emit in (console.debug, console.info, console.warning, console.error):
            emit("private title\nprivate filename")
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("DEBUG", "yt-dlp debug output (2 lines)"),
        ("DEBUG", "yt-dlp info output (2 lines)"),
        ("INFO", "yt-dlp warning output (2 lines)"),
        ("INFO", "yt-dlp error output (2 lines)"),
    ]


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


async def test_group_signals_only_an_owned_pid_when_watcher_publication_is_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, killed = asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    publish_spawn = threading.Event()
    owned = False
    signalled_while_owned: list[bool] = []
    peer: socket.socket | None = None

    def reap() -> int:
        nonlocal owned
        owned = False
        return 0

    async def communicate(_input: bytes) -> tuple[bytes, None]:
        started.set()
        await killed.wait()
        return b"", None

    # ThreadedChildWatcher already did waitpid, but its event-loop callback has not
    # set Process.returncode. An async transport with this PID has lost ownership.
    watched = Mock(returncode=None, pid=17, communicate=communicate, wait=AsyncMock())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=watched))

    def popen(*args: object, stdout: int, **kwargs: object) -> Mock:
        nonlocal peer, owned
        owned = True
        peer = socket.fromfd(stdout, socket.AF_UNIX, socket.SOCK_STREAM)
        loop.call_soon_threadsafe(started.set)
        # The caller must stay responsive to cancellation while exec is launching.
        assert publish_spawn.wait(5)
        os.fstat(stdout)  # Its file descriptor must survive until launch returns.
        return Mock(returncode=None, pid=17, wait=reap)

    def record_signal(pid: int, sig: int) -> None:
        assert (pid, sig) == (17, signal.SIGKILL)
        signalled_while_owned.append(owned)
        killed.set()

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(
        psutil, "Process", lambda pid: Mock(ppid=lambda: os.getpid() if owned else 0)
    )
    monkeypatch.setattr(os, "killpg", record_signal)
    task = asyncio.create_task(worker_output("fixture", payload=b"x", own_group=True))
    await started.wait()
    task.cancel()
    publish_spawn.set()
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
        assert signalled_while_owned == [True]
        assert not owned
    finally:
        if peer is not None:
            peer.close()


@pytest.mark.parametrize("crash", [False, True], ids=["cancel-held-stdout", "crash-separate-stdio"])
async def test_group_ends_surviving_helper_after_leader_exits(
    monkeypatch: pytest.MonkeyPatch, *, crash: bool
) -> None:
    # Let the leader exit only once the test knows which real fixture group it owns.
    helper = (
        "import os, socket, sys\n"
        "with socket.create_connection(('127.0.0.1', int(sys.argv[2]))) as s:\n"
        "    s.sendall(os.getpgrp().to_bytes(8, 'big'))\n"
        "    if s.recv(1):\n"
        "        os.write(int(sys.argv[1]), b'x')\n"
        "        s.recv(1)\n"
    )
    leader = (
        "import os, subprocess, sys\n"
        "r, w = os.pipe()\n"
        "stdio = {}\n"
        "if sys.argv[3] == '9':\n"
        "    stdio = dict.fromkeys(('stdin', 'stdout', 'stderr'), subprocess.DEVNULL)\n"
        "args = [sys.executable, '-c', sys.argv[1], str(w), sys.argv[2]]\n"
        "subprocess.Popen(args, pass_fds=(w,), **stdio)\n"
        "os.close(w)\n"
        "os.read(r, 1)\n"
        "os._exit(int(sys.argv[3]))"
    )
    verified_group: int | None = None
    killpg = os.killpg

    def kill_fixture(pid: int, sig: int) -> None:
        if verified_group == pid:
            killpg(pid, sig)

    monkeypatch.setattr(os, "killpg", kill_fixture)
    loop = asyncio.get_running_loop()
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.setblocking(False)
        task = asyncio.create_task(
            worker_output(
                sys.executable,
                "-c",
                leader,
                helper,
                str(server.getsockname()[1]),
                "9" if crash else "0",
                own_group=True,
            )
        )
        try:
            async with asyncio.timeout(10):
                peer, _ = await loop.sock_accept(server)
                with peer:
                    peer.setblocking(True)
                    with peer.makefile("rb") as message:
                        pid = int.from_bytes(await asyncio.to_thread(message.read, 8), "big")
                    probe = psutil.Process(pid)
                    assert probe.ppid() == os.getpid()
                    verified_group = pid
                    peer.setblocking(False)
                    await loop.sock_sendall(peer, b"x")
                    if crash:
                        assert await task == (9, b"")
                    else:
                        while probe.status() != psutil.STATUS_ZOMBIE:  # noqa: ASYNC110
                            await asyncio.sleep(0.01)
                        task.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await task
                    # The fixture helper's control connection only closes when it exits.
                    async with asyncio.timeout(1):
                        assert await loop.sock_recv(peer, 1) == b""
                    assert not probe.is_running()
        finally:
            verified_group = None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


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
    from hearth.policy.gate import PolicyGate  # noqa: PLC0415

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
