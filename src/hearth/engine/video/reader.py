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
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict

from hearth.egress.errors import EgressUnavailable
from hearth.engine.direct.client import TEXT_CAP
from hearth.engine.document.assemble import stats
from hearth.engine.video.transcript import Cue, VideoMeta, render
from hearth.engine.video.worker import FAILURES, TIMED_OUT, Track, classify_failure
from hearth.models import BlockInfo, Document
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import current_budget, network_slot, request_deadline
from hearth.reading.request_feedback import RequestFeedback
from hearth.system.spawn import python_executable
from hearth.worker_process import worker_output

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


def handles(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    for hosts, path in _PLATFORMS:
        if host in hosts and path.match(parts.path):
            return parts.path != "/watch" or bool(parse_qs(parts.query).get("v"))
    return False


_FAILURE_KINDS = frozenset(kind for _, _, kind, _ in FAILURES)


class _Reply(BaseModel):
    """What the child may send: a reading, or yt-dlp's error text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    meta: VideoMeta | None = None
    cues: tuple[Cue, ...] = ()
    track: Track | None = None
    error: str | None = None


def _from_reply(url: str, output: bytes) -> Document:
    try:
        reply = _Reply.model_validate_json(output)
    except ValueError:
        # The validation error quotes the reply, which is the platform's text.
        raise ValueError("Video reader sent an unreadable reply") from None
    if reply.error is not None:
        return failure(url, reply.error)
    if reply.meta is None:
        raise ValueError("Video reader sent an unreadable reply")
    return document(url, reply.meta, reply.cues, reply.track)


def failure(url: str, message: str) -> Document:
    text = message.removeprefix("ERROR: ").strip()
    status, kind, suggestion = classify_failure(text)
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


async def _extract_document(url: str, socket_timeout: float) -> Document:
    status, output = await worker_output(
        python_executable(),
        "-P",
        "-m",
        "hearth.engine.video.worker",
        payload=json.dumps([url, socket_timeout, TEXT_CAP]).encode(),
        own_group=True,
    )
    if status:
        log.info("yt-dlp worker exited with status %d", status)
        if status == TIMED_OUT:
            raise TimeoutError
        raise ValueError(f"Video reader exited with status {status}")
    result = _from_reply(url, output)
    if not result.ok:
        # Only our fixed classifications may cross from the worker into the daemon log.
        kind = result.block.kind if result.block else ""
        log.info("yt-dlp read failed: %s", kind if kind in _FAILURE_KINDS else "video_error")
    return result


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
            result = await asyncio.wait_for(
                _extract_document(url, timeout), timeout=max(0.1, timeout)
            )
        except TimeoutError:
            feedback.record("timeout")
            return failure(url, "Video read timed out")
        except Exception as exc:
            result = failure(url, str(exc))
        if result.ok:
            feedback.record("ok", 200, latency_s=time.monotonic() - started)
        else:
            limited = result.block is not None and result.block.kind == "rate_limited"
            feedback.record("rate_limited" if limited else result.status, 429 if limited else None)
        return result
