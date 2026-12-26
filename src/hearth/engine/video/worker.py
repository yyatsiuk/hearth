"""The video reader's child process: yt-dlp reads one video's metadata and one caption track.

It imports the standard library, the transcript parser and yt-dlp only, so that it starts
quickly. It replies in plain JSON; `reader` checks the reply and builds the document.

A JavaScript runtime and YouTube's HLS and DASH manifests serve the media addresses, which
are never downloaded, so the first attempt goes without them. Captions can also be listed in
those manifests alone, and an error must read as it does with them: either case is asked once
more with the full settings.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sys
import time
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from hearth.engine.video.transcript import Chapter, Cue, Source, VideoMeta, from_json3, from_vtt

if TYPE_CHECKING:
    from hearth.models import Status

log = logging.getLogger(__name__)

_ENGLISH = ("en", "en-US", "en-GB", "en-CA", "en-AU")
# YouTube keys a named caption track as its language, a dash and an 11-character track id.
_WITH_ID = re.compile(r"([a-z]{2,3}(?:-[A-Za-z]{2,4}|-\d{3})?)-[A-Za-z0-9_-]{11}")
# Asking again after these would only add to what the platform objects to.
_NOT_ASKED_AGAIN = ("rate_limited", "bot_check")
TIMED_OUT = 124


@dataclass(frozen=True, slots=True)
class Track:
    language: str
    source: Source
    url: str
    ext: str


def _language(key: str) -> str:
    key = key.removesuffix("-orig")
    match = _WITH_ID.fullmatch(key)
    return match[1] if match else key


Candidate = tuple[str, Source, Mapping[str, Any]]


def _with_ids(candidates: list[Candidate]) -> Iterator[Candidate]:
    """Each run of one source and table: its plain keys first, then those with a track id."""
    for source, run in groupby(candidates, key=lambda item: item[1]):
        wanted = list(run)
        yield from wanted
        for language, _, table in wanted:
            for key in table:
                match = _WITH_ID.fullmatch(key)
                if match and match[1] == language:
                    yield key, source, table


def choose_track(info: Mapping[str, Any]) -> Track | None:
    """Captions in faithful order: creator English, creator original, then automatic ones."""
    manual: Mapping[str, Any] = info.get("subtitles") or {}
    auto: Mapping[str, Any] = info.get("automatic_captions") or {}
    original = info.get("language") or ""
    candidates: list[tuple[str, Source, Mapping[str, Any]]] = [
        *((lang, "manual", manual) for lang in _ENGLISH),
        *((lang, "manual", manual) for lang in (original,) if original),
        *((lang, "auto", auto) for lang in (f"{original}-orig", original) if original),
        *((lang, "auto", auto) for lang in ("en-orig", *_ENGLISH)),
        *(
            (lang, "manual", manual)
            for lang in sorted(manual, key=lambda key: bool(_WITH_ID.fullmatch(key)))
            if lang != "live_chat"
        ),
        *((lang, "auto", auto) for lang in auto if lang.endswith("-orig")),
    ]
    for language, source, table in _with_ids(candidates):
        formats = {item.get("ext"): item.get("url") for item in table.get(language) or ()}
        for ext in ("json3", "vtt"):
            if formats.get(ext):
                return Track(_language(language), source, formats[ext], ext)
    return None


def meta_from(info: Mapping[str, Any], url: str) -> VideoMeta:
    uploaded = info.get("upload_date") or ""
    chapters = tuple(
        Chapter(float(item.get("start_time") or 0), str(item.get("title") or "").strip())
        for item in info.get("chapters") or ()
        if item.get("title")
    )
    return VideoMeta(
        url=info.get("webpage_url") or url,
        title=info.get("title") or url,
        channel=info.get("channel") or info.get("uploader"),
        uploaded=f"{uploaded[:4]}-{uploaded[4:6]}-{uploaded[6:]}" if len(uploaded) == 8 else None,
        duration=float(info["duration"]) if info.get("duration") else None,
        description=info.get("description") or "",
        chapters=chapters,
        platform=info.get("extractor_key") or "",
        video_id=info.get("id"),
    )


def parse_captions(body: str, ext: str) -> tuple[Cue, ...]:
    return from_json3(json.loads(body)) if ext == "json3" else from_vtt(body)


FAILURES: tuple[tuple[re.Pattern[str], Status, str, str], ...] = (
    (
        re.compile(r"not a bot|captcha", re.I),
        "blocked",
        "bot_check",
        "The platform asked this network to sign in; retry later or open the video yourself.",
    ),
    (
        re.compile(r"429|too many requests", re.I),
        "blocked",
        "rate_limited",
        "The platform is rate limiting this network; retry later.",
    ),
    (
        re.compile(r"private|members|logged-in|log in|sign in|login|age", re.I),
        "login_wall",
        "login_required",
        "This video needs an account; open it in your own browser.",
    ),
    (
        re.compile(r"not available in your country|geo", re.I),
        "blocked",
        "geo_restricted",
        "The video is not available from this network's location.",
    ),
    (
        re.compile(r"unavailable|removed|does not exist|not found|404", re.I),
        "not_found",
        "not_found",
        "Check the video URL.",
    ),
)


def classify_failure(message: str) -> tuple[Status, str, str]:
    for pattern, status, kind, suggestion in FAILURES:
        if pattern.search(message):
            return status, kind, suggestion
    return "error", "video_error", "Retry later or open the video yourself."


class _Log:
    """Count console lines by level and keep only our classification of an error."""

    def debug(self, message: str) -> None:
        log.debug("yt-dlp debug output (%d lines)", len(message.splitlines()))

    def info(self, message: str) -> None:
        log.debug("yt-dlp info output (%d lines)", len(message.splitlines()))

    def warning(self, message: str) -> None:
        log.info("yt-dlp warning output (%d lines)", len(message.splitlines()))

    def error(self, message: str) -> None:
        _, kind, _ = classify_failure(message)
        log.info("yt-dlp error output (%d lines, %s)", len(message.splitlines()), kind)


def _params(timeout: float) -> dict[str, Any]:
    params = _base_params(timeout)
    # A JavaScript runtime keeps YouTube extraction complete; captions work without one.
    for runtime in ("deno", "node", "bun"):
        if path := shutil.which(runtime):
            params["js_runtimes"] = {runtime: {"path": path}}
            break
    return params


def _light_params(timeout: float) -> dict[str, Any]:
    return {
        **_base_params(timeout),
        "js_runtimes": {},  # left out, yt-dlp would use a deno it finds
        "extractor_args": {"youtube": {"skip": ["hls", "dash"]}},
    }


def _base_params(timeout: float) -> dict[str, Any]:
    return {
        "quiet": True,
        "no_warnings": True,
        "color": "never",  # its errors go into a reply, not to a terminal
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": max(1.0, timeout),
        "extractor_retries": 1,
        "logger": _Log(),
    }


def _read_captions(ydl: Any, track: Track, cap: int) -> str:
    remaining = cap

    def read_part(url: str) -> str:
        nonlocal remaining
        with ydl.urlopen(url) as response:
            raw: bytes = response.read(remaining + 1)
        remaining -= len(raw)
        if remaining < 0:
            raise ValueError(f"Captions exceed the {cap} byte size limit")
        return raw.decode("utf-8", "replace")

    body = read_part(track.url)
    if not body.startswith("#EXTM3U"):
        return body
    # Some platforms (TED) serve WebVTT as an HLS playlist of segments.
    parts = []
    for line in body.splitlines():
        if line and not line.startswith("#"):
            parts.append(read_part(urljoin(track.url, line)))
    return "\n\n".join(parts)


Reading = tuple[VideoMeta, tuple[Cue, ...], Track | None]


def _attempt(params: dict[str, Any], url: str, cap: int) -> tuple[Reading, bool]:
    """One read, and whether the video is YouTube's (the only one with manifests skipped)."""
    import yt_dlp  # noqa: PLC0415 - a large import only video reads need

    with yt_dlp.YoutubeDL(params) as ydl:
        info = ydl.extract_info(url, download=False)
        track = choose_track(info)
        cues = parse_captions(_read_captions(ydl, track, cap), track.ext) if track else ()
    return (meta_from(info, url), cues, track), info.get("extractor_key") == "Youtube"


def extract(url: str, timeout: float, cap: int) -> Reading:
    deadline = time.monotonic() + timeout
    reading: Reading | None = None
    try:
        reading, youtube = _attempt(_light_params(timeout), url, cap)
        if reading[2] or not youtube:
            return reading
        left = deadline - time.monotonic()
    except Exception as exc:
        left = deadline - time.monotonic()
        if left <= 0 or classify_failure(str(exc))[1] in _NOT_ASKED_AGAIN:
            raise
    if reading is not None and left <= 0:
        return reading
    try:
        return _attempt(_params(left), url, cap)[0]
    except Exception:
        if reading is None:
            raise
        return reading  # Its title and description stand, without captions.


def main() -> None:
    # Bytes, not text: through a pipe Windows would use the ANSI code page both ways.
    url, timeout, cap = json.loads(sys.stdin.buffer.read())
    reply: dict[str, Any]
    try:
        meta, cues, track = extract(url, timeout, cap)
        reply = {
            "meta": asdict(meta),
            "cues": [asdict(cue) for cue in cues],
            "track": asdict(track) if track else None,
        }
    except TimeoutError:
        sys.exit(TIMED_OUT)
    except Exception as exc:  # yt-dlp's own error types all become documents
        reply = {"error": str(exc)}
    sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8", "replace"))


if __name__ == "__main__":
    main()
