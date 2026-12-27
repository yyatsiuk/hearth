"""A file the person's Chrome was answered with instead of a page, read from memory alone.

It can be as private as a signed-in page, so it follows the same rule: never cached, never
written to disk, gone when the read ends. The reading itself is the direct reader's."""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from hearth.connected_browser.protocol import FilePart, FileReady, FileStart
from hearth.engine.direct.client import size_cap
from hearth.engine.direct.resources import from_raw
from hearth.engine.office.kinds import OLE
from hearth.engine.pdf import image_file
from hearth.models import Document
from hearth.raw_resource import RawResource

# Held in memory while it arrives. The direct reader's limit for office files; its PDFs may
# be larger, but those bytes do not pass through Chrome's message queue.
MAX_FILE_BYTES = 64 * 1024 * 1024
# Nothing in Chrome tells a dropped connection from the end of a file (2026-12-26).
UNCONFIRMED = "connected_file_end_unconfirmed"
_PACKED = (b"PK\x03\x04", OLE)  # Office files, new and old.
FileEvent = FileStart | FilePart | FileReady


@dataclass
class ArrivingFile:
    """The parts so far. The only copy hearth has, held by its read alone."""

    start: FileStart
    body: bytearray = field(default_factory=bytearray, repr=False)
    sized: bool = False  # The site gave the file's length, and that much came.

    @property
    def limit(self) -> int:
        # The bytes first: many sites send these files under a type that says nothing.
        if self.body[:1024].lstrip().startswith(b"%PDF-") or self.body.startswith(_PACKED):
            return MAX_FILE_BYTES
        headers = self.start.headers
        kind = headers.get("content-type", ""), self.start.final_url
        return min(MAX_FILE_BYTES, size_cap(*kind, headers.get("content-disposition", "")))

    @property
    def too_large(self) -> str:
        return (
            f"The file is larger than the {self.limit // 1024**2} MB hearth reads through a "
            "connected browser for this type. Open it in Chrome."
        )

    def take(self, event: FileEvent) -> Literal["arriving", "whole", "too_large", "capture_failed"]:
        if isinstance(event, FilePart):
            self.body += event.data
            return "arriving" if len(self.body) <= self.limit else "too_large"
        # A second start, or an end that does not match, is not the file that was asked for.
        if not isinstance(event, FileReady) or event.size != len(self.body):
            return "capture_failed"
        self.sized = event.sized
        return "whole"

    @property
    def shows_its_end(self) -> bool:
        """Whether a cut was noticeable: by the length, or by a format that needs its end."""
        if self.sized or self.body.startswith(b"PK\x03\x04") or b"%PDF-" in self.body[:1024]:
            return True
        try:
            json.loads(self.body)
        except (ValueError, RecursionError):
            return False
        return True


def document_from_file(file: ArrivingFile, deadline: float, first_page: int) -> Document | None:
    """The reading, or None for a file hearth cannot read, whatever its headers said."""
    start = file.start
    raw = RawResource(
        start.url,
        start.final_url,
        start.http_status,
        start.headers,
        bytes(file.body),
        datetime.now(UTC),
        private=True,
    )
    if start.http_status < 400 and image_file.is_picture(raw.body):
        return None
    document = from_raw(raw, deadline=deadline, first_page=first_page, keep=False)
    if document is None or (document.block and document.block.kind == "binary"):
        return None
    block = document.block
    if block and not start.body_taken and block.kind == "http_error":
        block = block.model_copy(
            update={"evidence": f"HTTP {start.http_status} from {start.final_url}"}
        )
    if block and block.suggestion and "saved" in block.suggestion:
        block = block.model_copy(update={"suggestion": "Open the file in Chrome."})
    unconfirmed = () if not document.ok or file.shows_its_end else (UNCONFIRMED,)
    diagnostics = document.diagnostics.model_copy(
        update={
            "egress": "connected_browser",
            "warnings": (
                *document.diagnostics.warnings,
                "connected_browser_uncached",
                *unconfirmed,
            ),
        }
    )
    return document.model_copy(
        update={
            "tier": "connected_browser",
            "block": block,
            # The mark promises rows chosen from the kept workbook, and none is kept.
            "meta": {k: v for k, v in document.meta.items() if k != "workbook"},
            "diagnostics": diagnostics,
        }
    )
