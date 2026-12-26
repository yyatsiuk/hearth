"""A picture file is shown to the agent, with the text recognised in it."""

import asyncio
import base64
import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult, ImageContent, TextContent
from PIL import Image, ImageDraw
from typer.testing import CliRunner

from hearth.cli import app
from hearth.config import paths
from hearth.engine.direct.client import looks_direct
from hearth.engine.direct.resources import from_raw
from hearth.engine.pdf import ocr, picture
from hearth.engine.pdf.source import sample_raster
from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.raw_resource import RawResource
from hearth.tools.requests import ScrapeRequest
from tests.support.reply_service import installed_replies

URL = "https://example.com/items/7"


def encoded(image: Image.Image, kind: str, **options: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, kind, **options)
    return out.getvalue()


def plain(kind: str = "PNG", size: tuple[int, int] = (300, 200), **options: Any) -> bytes:
    image = Image.new("RGB", size, "white")
    ImageDraw.Draw(image).ellipse((40, 40, 160, 160), fill=(200, 30, 30))
    return encoded(image, kind, **options)


def lettered() -> bytes:
    raster = sample_raster("The orchard gave forty crates of pears", 200)
    image = Image.frombytes(
        "L", (raster.width, raster.height), raster.pixels, "raw", "L", raster.stride
    )
    return encoded(image, "PNG")


def resource(body: bytes, mime: str = "application/octet-stream", **headers: str) -> RawResource:
    return RawResource(URL, URL, 200, {"content-type": mime, **headers}, body, datetime.now(UTC))


def read(body: bytes, mime: str = "application/octet-stream") -> Document:
    document = from_raw(resource(body, mime))
    assert document is not None
    return document


@pytest.mark.parametrize(
    ("kind", "name"),
    [("PNG", "PNG"), ("JPEG", "JPEG"), ("WEBP", "WEBP"), ("GIF", "GIF"), ("TIFF", "TIFF")],
)
def test_each_kind_is_recognised_by_its_bytes(kind: str, name: str) -> None:
    for mime in ("application/octet-stream", "text/html"):
        document = read(plain(kind), mime)
        assert document.ok and document.meta["picture"] == name
        assert f"{name} picture, 300x200 pixels" in document.markdown


@pytest.mark.skipif(ocr.unavailable() is not None, reason="needs OCR")
def test_the_text_in_it_is_recognised_and_marked_so() -> None:
    document = read(lettered(), "image/png")
    assert "forty crates" in document.markdown
    assert "recognised" in document.markdown


def test_a_picture_without_text_says_so_and_is_read() -> None:
    document = read(plain(), "image/png")
    assert document.ok and document.saved_path is None
    expected = "No text was recognised" if ocr.unavailable() is None else "not available"
    assert expected in document.markdown
    assert "scrape" in document.markdown  # No picture travels with this read: how to see it.


def test_without_ocr_the_picture_alone_is_still_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from hearth.engine.pdf import image_file  # noqa: PLC0415

    monkeypatch.setattr(image_file, "_without_ocr", lambda: "it needs macOS")
    document = read(plain(), "image/png")
    assert document.ok and "not available on this machine: it needs macOS" in document.markdown


def test_an_animation_shows_its_first_frame() -> None:
    frames = [Image.new("RGB", (60, 40), colour) for colour in ("red", "blue")]
    body = encoded(frames[0], "GIF", save_all=True, append_images=frames[1:])
    assert "animated, first frame only" in read(body, "image/gif").markdown


def test_too_many_pixels_are_refused() -> None:
    body = encoded(Image.new("1", (9000, 8000)), "PNG")
    document = read(body, "image/png")
    assert document.status == "unsupported" and document.block is not None
    assert document.block.kind == "unreadable_picture" and "9000x8000" in document.block.evidence


def test_a_damaged_picture_is_refused_and_saved() -> None:
    document = read(plain()[:60], "image/png")
    assert document.block is not None and document.block.kind == "unreadable_picture"
    assert document.saved_path and Path(document.saved_path).read_bytes() == plain()[:60]


def test_a_picture_address_is_read_by_plain_http() -> None:
    assert looks_direct("https://example.com/plots/Crates.PNG?w=2")
    assert not looks_direct("https://example.com/plots/crates")


def serve(monkeypatch: pytest.MonkeyPatch, body: bytes, **headers: str) -> None:
    raw = resource(body, "image/png", **headers)

    async def scrape(request: ScrapeRequest) -> Document:
        document = await asyncio.to_thread(from_raw, raw)
        assert document is not None
        return document

    installed_replies(monkeypatch, scrape=scrape)


async def call() -> tuple[str, list[ImageContent]]:
    result = await mcp_server.server.call_tool("scrape", {"url": URL})
    assert isinstance(result, CallToolResult)
    text = [part for part in result.content if isinstance(part, TextContent)]
    return text[0].text, [part for part in result.content if isinstance(part, ImageContent)]


async def test_the_tool_shows_the_picture_beside_the_text_unasked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, plain(size=(4000, 3000)))
    text, images = await call()
    assert "PNG picture, 4000x3000 pixels" in text and "scrape" not in text
    assert len(images) == 1 and images[0].mime_type == "image/jpeg"
    shown = Image.open(io.BytesIO(base64.b64decode(images[0].data)))
    assert max(shown.size) == picture.LONG_SIDE


def _cli(*options: str) -> str:
    result = CliRunner().invoke(app, ["scrape", URL, *options])
    assert result.exit_code == 0, result.output
    return result.output


async def test_the_command_writes_the_picture_to_a_file(monkeypatch: pytest.MonkeyPatch) -> None:
    serve(monkeypatch, plain())
    text = await asyncio.to_thread(_cli)
    named = re.search(r"^Picture \(300x200\): (.+\.jpg)$", text, re.M)
    assert named and Path(named[1]).is_relative_to(paths().home / "shots")
    assert Image.open(named[1]).size == (300, 200)
    data = json.loads(await asyncio.to_thread(_cli, "--json"))
    assert Image.open(data["meta"]["page_pictures"]).size == (300, 200)


async def test_a_picture_the_site_forbids_storing_is_shown_but_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    serve(monkeypatch, plain(), **{"cache-control": "no-store"})
    _, images = await call()
    assert len(images) == 1
    text = await asyncio.to_thread(_cli)
    assert "forbids storing" in text and ".jpg" not in text
    assert [p for p in paths().home.rglob("*") if p.suffix in {".jpg", ".bin"}] == []
