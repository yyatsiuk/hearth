"""The video worker: a light first attempt, the full settings only when that one falls short."""

import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from hearth.engine.video import worker

_URL = "https://www.youtube.com/watch?v=inventedVid"
_TRACKS = {"en": [{"ext": "vtt", "url": "https://captions.test/en"}]}
_INFO: dict[str, Any] = {"title": "Talk", "extractor_key": "Youtube", "subtitles": _TRACKS}
_BARE = {**_INFO, "subtitles": {}}
_VTT = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello.\n"


class _Body:
    def __enter__(self) -> "_Body":
        return self

    def __exit__(self, *_: object) -> None: ...

    def read(self, _size: int) -> bytes:
        return _VTT


def _downloader(monkeypatch: pytest.MonkeyPatch, *outcomes: Any) -> list[dict[str, Any]]:
    asked: list[dict[str, Any]] = []

    @contextmanager
    def youtube_dl(params: dict[str, Any]) -> Any:
        asked.append(params)
        outcome = outcomes[len(asked) - 1]

        def extract_info(_url: str, download: bool) -> Any:
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        yield SimpleNamespace(extract_info=extract_info, urlopen=lambda _url: _Body())

    monkeypatch.setitem(sys.modules, "yt_dlp", SimpleNamespace(YoutubeDL=youtube_dl))
    monkeypatch.setattr("shutil.which", lambda name: f"/bin/{name}")
    return asked


def test_first_attempt_has_no_javascript_runtime_and_skips_youtube_manifests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _downloader(monkeypatch, _INFO)
    _meta, cues, track = worker.extract(_URL, 20, 1000)
    assert track is not None and cues[0].text == "Hello."
    assert len(asked) == 1
    assert asked[0]["js_runtimes"] == {}
    assert asked[0]["extractor_args"] == {"youtube": {"skip": ["hls", "dash"]}}
    assert "ignore_no_formats_error" not in asked[0]


@pytest.mark.parametrize("first", [ValueError("ERROR: Video unavailable"), _BARE])
def test_an_error_or_no_track_asks_once_with_the_full_settings(
    monkeypatch: pytest.MonkeyPatch, first: Any
) -> None:
    asked = _downloader(monkeypatch, first, _INFO)
    assert worker.extract(_URL, 20, 1000)[2] is not None
    assert len(asked) == 2
    assert asked[1]["js_runtimes"] == {"deno": {"path": "/bin/deno"}}
    assert "extractor_args" not in asked[1]
    assert 1 <= asked[1]["socket_timeout"] <= 20


def test_the_second_attempts_error_is_the_one_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _downloader(monkeypatch, ValueError("first"), ValueError("ERROR: Private video"))
    with pytest.raises(ValueError, match="Private video"):
        worker.extract(_URL, 20, 1000)


def test_a_reading_without_captions_outlives_a_failed_second_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _downloader(monkeypatch, _BARE, ValueError("HTTP Error 429: Too Many Requests"))
    meta, _cues, track = worker.extract(_URL, 20, 1000)
    assert meta.title == "Talk" and track is None and len(asked) == 2


@pytest.mark.parametrize(
    "message", ["HTTP Error 429: Too Many Requests", "Sign in to confirm you're not a bot"]
)
def test_a_rate_limit_or_bot_check_is_not_asked_again(
    monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    asked = _downloader(monkeypatch, ValueError(message), _INFO)
    with pytest.raises(ValueError, match=message[:8]):
        worker.extract(_URL, 20, 1000)
    assert len(asked) == 1


def test_another_platform_without_captions_is_asked_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _downloader(monkeypatch, {**_BARE, "extractor_key": "Vimeo"})
    assert worker.extract(_URL, 20, 1000)[2] is None
    assert len(asked) == 1


@pytest.mark.parametrize("first", [ValueError("first failure"), _BARE])
def test_no_second_attempt_once_the_time_is_up(monkeypatch: pytest.MonkeyPatch, first: Any) -> None:
    asked = _downloader(monkeypatch, first, _INFO)
    clock = iter((100.0, 121.0))
    monkeypatch.setattr("time.monotonic", lambda: next(clock))
    if isinstance(first, Exception):
        with pytest.raises(ValueError, match="first failure"):
            worker.extract(_URL, 20, 1000)
    else:
        assert worker.extract(_URL, 20, 1000)[2] is None
    assert len(asked) == 1


@pytest.mark.parametrize(
    ("info", "expected"),
    [
        # The creator's track with an id beats machine captions, and reads as its language.
        (
            {"subtitles": {"en-ab3-dEfGhIj": 1}, "automatic_captions": {"en": 2}},
            ("en", "manual", 1),
        ),
        ({"subtitles": {"en-ab3-dEfGhIj": 1, "en": 2}}, ("en", "manual", 2)),
        ({"subtitles": {"en-ab3-dEfGhIj": 1, "en-GB": 2}}, ("en-GB", "manual", 2)),
        ({"subtitles": {"en-US-ab3_dEfGhIj": 1}}, ("en-US", "manual", 1)),
        ({"subtitles": {"fr-ab3-dEfGhIj": 1, "de": 2}}, ("de", "manual", 2)),
        ({"subtitles": {"es-419": 1}}, ("es-419", "manual", 1)),
        ({"language": "es", "subtitles": {"es-ab3-dEfGhIj": 1}}, ("es", "manual", 1)),
    ],
)
def test_a_caption_key_with_a_track_id_counts_as_its_language(
    info: dict[str, Any], expected: tuple[str, str, int]
) -> None:
    def formats(number: int) -> list[dict[str, str]]:
        return [{"ext": "vtt", "url": str(number)}]

    tables = {
        name: {key: formats(number) for key, number in value.items()}
        for name, value in info.items()
        if name != "language"
    }
    track = worker.choose_track({**info, **tables})
    assert track is not None
    assert (track.language, track.source, int(track.url)) == expected


def test_the_worker_imports_no_browser_client_or_configuration() -> None:
    code = (
        "import sys, hearth.engine.video.worker\n"
        "heavy = ('playwright', 'httpx', 'pydantic', 'hearth.config', 'hearth.models', 'yt_dlp')\n"
        "print([name for name in heavy if name in sys.modules])"
    )
    run = subprocess.run(
        [sys.executable, "-P", "-c", code],
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=60,
    )
    assert run.stdout.strip() == "[]"
