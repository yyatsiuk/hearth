"""A short page that offers its document by link: name the link, so the document is read next.

Publication pages of international bodies and repositories carry an abstract and one button,
"Download (4.9 MB)", whose address has no file ending (`/bitstreams/<id>/content`). The page
holds a few paragraphs; the report's own 35,000 words are only behind the button (a WHO
publication page, read on 2026-12-19: 243 words on the page, the PDF behind the link read
fine with `scrape`). A reply that gives that page as it stands leaves an agent to guess that
the text is elsewhere, so the reply says so and names the link.

The mark is the file size in the link's own label: a person is told what the download weighs
and a navigation link never says so. A link that merely ends in `.pdf`, or says "download",
is not enough, since an article may cite a file without being its summary.
"""

from __future__ import annotations

import re

# A page of this many words or more is the text itself, with the link beside it.
LANDING_WORDS = 400
_LINK = re.compile(
    r"(?<![!\\`])\[(?P<label>(?:\\.|[^\]\n\\])*)\]\((?P<address>https?://[^\s)<>]+)\)"
)
# "(4.9 MB)", "2 MiB", "[PDF, 812 KB]", and the Cyrillic units written the same way (kb, mb, gb).
_SIZE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s?(?:[kmg]i?b|\u043a\u0431|\u043c\u0431|\u0433\u0431)\b", re.IGNORECASE
)
_MAX_ADDRESS = 500


def document_link(markdown: str, page_url: str, words: int) -> str | None:
    """The first link whose label states a file size, when the page itself is short."""
    if words >= LANDING_WORDS:
        return None
    page = page_url.split("#", 1)[0]
    for match in _LINK.finditer(markdown):
        address = match["address"]
        if (
            _SIZE.search(match["label"])
            and "#" not in address
            and len(address) <= _MAX_ADDRESS
            and address != page
        ):
            return address
    return None
