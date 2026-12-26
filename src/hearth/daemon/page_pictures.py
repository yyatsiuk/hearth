"""Add to a finished text reply the pictures of PDF pages a scrape asked for, or the
picture file it read."""

import asyncio
import base64
import json
from collections.abc import Sequence
from pathlib import Path

from hearth.config import paths
from hearth.config.private_files import private_file_opener
from hearth.daemon.tool_support import ToolCall
from hearth.engine.pdf import picture
from hearth.models import READ_WALL_S, Document
from hearth.reading.page_pictures import FilePicture, PagePictures
from hearth.tools.reply import Reply, ReplyImage

_DRAW_S = 10.0  # Two scanned A4 pages took well under a second; a hung file stops here.
_MARGIN_S = 1.0  # Left of the call's time to send the text, whatever drawing does.


async def with_pictures(
    call: ToolCall,
    asked: PagePictures | None,
    shown: FilePicture,
    doc: Document,
    reply: Reply,
    seconds: float | None,
) -> Reply:
    """The same text, with up to `picture.MOST` pages beside it or, for the CLI, in files."""
    if shown.body is not None and "picture" in doc.meta:
        return await _with_file(call, shown, shown.body, reply)
    raw = asked.raw if asked else None
    if asked is None or raw is None or doc.tier == "fallback":
        return reply
    mcp = call.body.source == "mcp"
    if mcp and not call.body.takes_images:
        return reply  # A session opened before pictures existed would refuse the whole reply.
    pages = (asked.pages or (asked.first_page,))[: picture.MOST]
    if not mcp and not raw.storable:
        return _with_lines(
            call, reply, ["The site forbids storing this file, so no picture of it was written."]
        )
    received: float = call.request.state.received
    left = received + (seconds or READ_WALL_S) - asyncio.get_running_loop().time() - _MARGIN_S
    drawn = await asyncio.to_thread(picture.draw, raw, pages, min(_DRAW_S, left))
    missing = [
        f"Page {page} could not be drawn as a picture."
        for page in pages
        if page not in {found.page for found in drawn}
    ]
    if not mcp:
        files = await asyncio.to_thread(_write, raw.url, drawn) if drawn else []
        lines = [f"Picture of {_size(p)}: {at}" for p, at in zip(drawn, files, strict=True)]
        return _with_lines(call, reply, lines + missing, files)
    images = tuple(ReplyImage(data=base64.b64encode(found.body).decode()) for found in drawn)
    reply = _with_lines(call, reply, [*_heading(drawn), *missing])
    return reply.model_copy(update={"images": images})


async def _with_file(call: ToolCall, shown: FilePicture, body: bytes, reply: Reply) -> Reply:
    """A picture file, beside the text or, for the CLI, written where screenshots are."""
    size = f"{shown.width}x{shown.height}"
    if call.body.source == "mcp":
        if not call.body.takes_images:
            return reply
        image = ReplyImage(data=base64.b64encode(body).decode())
        line = f"The picture is below at {size} (untrusted page content)."
        return _with_lines(call, reply, [line]).model_copy(update={"images": (image,)})
    if not shown.storable:
        return _with_lines(
            call, reply, ["The site forbids storing this file, so no picture of it was written."]
        )
    drawn = (picture.Picture(1, shown.width, shown.height, body),)
    files = await asyncio.to_thread(_write, shown.url, drawn, "picture.jpg")
    return _with_lines(call, reply, [f"Picture ({size}): {files[0]}"], files)


def _size(found: picture.Picture) -> str:
    return f"page {found.page} ({found.width}x{found.height})"


def _heading(drawn: tuple[picture.Picture, ...]) -> list[str]:
    if not drawn:
        return []
    names = " and ".join(str(found.page) for found in drawn)
    which = f"Picture of page {names}" if len(drawn) == 1 else f"Pictures of pages {names}"
    return [f"{which} of the file, below (untrusted page content)."]


def _write(url: str, drawn: tuple[picture.Picture, ...], name: str = "") -> list[Path]:
    from hearth.engine.browser.shots import prune, shot_folder, shots_root  # noqa: PLC0415 - CLI

    prune(shots_root(paths().home))
    folder = shot_folder(paths().home, url)
    files = [folder / (name or f"page-{found.page:04d}.jpg") for found in drawn]
    for found, file in zip(drawn, files, strict=True):
        with open(file, "wb", opener=private_file_opener) as out:
            out.write(found.body)
    return files


def _with_lines(
    call: ToolCall, reply: Reply, lines: list[str], files: Sequence[Path] = ()
) -> Reply:
    if not call.body.json_output:
        return reply.model_copy(update={"text": "\n".join([reply.text, "", *lines])})
    data = json.loads(reply.text)
    data["meta"]["page_pictures"] = "\n".join(map(str, files)) or "\n".join(lines)
    return reply.model_copy(update={"text": json.dumps(data, indent=2, ensure_ascii=False)})
