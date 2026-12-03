"""The page list in a Sphinx inventory (`objects.inv`), for sites whose sitemap lists none.

Sphinx writes `objects.inv` next to every built site so other projects can link into it.
Its `std:doc` entries name every document the build produced. docs.python.org's sitemap
lists only the version home pages, while `/3/objects.inv` (168 KB) names 553 documents.
"""

import re
import zlib
from urllib.parse import urljoin

__all__ = ["inventory_pages"]

HEADER = b"# Sphinx inventory version 2"
# Sphinx's own line grammar: name, domain:role, priority, uri, display name. The name must end
# on a non-blank character and the separators are possessive, so a line of blanks cannot be
# split in many ways: the plain `(.+?)\s+` form cost 0.06 s per 4 KB line (200 lines: 13.7 s).
LINE = re.compile(r"(.*?\S)\s++(\S++)\s++(-?\d++)\s++(\S*+)\s++(.*)")
MAX_LINE = 4096


def inventory_pages(
    body: bytes, base: str, *, max_bytes: int, max_urls: int
) -> tuple[tuple[str, ...], str | None]:
    """The document URLs and why the list stopped early, if it did. Not an inventory: ()."""
    parts = body.split(b"\n", 4)
    if len(parts) < 5 or parts[0].strip() != HEADER or b"zlib" not in parts[3]:
        return (), None
    cut: str | None = None
    try:
        text = zlib.decompressobj().decompress(parts[4], max_bytes + 1)
    except zlib.error:
        return (), None
    if len(text) > max_bytes:
        # Keep whole lines only; the line the cap fell inside is dropped.
        text = text[: max(text.rfind(b"\n", 0, max_bytes), 0)]
        cut = f"the size cap of {max_bytes:,} bytes"
    pages: dict[str, None] = {}
    for raw in text.decode("utf-8", errors="replace").splitlines():
        match = LINE.fullmatch(raw.rstrip()) if len(raw) <= MAX_LINE else None
        if match is None or match.group(2) != "std:doc":
            continue
        uri = match.group(4)
        uri = uri[:-1] + match.group(1) if uri.endswith("$") else uri
        pages[urljoin(base, uri.split("#", 1)[0])] = None
        if len(pages) >= max_urls:
            cut = cut or f"the cap of {max_urls:,} URLs"
            break
    return tuple(pages), cut
