"""A server that sends one generated PDF slowly, with or without ranges and validators."""

import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from typing import ClassVar

from tests.support.loopback_site import serve_loopback


def padded_pdf(pages: int, word: str = "harbour", padding: int = 50_000) -> bytes:
    """Pages of a line each, in the file's order, every one followed by bytes that show nothing."""
    kids = " ".join(f"{4 + 2 * n} 0 R" for n in range(pages))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {pages} /Kids [{kids}] >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for n in range(pages):
        text = f"BT /F1 12 Tf 72 700 Td (Sheet {n + 1} lists the {word} lamps in order.) Tj ET\n"
        stream = text.encode() + b"%" + b"x" * padding + b"\n"
        objects += [
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {5 + 2 * n} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>".encode(),
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    table = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    return bytes(out + b"startxref\n%d\n%%%%EOF\n" % table)


@dataclass
class SlowFile:
    body: bytes
    speed: float = 400_000  # Bytes a second.
    shared: bool = False  # All connections together get `speed`, else each of them.
    # So many seconds after the first request: another speed, and whether all share it.
    then: tuple[float, float, bool] | None = None
    tag: str = '"one"'
    ranges: bool = True
    headers: dict[str, str] = field(default_factory=dict)
    port: int = 0
    asked: list[str | None] = field(default_factory=list)  # The Range header of each request.
    sent: dict[str | None, int] = field(default_factory=dict)  # Bytes written for each of them.
    # How a request for a part is answered, where that differs from the whole file.
    part_status: int = 206
    part_speed: float | None = None
    part_tag: str | None = None
    part_body: bytes | None = None

    _turn: threading.Lock = field(default_factory=threading.Lock)
    _free: float = 0.0  # When the shared line can take the next bytes.
    _began: float = 0.0

    def wait(self, size: int, sent_at: float, speed: float) -> float:
        """Sleeps for as long as `size` bytes take on a line free at `sent_at`; when it is free."""
        with self._turn:
            self._began, shared = self._began or sent_at, self.shared
            if self.then and time.monotonic() - self._began >= self.then[0]:
                _, speed, shared = self.then
            free = max(self._free, sent_at) if shared else sent_at
            free += size / speed
            self._free = free
        time.sleep(max(0.0, free - time.monotonic()))
        return free

    def url(self, path: str = "/lamps.pdf") -> str:
        return f"http://127.0.0.1:{self.port}{path}"


class _Handler(BaseHTTPRequestHandler):
    file: ClassVar[SlowFile]

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        file, asked = self.file, self.headers.get("Range")
        file.asked.append(asked)
        body, start, stop = file.body, 0, len(file.body)
        found = re.fullmatch(r"bytes=(\d+)-(\d+)", asked or "")
        same = self.headers.get("If-Range", file.tag) == file.tag
        part = bool(file.ranges and found and same)
        if part and found:
            start, stop = int(found[1]), int(found[2]) + 1
            if file.part_status != 206:
                self.send_error(file.part_status)
                return
        body = (file.part_body if part else None) or body
        self.send_response(206 if part else 200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(stop - start))
        if part:
            self.send_header("Content-Range", f"bytes {start}-{stop - 1}/{len(body)}")
        if tag := (file.part_tag if part else None) or file.tag:
            self.send_header("ETag", tag)
        for name, value in file.headers.items():
            self.send_header(name, value)
        self.end_headers()
        speed = (file.part_speed if part else None) or file.speed
        free, at = time.monotonic(), start
        try:
            while at < stop:
                self.wfile.write(body[at : min(stop, at + 16_384)])
                at += 16_384
                file.sent[asked] = min(stop, at) - start
                free = file.wait(16_384, free, speed)
        except OSError:
            self.close_connection = True  # The reader has what it wanted.


@contextmanager
def slow_file(body: bytes) -> Iterator[SlowFile]:
    file = SlowFile(body)
    handler = type("Handler", (_Handler,), {"file": file})
    with serve_loopback(handler) as port:
        file.port = port
        yield file
