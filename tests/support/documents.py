"""Small invented documents, and a read of one through the engine."""

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

from hearth.config import PolicySettings, Settings
from hearth.engine.direct.client import DirectClient, RawResource
from hearth.engine.router import Engine
from hearth.models import Document, ScrapeOptions
from hearth.reading.focus import Export, exporting, focused
from tests.support.engine_defaults import SchemeGate

FIXTURES = Path(__file__).parent.parent / "fixtures" / "documents"


def raw(body: bytes, content_type: str = "application/octet-stream") -> RawResource:
    url = "https://files.example/doc"
    return RawResource(url, url, 200, {"content-type": content_type}, body, datetime.now(UTC))


def package(mimetype: str, members: dict[str, str]) -> bytes:
    """A ZIP whose first, stored member declares its kind, as ODF and EPUB ask."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", mimetype, zipfile.ZIP_STORED)
        for name, text in members.items():
            archive.writestr(name, text)
    return buffer.getvalue()


async def read(
    body: bytes,
    url: str,
    *,
    content_type: str = "application/octet-stream",
    query: str | None = None,
    export: Export | None = None,
) -> Document:
    gate = SchemeGate()
    served = httpx.MockTransport(
        lambda request: httpx.Response(200, content=body, headers={"Content-Type": content_type})
    )
    engine = Engine(
        Settings(policy_defaults=PolicySettings(allow_private_hosts=True)),
        gate=gate,
        direct=DirectClient(gate, transport=served),
    )
    try:
        with focused(query, 2400), exporting(export):
            return await engine.scrape(url, ScrapeOptions())
    finally:
        await engine.close()
