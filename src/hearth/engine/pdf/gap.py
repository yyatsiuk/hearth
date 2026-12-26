"""The bytes of a PDF that had not all arrived, for a reader that must never use the missing ones.

PDFium reads a file piece by piece and takes what it cannot read for damage: text goes missing
without an error. So a read that touches the gap fails and is counted, and the page it was
for is not shown (engine/pdf/reader.py).
"""

from collections.abc import Buffer
from io import BytesIO


class FileWithGap(BytesIO):
    def __init__(self, body: bytes, gap: tuple[int, int]) -> None:
        super().__init__(body)
        self._gap = gap
        self.missed = 0  # Reads that wanted a byte that is not here.

    def _touches(self, size: int) -> bool:
        first, last = self._gap
        start = self.tell()
        touched = size > 0 and start < last and start + size > first
        self.missed += touched
        return touched

    def _left(self) -> int:
        return max(0, self.getbuffer().nbytes - self.tell())

    def readinto(self, buffer: Buffer, /) -> int:
        """0 tells PDFium that the read failed (pypdfium2 passes that on)."""
        return 0 if self._touches(memoryview(buffer).nbytes) else super().readinto(buffer)

    def read(self, size: int | None = -1, /) -> bytes:
        wanted = self._left() if size is None or size < 0 else min(size, self._left())
        if self._touches(wanted):
            raise OSError("This part of the file has not arrived")
        return super().read(size)
