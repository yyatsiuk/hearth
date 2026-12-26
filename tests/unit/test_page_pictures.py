"""An agent can look at a page of a scan: the picture beside the text, only when it asks."""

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
from PIL import Image
from typer.testing import CliRunner

from hearth.cli import app
from hearth.config import paths
from hearth.engine.pdf import picture
from hearth.engine.pdf.reader import read_pdf
from hearth.mcp import server as mcp_server
from hearth.models import BlockInfo, Diagnostics, Document
from hearth.output.render import render_document
from hearth.raw_resource import RawResource
from hearth.reading.page_pictures import asked_pictures
from hearth.tools.reply import Reply, ReplyCall
from hearth.tools.requests import ScrapeRequest
from tests.support.reply_service import installed_replies
from tests.support.stamped_scan import stamped_scan

URL = "https://example.com/ledger.pdf"


def resource(body: bytes, **headers: str) -> RawResource:
    return RawResource(URL, URL, 200, headers, body, datetime.now(UTC))


def ledger(*pages: str, ocr: bool = True, first: int = 1) -> Document:
    mark = " (OCR)" if ocr else ""
    text = "\n\n".join(f"<!-- page {n}{mark} -->\n\n{t}" for n, t in enumerate(pages, first))
    return Document(
        url=URL,
        final_url=URL,
        status="ok",
        content_type="pdf",
        tier="direct",
        markdown=text,
        meta={"pdf_ocr_pages": str(len(pages))} if ocr else {},
        diagnostics=Diagnostics(warnings=("pdf_ocr",) if ocr else ()),
        fetched_at=datetime.now(UTC),
    )


PAGES = (
    "The lower orchard gave forty crates of pears.",
    "The gate by the mill was mended before the frost.",
    "The carter was paid for the season.",
)


def serve(
    monkeypatch: pytest.MonkeyPatch,
    doc: Document | None = None,
    *,
    parse: bool = False,
    **headers: str,
) -> list[ScrapeRequest]:
    """A read of the scan whose reply shows `doc`, so no OCR engine is needed; with `parse` the
    real PDF worker reads the file too."""
    raw = resource(stamped_scan(), **headers)
    asked: list[ScrapeRequest] = []

    async def scrape(request: ScrapeRequest) -> Document:
        asked.append(request)
        first = request.options.first_page
        if parse:
            await asyncio.to_thread(read_pdf, raw, first_page=first)
        elif pictures := asked_pictures.get():
            pictures.raw = raw
        return doc or ledger(*PAGES[first - 1 :], first=first)

    installed_replies(monkeypatch, scrape=scrape)
    return asked


async def call(**arguments: Any) -> tuple[str, list[ImageContent]]:
    result = await mcp_server.server.call_tool("scrape", {"url": URL, **arguments})
    assert isinstance(result, CallToolResult)
    text = [part for part in result.content if isinstance(part, TextContent)]
    images = [part for part in result.content if isinstance(part, ImageContent)]
    assert result.content[0] is text[0]  # A client that shows no images still has the text.
    return text[0].text, images


def opened(image: ImageContent) -> Image.Image:
    assert image.mime_type == "image/jpeg"
    return Image.open(io.BytesIO(base64.b64decode(image.data)))


def red(image: Image.Image) -> int:
    small = image.convert("RGB").resize((200, 283))
    return sum(r > 140 and g < 110 and b < 110 for r, g, b in small.get_flattened_data())


async def test_the_asked_page_comes_as_an_image_beside_the_text(monkeypatch) -> None:
    serve(monkeypatch, parse=True)
    text, images = await call(first_page=2, screenshots=True)
    assert "The gate by the mill" in text and "Picture of page 2" in text
    assert len(images) == 1
    shown = opened(images[0])
    assert max(shown.size) == picture.LONG_SIDE and shown.size[0] < shown.size[1]
    assert red(shown) > 100  # The stamp, in its colour, that the text does not hold.


async def test_no_picture_comes_unasked_and_the_reply_says_how_to_ask(monkeypatch) -> None:
    filler = "Nothing else was written on this sheet about the season. " * 120
    asked_for = ledger(*(f"{page}\n\n{filler}" for page in PAGES))
    serve(monkeypatch, asked_for)
    text, images = await call(query="gate by the mill mended")
    assert images == []
    line = next(line for line in text.splitlines() if "To see page 2" in line)
    asked = json.loads(line.split("scrape ", 1)[1])
    assert asked == {"url": URL, "first_page": 2, "max_chars": 8000, "screenshots": True}
    serve(monkeypatch)
    _, images = await call(**asked)
    assert red(opened(images[0])) > 100


async def test_a_query_gets_the_pages_of_its_passages_two_at_most(monkeypatch) -> None:
    words = "The orchard ledger counts crates of quinces here. "
    serve(monkeypatch, ledger(*(words + page for page in PAGES)))
    text, images = await call(query="orchard ledger quinces crates", screenshots=True)
    assert len(images) == picture.MOST == 2
    assert "Pictures of pages 1 and 2" in text and "To see page" not in text


async def test_a_page_of_text_says_nothing_but_can_be_asked_for(monkeypatch) -> None:
    serve(monkeypatch, ledger(*PAGES, ocr=False))
    text, images = await call()
    assert images == [] and "To see page" not in text
    _, images = await call(screenshots=True, offset=ledger(*PAGES, ocr=False).markdown.find("gate"))
    assert red(opened(images[0])) > 100  # The offset stands on page 2.


async def test_a_page_of_the_web_gets_no_line_about_pictures(monkeypatch) -> None:
    async def scrape(request: ScrapeRequest) -> Document:
        return ledger("Text.").model_copy(update={"content_type": "html", "meta": {}})

    installed_replies(monkeypatch, scrape=scrape)
    text, images = await call(screenshots=True)
    assert images == [] and "icture" not in text


def test_a_scan_without_any_text_offers_its_page() -> None:
    block = BlockInfo(kind="pdf_no_text_layer", evidence="No text", suggestion="Read the file.")
    doc = ledger("x").model_copy(update={"status": "unsupported", "block": block, "markdown": ""})
    assert "To see page 1 as a picture" in render_document(doc)
    window = block.model_copy(update={"evidence": "Pages 50-60 of the PDF have no text layer"})
    later = render_document(doc.model_copy(update={"block": window}))
    assert "To see page 50 as a picture" in later


async def test_a_picture_that_cannot_be_drawn_leaves_the_text(monkeypatch) -> None:
    serve(monkeypatch)
    monkeypatch.setattr(picture, "draw", lambda *_: ())
    text, images = await call(first_page=2, screenshots=True)
    assert images == [] and "The gate by the mill" in text
    assert "Page 2 could not be drawn" in text


def test_the_wire_names_pictures_only_when_there_are_some() -> None:
    # A client or daemon from before pictures refuses a field it does not know.
    assert "images" not in Reply(text="x").model_dump()
    assert "takes_images" not in ReplyCall(cwd=str(Path.cwd()), arguments={}).model_dump()


def _cli(*options: str) -> str:
    result = CliRunner().invoke(app, ["scrape", URL, *options])
    assert result.exit_code == 0, result.output
    return result.output


async def test_the_command_writes_the_picture_to_a_file_and_names_it(monkeypatch) -> None:
    serve(monkeypatch)
    text = await asyncio.to_thread(_cli, "--first-page", "2", "--screenshots")
    named = re.search(r"^Picture of page 2 .*: (.+\.jpg)$", text, re.M)
    assert named and red(Image.open(named[1])) > 100
    assert Path(named[1]).is_relative_to(paths().home / "shots")
    data = json.loads(await asyncio.to_thread(_cli, "--first-page", "2", "--screenshots", "--json"))
    assert red(Image.open(data["meta"]["page_pictures"])) > 100


async def test_a_page_the_site_forbids_storing_is_shown_but_never_kept(monkeypatch) -> None:
    serve(monkeypatch, parse=True, **{"cache-control": "no-store"})
    _, images = await call(first_page=2, screenshots=True)
    assert red(opened(images[0])) > 100
    text = await asyncio.to_thread(_cli, "--first-page", "2", "--screenshots")
    assert "forbids storing" in text and ".jpg" not in text
    left = [p for p in paths().home.rglob("*") if p.suffix in {".jpg", ".pdf", ".bin"}]
    assert left == []


def test_drawing_ends_at_its_time_limit_and_skips_pages_that_are_not_there() -> None:
    raw = resource(stamped_scan())
    assert picture.draw(raw, (2,), 0.01) == ()
    drawn = picture.draw(raw, (3, 9), 20)
    assert [page.page for page in drawn] == [3]
    assert len(drawn[0].body) < picture.MAX_BYTES
    assert picture.draw(resource(b"%PDF-1.4 broken %%EOF"), (1,), 20) == ()
