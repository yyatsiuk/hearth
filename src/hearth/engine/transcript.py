"""Caption parsing and transcript Markdown: pure functions over captions and video metadata."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

Source = Literal["manual", "auto", "speech"]

# A paragraph closes at a sentence end once it spans this long, and always at twice it.
_PARAGRAPH_S = 30.0
# Inside a paragraph, a plain [mm:ss] marks the next words at least this often, so a quote
# is never more than this far from a moment an agent can link to.
_MARK_S = 10.0
_DESCRIPTION_CHARS = 1500
_TIMING = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})\s+-->")
_TAG = re.compile(r"<[^>]*>")
_SOURCES = {
    "manual": "captions published with the video",
    "auto": "automatic captions",
    "speech": "local speech-to-text",
}


@dataclass(frozen=True, slots=True)
class Cue:
    start: float
    text: str


@dataclass(frozen=True, slots=True)
class Chapter:
    start: float
    title: str


@dataclass(frozen=True, slots=True)
class VideoMeta:
    url: str
    title: str
    channel: str | None = None
    uploaded: str | None = None  # YYYY-MM-DD
    duration: float | None = None
    description: str = ""
    chapters: tuple[Chapter, ...] = ()
    platform: str = ""
    video_id: str | None = None


def _clean(text: str) -> str:
    return " ".join(html.unescape(_TAG.sub("", text)).split())


def from_json3(data: Mapping[str, Any]) -> tuple[Cue, ...]:
    """YouTube's timed-text JSON: one event per caption line, words in its segments."""
    cues: list[Cue] = []
    for event in data.get("events", ()):
        text = _clean("".join(segment.get("utf8", "") for segment in event.get("segs") or ()))
        if text:
            cues.append(Cue(event.get("tStartMs", 0) / 1000, text))
    return _without_repeats(cues)


def from_vtt(text: str) -> tuple[Cue, ...]:
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = block.strip().split("\n")
        for index, line in enumerate(lines):
            if match := _TIMING.match(line.strip()):
                hours, minutes, seconds, millis = (int(part or 0) for part in match.groups())
                start = hours * 3600 + minutes * 60 + seconds + millis / 1000
                body = [_clean(value) for value in lines[index + 1 :]]
                cues.extend(Cue(start, value) for value in body if value)
                break
    return _without_repeats(cues)


def _without_repeats(cues: Iterable[Cue]) -> tuple[Cue, ...]:
    # Rolling captions repeat the previous line above each new one.
    kept: list[Cue] = []
    for cue in cues:
        if kept and cue.text == kept[-1].text:
            continue
        kept.append(cue)
    return tuple(kept)


def clock(seconds: float) -> str:
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _link(meta: VideoMeta, seconds: str) -> str | None:
    if meta.platform == "Youtube" and meta.video_id:
        return f"https://www.youtube.com/watch?v={meta.video_id}&t={seconds}s"
    if meta.platform == "Vimeo":
        return f"{meta.url.split('#')[0]}#t={seconds}s"
    return None


def _moment(meta: VideoMeta, seconds: float) -> str:
    link = _link(meta, str(int(seconds)))
    return f"[{clock(seconds)}]({link})" if link else f"[{clock(seconds)}]"


def _sections(
    cues: Sequence[Cue], chapters: Sequence[Chapter]
) -> list[tuple[str | None, list[tuple[float, str]]]]:
    if not chapters:
        return [(None, _paragraphs(cues))]
    sections: list[tuple[str | None, list[tuple[float, str]]]] = []
    index = 0
    for position, chapter in enumerate(chapters):
        # Cues before the first chapter belong to it; each chapter ends where the next begins.
        end = chapters[position + 1].start if position + 1 < len(chapters) else float("inf")
        taken = []
        while index < len(cues) and cues[index].start < end:
            taken.append(cues[index])
            index += 1
        sections.append((chapter.title, _paragraphs(taken)))
    return sections


def _paragraphs(cues: Sequence[Cue]) -> list[tuple[float, str]]:
    paragraphs: list[tuple[float, str]] = []
    start: float | None = None
    marked = 0.0
    words: list[str] = []
    for cue in cues:
        if start is None:
            start = marked = cue.start
        elif cue.start - marked >= _MARK_S:
            words.append(f"[{clock(cue.start)}]")
            marked = cue.start
        words.append(cue.text)
        span = cue.start - start
        if (span >= _PARAGRAPH_S and cue.text.endswith((".", "?", "!"))) or (
            span >= 2 * _PARAGRAPH_S
        ):
            paragraphs.append((start, " ".join(words)))
            start, words = None, []
    if words and start is not None:
        paragraphs.append((start, " ".join(words)))
    return paragraphs


def render(
    meta: VideoMeta,
    cues: Sequence[Cue],
    source: Source | None,
    language: str | None,
) -> str:
    facts = [
        value
        for value in (
            meta.channel,
            meta.uploaded,
            clock(meta.duration) if meta.duration else None,
            f"Transcript: {_SOURCES[source]} ({language})" if source and language else None,
        )
        if value
    ]
    lines = [f"# {meta.title}", "", " · ".join(facts), "", meta.url]
    description = meta.description.strip()
    if description:
        if len(description) > _DESCRIPTION_CHARS:
            description = description[:_DESCRIPTION_CHARS].rstrip() + " …"
        lines += ["", "## Description", "", description]
    if meta.chapters:
        lines += ["", "## Chapters", ""]
        lines += [f"- {_moment(meta, chapter.start)} {chapter.title}" for chapter in meta.chapters]
    lines += ["", "## Transcript", ""]
    if not cues:
        lines.append("No captions or speech transcript are available for this video.")
        return "\n".join(lines) + "\n"
    link = _link(meta, "<seconds>")
    lines += [
        "Each [mm:ss] marks when the words after it are spoken"
        + (f"; link one as {link}." if link else "."),
        "",
    ]
    for title, paragraphs in _sections(cues, meta.chapters):
        if title:
            lines += [f"### {title}", ""]
        for start, text in paragraphs:
            lines += [f"{_moment(meta, start)} {text}", ""]
    return "\n".join(lines).rstrip() + "\n"
