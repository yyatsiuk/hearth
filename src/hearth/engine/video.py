"""Video pages: metadata, chapters and a timestamped transcript through yt-dlp.

Platforms withhold captions from automated browsers (YouTube returns empty caption bodies
to Chrome under DevTools control, even with the player's own token), so this tier asks the
platform the way yt-dlp does. Only captions and metadata are read; no media is downloaded.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

from hearth.egress.errors import EgressUnavailable
from hearth.engine.documents import stats
from hearth.engine.request_feedback import RequestFeedback
from hearth.engine.transcript import Chapter, Cue, Source, VideoMeta, from_json3, from_vtt, render
from hearth.models import BlockInfo, Document, Status
from hearth.ports import Gatekeeper
from hearth.request_budget import current_budget, network_slot, request_deadline

log = logging.getLogger(__name__)

# Video-first pages only: articles that embed a video keep their article text.
_PLATFORMS: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = (
    (
        frozenset({"youtube.com", "www.youtube.com", "m.youtube.com"}),
        re.compile(r"^/(watch$|shorts/[\w-]+|live/[\w-]+|embed/[\w-]+)"),
    ),
    (frozenset({"youtu.be"}), re.compile(r"^/[\w-]{6,}")),
    (frozenset({"vimeo.com", "www.vimeo.com"}), re.compile(r"^/(\d+|channels/[^/]+/\d+)")),
    (frozenset({"player.vimeo.com"}), re.compile(r"^/video/\d+")),
    (frozenset({"ted.com", "www.ted.com"}), re.compile(r"^/talks/[\w-]+")),
    (frozenset({"loom.com", "www.loom.com"}), re.compile(r"^/(share|embed)/\w+")),
    (frozenset({"dailymotion.com", "www.dailymotion.com"}), re.compile(r"^/video/\w+")),
    (frozenset({"twitch.tv", "www.twitch.tv"}), re.compile(r"^/videos/\d+")),
)
_ENGLISH = ("en", "en-US", "en-GB", "en-CA", "en-AU")


def handles(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    for hosts, path in _PLATFORMS:
        if host in hosts and path.match(parts.path):
            return parts.path != "/watch" or bool(parse_qs(parts.query).get("v"))
    return False


@dataclass(frozen=True, slots=True)
class Track:
    language: str
    source: Source
    url: str
    ext: str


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
        *((lang, "manual", manual) for lang in manual if lang != "live_chat"),
        *((lang, "auto", auto) for lang in auto if lang.endswith("-orig")),
    ]
    for language, source, table in candidates:
        formats = {item.get("ext"): item.get("url") for item in table.get(language) or ()}
        for ext in ("json3", "vtt"):
            if formats.get(ext):
                return Track(language.removesuffix("-orig"), source, formats[ext], ext)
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


class _Log:
    """Route yt-dlp's console output to hearth's log instead of the caller's terminal."""

    def debug(self, message: str) -> None:
        log.debug("yt-dlp: %s", message)

    def info(self, message: str) -> None:
        log.debug("yt-dlp: %s", message)

    def warning(self, message: str) -> None:
        log.info("yt-dlp: %s", message)

    def error(self, message: str) -> None:
        log.info("yt-dlp: %s", message)


def _params(timeout: float) -> dict[str, Any]:
    params: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": max(1.0, timeout),
        "extractor_retries": 1,
        "logger": _Log(),
    }
    # A JavaScript runtime keeps YouTube extraction complete; captions work without one.
    for runtime in ("deno", "node", "bun"):
        if path := shutil.which(runtime):
            params["js_runtimes"] = {runtime: {"path": path}}
            break
    return params


def _read_captions(ydl: Any, track: Track) -> str:
    with ydl.urlopen(track.url) as response:
        body = response.read().decode("utf-8", "replace")
    if not body.startswith("#EXTM3U"):
        return str(body)
    # Some platforms (TED) serve WebVTT as an HLS playlist of segments.
    parts = []
    for line in body.splitlines():
        if line and not line.startswith("#"):
            with ydl.urlopen(urljoin(track.url, line)) as segment:
                parts.append(segment.read().decode("utf-8", "replace"))
    return "\n\n".join(parts)


def extract(url: str, timeout: float) -> tuple[VideoMeta, tuple[Cue, ...], Track | None]:
    import yt_dlp  # noqa: PLC0415 - a large import only video reads need

    with yt_dlp.YoutubeDL(_params(timeout)) as ydl:
        info = ydl.extract_info(url, download=False)
        track = choose_track(info)
        cues = parse_captions(_read_captions(ydl, track), track.ext) if track else ()
    return meta_from(info, url), cues, track


_FAILURES: tuple[tuple[re.Pattern[str], Status, str, str], ...] = (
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


def failure(url: str, message: str) -> Document:
    text = message.removeprefix("ERROR: ").strip()
    status: Status = "error"
    kind, suggestion = "video_error", "Retry later or open the video yourself."
    for pattern, matched_status, matched_kind, matched_suggestion in _FAILURES:
        if pattern.search(text):
            status, kind, suggestion = matched_status, matched_kind, matched_suggestion
            break
    return Document(
        url=url,
        final_url=url,
        status=status,
        content_type="video",
        tier="video",
        error=text.splitlines()[0][:300] if text else "Video read failed",
        block=BlockInfo(kind=kind, evidence=text[:300], suggestion=suggestion),
        fetched_at=datetime.now(UTC),
    )


def document(url: str, meta: VideoMeta, cues: tuple[Cue, ...], track: Track | None) -> Document:
    markdown = render(
        meta, cues, track.source if track else None, track.language if track else None
    )
    document = Document(
        url=url,
        final_url=meta.url,
        status="ok",
        http_status=200,
        title=meta.title,
        markdown=markdown,
        content_type="video",
        tier="video",
        meta={
            key: value
            for key, value in {
                "platform": meta.platform,
                "duration_s": str(int(meta.duration)) if meta.duration else "",
                "transcript": track.source if track else "none",
                "transcript_language": track.language if track else "",
            }.items()
            if value
        },
        stats=stats(markdown),
        fetched_at=datetime.now(UTC),
    )
    if cues:
        return document
    return document.model_copy(
        update={
            "diagnostics": document.diagnostics.model_copy(update={"warnings": ("no_transcript",)})
        }
    )


async def read(url: str, gate: Gatekeeper, deadline: float) -> Document:
    """One admitted, paced platform request per video; captions follow on the same host."""
    budget = current_budget.get()
    started = time.monotonic()
    async with network_slot(gate, url, budget=budget) as lease:
        admission = lease.admission
        if not admission.allowed:
            raise PermissionError(admission.reason or "Denied by policy")
        if admission.egress != "direct":
            # yt-dlp cannot use hearth's relay yet; a pinned route must not fall back to direct.
            raise EgressUnavailable(admission.egress)
        await lease.acknowledge()
        feedback = RequestFeedback(gate, url, budget)
        timeout = request_deadline(deadline) - time.monotonic()
        try:
            meta, cues, track = await asyncio.wait_for(
                asyncio.to_thread(extract, url, timeout), timeout=max(0.1, timeout)
            )
        except TimeoutError:
            feedback.record("timeout")
            return failure(url, "Video read timed out")
        except Exception as exc:  # yt-dlp's own error types all become documents
            result = failure(url, str(exc))
            limited = result.block is not None and result.block.kind == "rate_limited"
            feedback.record("rate_limited" if limited else result.status, 429 if limited else None)
            return result
        feedback.record("ok", 200, latency_s=time.monotonic() - started)
    return document(url, meta, cues, track)
